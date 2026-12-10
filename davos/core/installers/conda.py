"""conda and mamba, driven through `install --prefix <target>` and `--dry-run --json`."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import ClassVar, Final, Literal

from packaging.version import InvalidVersion, Version

from davos.core.exceptions import InstallerError, UnsafeTargetError
from davos.core.installers.base import InstallPlan, Installer, InstallTarget, installer_env
from davos.core.onion import InstallerName
from davos.core.process import run_command

__all__ = [
    "CONDA_DROP_ENV",
    "CondaInstaller",
    "MambaInstaller",
    "conda_root_prefix",
    "find_conda",
    "is_base_environment",
    "parse_conda_version",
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


def _same_directory(a: Path, b: Path) -> bool:
    """Whether `a` and `b` are the same directory (case-insensitive filesystems, links, ...)."""
    try:
        return os.path.samefile(a, b)
    except OSError:  # one of them does not exist: it cannot be the other
        return False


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
    return any(_same_directory(prefix, root) for root in roots)


def _target_python_pin(target: InstallTarget) -> list[str]:
    """`["python=<X.Y.Z>"]` for the Python installed in `target` (`[]` if it has none)."""
    for meta in sorted((target.prefix / "conda-meta").glob("python-*.json")):
        try:
            document: object = json.loads(meta.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(document, dict) and document.get("name") == "python":
            version = document.get("version")
            if isinstance(version, str) and version:
                return [f"python={version}"]
    return []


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

    def dry_run(
        self, requirements: Sequence[str], target: InstallTarget, args: Sequence[str]
    ) -> InstallPlan:
        exe = self._executable()
        self._check_target(exe, target)
        cmd = self._command(exe, requirements, target, args, ["--dry-run", "--json"])
        try:
            stdout = self._run(cmd, live=False).stdout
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
        self, requirements: Sequence[str], target: InstallTarget, args: Sequence[str], *, live: bool
    ) -> None:
        exe = self._executable()
        self._check_target(exe, target)
        # Pinning the target's own Python keeps the solver from changing the
        # interpreter between the dry run and the install.
        pinned = [*requirements, *_target_python_pin(target)]
        self._run(self._command(exe, pinned, target, args, []), live=live)


class MambaInstaller(CondaInstaller):
    """mamba, same commands as conda."""

    name: ClassVar[InstallerName] = "mamba"
