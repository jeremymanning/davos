"""conda and mamba, driven through `install --prefix <target>` and `--dry-run --json`."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import ClassVar, Final, Literal

from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from davos.core.exceptions import InstallerError, UnsafeTargetError
from davos.core.installers.base import (
    InstallPlan,
    Installer,
    InstallTarget,
    conda_python_version,
    installer_env,
    same_path,
)
from davos.core.onion import InstallerName
from davos.core.process import run_command

__all__ = [
    "CONDA_DROP_ENV",
    "CondaInstaller",
    "MambaInstaller",
    "conda_parent_pins",
    "conda_root_prefix",
    "find_conda",
    "is_base_environment",
    "parse_conda_version",
    "record_python_dists",
]

# Environment variables removed from every conda/mamba subprocess. Verified
# with real runs (conda 26.9.4, mamba 2.9.0, 2026-12-09), each setting a decoy
# environment as the value:
#   * With an explicit `--prefix`, no `CONDA_*`/`MAMBA_*` variable (every
#     setting of `conda config --describe`, mamba's configurables, plus
#     CONDA_PREFIX, CONDA_DEFAULT_ENV, CONDA_ROOT_PREFIX, MAMBA_TARGET_PREFIX,
#     MAMBA_ROOT_PREFIX, MAMBA_NO_RC, CONDARC) changed the target: the dry-run
#     `prefix` and the real install stayed in `--prefix`. The target-selecting
#     ones are dropped anyway, as defense in depth against a future version.
#   * Sweeping `<TOOL>_<OPTION>=true` for every option of `install --help`:
#     `MAMBA_DRY_RUN`, `MAMBA_DOWNLOAD_ONLY` and `CONDA_DOWNLOAD_ONLY` make
#     the install exit 0 without installing anything. They are dropped, as
#     are the dry-run variables of the other tool and `*_JSON` (which turns
#     the human-readable output into JSON).
# `MAMBA_ROOT_PREFIX`, `CONDA_ENVS_DIRS`, `*_PKGS_DIRS` and `CONDARC` are kept:
# they only choose the package cache, name lookup and defaults (never the
# `--prefix` target), and a mamba without a root prefix falls back to
# `~/.mamba`, i.e. would use a different cache than its owner configured.
CONDA_DROP_ENV: Final[tuple[str, ...]] = (
    "CONDA_DOWNLOAD_ONLY",
    "MAMBA_DOWNLOAD_ONLY",
    "CONDA_DRY_RUN",
    "MAMBA_DRY_RUN",
    "CONDA_JSON",
    "MAMBA_JSON",
    "CONDA_PREFIX",
    "CONDA_DEFAULT_ENV",
    "CONDA_TARGET_PREFIX",
    "MAMBA_TARGET_PREFIX",
)

_VERSION_RE: Final = re.compile(r"\d+(?:\.\d+)+")
# a `files` entry of a conda record that is a Python distribution's metadata:
# `<...>/site-packages/<dist>-<version>.dist-info/...` (or `.egg-info`)
_DIST_INFO_RE: Final = re.compile(r"(?:^|/)site-packages/([^/-]+)-[^/]*\.(?:dist|egg)-info(?:/|$)")
# the package name at the start of a conda match spec (after any `channel::`)
_SPEC_NAME_RE: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
# The variable conda / mamba read `pinned_packages` from, and its list
# separator. Verified (conda 26.9.4, mamba 2.9.0, 2026-12-11): conda splits
# CONDA_PINNED_PACKAGES at `&` (at `,` the whole value is one bad spec and
# conda fails); mamba reads only MAMBA_PINNED_PACKAGES, split at `,`. A
# pinned package is installed only if something needs it, and then only at
# the pinned version.
_PINNED_ENV: Final[dict[str, tuple[str, str]]] = {
    "conda": ("CONDA_PINNED_PACKAGES", "&"),
    "mamba": ("MAMBA_PINNED_PACKAGES", ","),
}

_version_cache: dict[tuple[str, ...], Version] = {}
_root_cache: dict[tuple[str, str | None], Path] = {}


def find_conda(flavor: Literal["conda", "mamba"]) -> Path | None:
    """`$CONDA_EXE` / `$MAMBA_EXE` if it is a file, else the tool on `PATH`."""
    from_env = os.environ.get(f"{flavor.upper()}_EXE")
    if from_env and Path(from_env).is_file():
        return Path(from_env)
    found = shutil.which(flavor)
    return Path(found) if found is not None else None


def parse_conda_version(text: str) -> Version:
    """`"conda 26.9.4"` or `"2.9.0"` (mamba) -> the `Version`."""
    match = _VERSION_RE.search(text)
    if match is None:
        raise ValueError(f"could not read a version from {text!r}")
    try:
        return Version(match.group(0))
    except InvalidVersion as e:
        raise ValueError(f"could not parse the version {match.group(0)!r}") from e


def conda_root_prefix(exe: Path) -> Path:
    """The base environment of `exe`, from `<exe> info --json` (mamba: `base environment`)."""
    key = (str(exe), os.environ.get("MAMBA_ROOT_PREFIX"))
    if key in _root_cache:
        return _root_cache[key]
    cmd = [str(exe), "info", "--json"]
    try:
        document: object = json.loads(
            run_command(cmd, live=False, env=installer_env(CONDA_DROP_ENV)).stdout
        )
        if not isinstance(document, dict):
            raise TypeError(f"expected a JSON object, got {type(document).__name__}")
        raw: object = document.get("root_prefix", document.get("base environment"))
        if not isinstance(raw, str) or not raw:
            raise KeyError("root_prefix")
    except (OSError, subprocess.CalledProcessError, ValueError, KeyError, TypeError) as e:
        raise InstallerError(
            returncode=1,
            cmd=" ".join(cmd),
            stderr=f"could not read the base environment of {exe}: {e!r}",
            show_output=True,
        ) from e
    _root_cache[key] = Path(raw)
    return _root_cache[key]


def is_base_environment(prefix: Path, exe: Path) -> bool:
    """Whether `prefix` is the base environment of `exe`, or of conda or mamba when found.

    A tool other than `exe` that cannot report its base is skipped (it must not
    block `exe`); `exe` itself failing raises `InstallerError`.
    """
    roots = [conda_root_prefix(exe)]
    for flavor in ("conda", "mamba"):
        other = find_conda(flavor)
        if other is None or other == exe:
            continue
        try:
            roots.append(conda_root_prefix(other))
        except InstallerError:
            pass
    return any(same_path(prefix, root) for root in roots)


def record_python_dists(record: Mapping[str, object]) -> set[str]:
    """The canonical Python distribution names a `conda-meta` record installed (its `files`)."""
    files = record.get("files")
    dists: set[str] = set()
    for file in files if isinstance(files, list) else ():
        match = _DIST_INFO_RE.search(str(file).replace("\\", "/"))
        if match is not None:
            dists.add(canonicalize_name(match.group(1)))
    return dists


def _same_version(a: str, b: str) -> bool:
    """Whether versions `a` and `b` are equal (as PEP 440 versions when they are)."""
    try:
        return Version(a) == Version(b)
    except InvalidVersion:
        return a == b


def conda_parent_pins(
    pins: Mapping[str, str], parent: Path, requirements: Sequence[str]
) -> dict[str, str]:
    """
    `pins` (Python distribution -> loaded version) as conda pins (conda name -> version).

    A distribution is pinned only if a conda record in `parent/conda-meta`
    installed it at the loaded version; it is pinned under that record's
    name and version (e.g. `msgpack` 1.1.0 -> `msgpack-python` 1.1.0).
    Distributions conda has no record of (e.g. pip-installed ones, such as
    davos itself) are left out, and so are packages that `requirements`
    (conda match specs) name: changing a requested package must stay a
    conflict.
    """
    requested = set()
    for spec in requirements:
        match = _SPEC_NAME_RE.match(spec.strip().rpartition("::")[2])
        if match is not None:
            requested.add(canonicalize_name(match.group(0)))
    loaded = {canonicalize_name(dist): version for dist, version in pins.items()}
    found: dict[str, str] = {}
    if not loaded:
        return found
    for meta in sorted((parent / "conda-meta").glob("*.json")):
        try:
            document: object = json.loads(meta.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(document, dict):
            continue
        name: object = document.get("name")
        version: object = document.get("version")
        if not isinstance(name, str) or not isinstance(version, str):
            continue
        if canonicalize_name(name) in requested:
            continue
        for dist in record_python_dists(document):
            if dist in loaded and _same_version(loaded[dist], version):
                found[name] = version
    return found


def _target_python_pin(target: InstallTarget) -> list[str]:
    """`["python=<X.Y.Z>"]` for the Python installed in `target` (`[]` if it has none)."""
    version = conda_python_version(target.prefix)
    return [] if version is None else [f"python={version}"]


def _failure_message(output: str, fallback: str) -> str:
    """The reason in the JSON of a failed `--json` run (conda: `message`; mamba: logged errors)."""
    try:
        document: object = json.loads(output)
    except ValueError:
        return output.strip() or fallback
    if not isinstance(document, dict):
        return output.strip() or fallback
    for key in ("message", "error"):
        value = document.get(key)
        if isinstance(value, str) and value:
            return value
    logged: list[str] = []
    history: object = document.get("log_history")
    if isinstance(history, list):
        for entry in history:
            if isinstance(entry, dict) and entry.get("level") in ("error", "critical"):
                text = entry.get("message")
                if isinstance(text, str) and text not in logged:
                    logged.append(text)
    return "\n".join(logged) or str(document.get("solver_problems") or "") or fallback


class CondaInstaller(Installer):
    """conda, run as `conda install --prefix <target prefix> ...`."""

    name: ClassVar[InstallerName] = "conda"
    drop_env: ClassVar[tuple[str, ...]] = CONDA_DROP_ENV
    # conda solves from the target's own conda records: without pins it would
    # plan to replace imported parent packages (E12)
    takes_pins: ClassVar[bool] = True

    @property
    def _flavor(self) -> Literal["conda", "mamba"]:
        return "mamba" if self.name == "mamba" else "conda"

    def unavailable_reason(self) -> str:
        exe = find_conda(self._flavor)
        if exe is None:
            return f"{self.name} executable not found"
        cmd = [str(exe), "--version"]
        version, reason = self._probe_version(cmd, parse_conda_version, _version_cache)
        return "" if version is not None else f"{self.name} is not usable: {reason}"

    def _pins_env(self, pins: Mapping[str, str] | None) -> dict[str, str]:
        """The `pinned_packages` variable holding `pins` (conda name -> version) as `name==version`.

        A value the variable already has (the user's own pins) is kept.
        """
        if not pins:
            return {}
        var, sep = _PINNED_ENV[self._flavor]
        specs = [f"{name}=={version}" for name, version in sorted(pins.items())]
        existing = os.environ.get(var)
        return {var: sep.join([existing, *specs] if existing else specs)}

    def _executable(self) -> Path:
        """The executable, or `InstallerError` with `unavailable_reason()` if unusable."""
        self._require_available()
        exe = find_conda(self._flavor)
        assert exe is not None  # _require_available() found it
        return exe

    def _check_target(self, exe: Path, target: InstallTarget) -> None:
        """Refuse anything but a non-base conda environment."""
        prefix = target.prefix
        if not (prefix / "conda-meta").is_dir():
            raise UnsafeTargetError(f"{prefix} is not a conda environment")
        if is_base_environment(prefix, exe):
            raise UnsafeTargetError(f"{prefix} is the conda base environment")

    @staticmethod
    def _command(
        exe: Path,
        requirements: Sequence[str],
        target: InstallTarget,
        args: Sequence[str],
        extra: Sequence[str],
    ) -> list[str]:
        # absolute `--prefix` (mamba reads a relative one as an environment name);
        # `--` makes every requirement a spec, never an option.
        return [
            str(exe),
            "install",
            "--prefix",
            str(target.prefix.absolute()),
            "--yes",
            *args,
            *extra,
            "--",
            *requirements,
        ]

    # `pins` (conda name -> version, from `conda_parent_pins`): the parent's
    # imported packages, which the solver doesn't see (it works from the
    # target's own conda records); passed as `pinned_packages`, so a pinned
    # package is installed only if something needs it, at its pinned version
    def dry_run(
        self,
        requirements: Sequence[str],
        target: InstallTarget,
        args: Sequence[str],
        *,
        pins: Mapping[str, str] | None = None,
    ) -> InstallPlan:
        exe = self._executable()
        self._check_target(exe, target)
        cmd = self._command(exe, requirements, target, args, ["--dry-run", "--json"])
        try:
            stdout = self._run(cmd, live=False, set_env=self._pins_env(pins)).stdout
        except InstallerError as e:
            raise InstallerError(
                returncode=e.returncode,
                cmd=e.cmd,
                stderr=_failure_message(e.output or "", e.stderr or ""),
                show_output=True,
            ) from e
        version, _ = self._probe_version(
            [str(exe), "--version"], parse_conda_version, _version_cache
        )
        message = ""
        try:
            document: object = json.loads(stdout)
            if not isinstance(document, dict):
                raise TypeError(f"expected a JSON object, got {type(document).__name__}")
            failed = (
                document.get("success") is False
                or "exception_name" in document
                or "error" in document
            )
            if failed:
                message = str(
                    document.get("message")
                    or document.get("error")
                    or document.get("solver_problems")
                    or ""
                )
            new: dict[str, str] = {}
            touches_python = False
            actions: object = document.get("actions")
            if not failed and actions is not None:
                if not isinstance(actions, dict):
                    raise TypeError("`actions` is not an object")
                for key in ("LINK", "UNLINK"):
                    for entry in actions.get(key, []):
                        touches_python = touches_python or entry["name"] == "python"
                        if key == "LINK":
                            new[str(entry["name"])] = str(entry["version"])
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            raise self._unreadable_output(cmd, "dry-run output", version, e) from e
        if failed:
            raise InstallerError(
                returncode=1,
                cmd=" ".join(cmd),
                stderr=message or f"{self.name} reported a failure",
                show_output=True,
            )
        if touches_python:
            raise UnsafeTargetError(
                f"installing {' '.join(requirements)} into {target.prefix} "
                "would change the Python interpreter"
            )
        return self._plan_from_new_versions(new, target)

    def install(
        self,
        requirements: Sequence[str],
        target: InstallTarget,
        args: Sequence[str],
        *,
        live: bool,
        pins: Mapping[str, str] | None = None,
    ) -> None:
        exe = self._executable()
        self._check_target(exe, target)
        # Pinning the target's own Python keeps the solver from changing the
        # interpreter between the dry run and the install.
        pinned = [*requirements, *_target_python_pin(target)]
        self._run(
            self._command(exe, pinned, target, args, []), live=live, set_env=self._pins_env(pins)
        )


class MambaInstaller(CondaInstaller):
    """mamba, same commands as conda."""

    name: ClassVar[InstallerName] = "mamba"
