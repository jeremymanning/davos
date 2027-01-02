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
    same_version,
)
from davos.core.onion import InstallerName
from davos.core.process import run_command

__all__ = [
    "CONDA_DROP_ENV",
    "CONDA_SET_ENV",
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
#   * `MAMBA_RELOCATE_PREFIX` writes another prefix into the installed files
#     (as conda's `target_prefix_override`, see `CONDA_SET_ENV`); in a
#     .condarc it has no effect (mamba 2.9.0, 2027-01-02).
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
    "MAMBA_RELOCATE_PREFIX",
)

# Environment variables set for every conda/mamba subprocess. By default
# conda records each environment it creates or installs into in
# ~/.conda/environments.txt (the list `conda env list` shows), a file outside
# the Project; `register_envs: false` stops that. Verified with a temporary
# HOME (conda 26.9.4, mamba 2.9.0, 2026-12-12): with CONDA_REGISTER_ENVS=false
# neither `conda create` nor `conda install` writes an entry. conda still
# touches the file in every create or install (a new mtime; an empty file,
# and ~/.conda, if there was none): conda 26.9.4 conda/core/path_actions.py:1175
# `RegisterEnvironmentLocationAction.verify` calls `touch(...)` whatever
# `register_envs` is, and no setting stops it. davos writes no entry
# (test_engine.py `test_conda_calls_leave_the_environments_registry_alone`).
# mamba 1.x reads
# conda's own settings, so the variable covers it too. mamba 2 has no such
# variable (MAMBA_REGISTER_ENVS=false and CONDA_REGISTER_ENVS=false were both
# ignored: libmamba's `Context::register_envs` is not a configurable, see
# libmamba/src/core/environments_manager.cpp `register_env`), but it
# registers only on `create`, never on `install` (verified), so davos makes
# mamba Projects with `mamba install` (project.py `_env_command`).
#
# Two more settings reach outside the Project (conda 26.9.4, 2027-01-02);
# these variables also win over a .condarc:
#   * `shortcuts` (on by default) puts what a package has in its `Menu` folder
#     into the user's or the system's applications (menuinst); mamba 2 does so
#     on Windows only.
#   * `target_prefix_override` writes another prefix into the installed files,
#     so that the Project's scripts run with another environment's Python.
CONDA_SET_ENV: Final[dict[str, str]] = {
    "CONDA_REGISTER_ENVS": "false",
    "CONDA_SHORTCUTS": "false",
    "MAMBA_SHORTCUTS": "false",
    "CONDA_TARGET_PREFIX_OVERRIDE": "",
}

# mamba 2's `info --base` line
_BASE_LINE_RE: Final = re.compile(r"^base environment\s*:\s*(.+)$")
_VERSION_RE: Final = re.compile(r"\d+(?:\.\d+)+")
# a `files` entry of a conda record that is a Python distribution's metadata:
# `<...>/site-packages/<dist>-<version>.dist-info/...` (or `.egg-info`)
_DIST_INFO_RE: Final = re.compile(r"(?:^|/)site-packages/([^/-]+)-[^/]*\.(?:dist|egg)-info(?:/|$)")
# the package name at the start of a conda match spec (after any `channel::`)
_SPEC_NAME_RE: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
# The variables conda / mamba read `pinned_packages` from, each with its list
# separator. Verified (conda 26.9.4, mamba 2.9.0, 2026-12-11): conda splits
# CONDA_PINNED_PACKAGES at `&` (at `,` the whole value is one bad spec and
# conda fails); mamba 2 reads only MAMBA_PINNED_PACKAGES, split at `,`. mamba
# 1.x (a Python wrapper around conda) takes its pins from conda's settings:
# mamba 1.5.12 mamba/mamba.py `install()` calls conda's
# `get_pinned_specs(context.target_prefix)`, which reads
# `context.pinned_packages` (conda/core/solve.py), i.e. CONDA_PINNED_PACKAGES
# split at `&` (conda/base/context.py `string_delimiter="&"`); so mamba gets
# both. A pinned package is installed only if something needs it, and then
# only at the pinned version.
# a line of one of conda's own exceptions (`conda.exceptions.InvalidMatchSpec: ...`)
_CONDA_EXCEPTION_RE: Final = re.compile(r"^conda(?:\.\w+)+: .+$", re.MULTILINE)
# a traceback's exception line (`TypeError: ...`)
_EXCEPTION_LINE_RE: Final = re.compile(r"^[A-Za-z_][\w.]*: .+$", re.MULTILINE)
_PINNED_ENV: Final[dict[str, tuple[tuple[str, str], ...]]] = {
    "conda": (("CONDA_PINNED_PACKAGES", "&"),),
    "mamba": (("MAMBA_PINNED_PACKAGES", ","), ("CONDA_PINNED_PACKAGES", "&")),
}

_version_cache: dict[tuple[str, ...], Version] = {}
_root_cache: dict[tuple[str, str | None], Path] = {}
# prefix -> (mtime of its conda-meta, `_python_records`): a large environment
# holds hundreds of records, some of them megabytes of JSON
_records_cache: dict[str, tuple[int, tuple[tuple[str, str, frozenset[str]], ...]]] = {}


def find_conda(flavor: Literal["conda", "mamba"]) -> Path | None:
    """`$CONDA_EXE` / `$MAMBA_EXE` if it is a file, else the tool on `PATH`."""
    from_env = os.path.expanduser(os.environ.get(f"{flavor.upper()}_EXE", ""))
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
    """
    The base environment of `exe`, from `<exe> info --base`.

    Not `info --json`: conda (26.9.4) then rewrites the user's
    ~/.conda/environments.txt, dropping entries whose environment no longer
    exists, even with CONDA_REGISTER_ENVS=false. `info --base` leaves it
    alone (verified with a temporary HOME, conda 26.9.4 and mamba 2.9.0).
    conda prints the path; mamba 2 prints `base environment : <path>`.
    """
    key = (str(exe), os.environ.get("MAMBA_ROOT_PREFIX"))
    if key in _root_cache:
        return _root_cache[key]
    cmd = [str(exe), "info", "--base"]
    try:
        out = run_command(cmd, live=False, env=installer_env(CONDA_DROP_ENV)).stdout
        lines = [line.strip() for line in out.splitlines() if line.strip()]
        if not lines:
            raise ValueError("no output")
        match = _BASE_LINE_RE.match(lines[-1])
        raw = match.group(1).strip() if match is not None else lines[-1]
        if not Path(raw).is_absolute():
            raise ValueError(f"not an absolute path: {raw!r}")
    except (OSError, subprocess.CalledProcessError, ValueError) as e:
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


def _python_records(prefix: Path) -> tuple[tuple[str, str, frozenset[str]], ...]:
    """
    (name, version, Python distributions) of each record in `prefix/conda-meta`.

    Parsed once per process and parsed again when the directory's mtime
    changes: conda adds and removes whole records (their file names hold
    the version), which changes it. Records installing no Python
    distribution are left out; unreadable ones are skipped.
    """
    meta_dir = prefix / "conda-meta"
    try:
        stamp = meta_dir.stat().st_mtime_ns
    except OSError:
        return ()
    cached = _records_cache.get(str(prefix))
    if cached is not None and cached[0] == stamp:
        return cached[1]
    records: list[tuple[str, str, frozenset[str]]] = []
    for meta in sorted(meta_dir.glob("*.json")):
        try:
            document: object = json.loads(meta.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(document, dict):
            continue
        name: object = document.get("name")
        version: object = document.get("version")
        dists = record_python_dists(document)
        if isinstance(name, str) and isinstance(version, str) and dists:
            records.append((name, version, frozenset(dists)))
    _records_cache[str(prefix)] = (stamp, tuple(records))
    return tuple(records)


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
    for name, version, dists in _python_records(parent):
        if canonicalize_name(name) in requested:
            continue
        if any(dist in loaded and same_version(loaded[dist], version) for dist in dists):
            found[name] = version
    return found


def _target_python_pin(target: InstallTarget) -> list[str]:
    """`["python=<X.Y.Z>"]` for the Python installed in `target` (`[]` if it has none)."""
    version = conda_python_version(target.prefix)
    return [] if version is None else [f"python={version}"]


def _crash_reason(stderr: str) -> str:
    """
    conda's own exception lines in `stderr`, then its last line (`stderr` if there are none).

    conda can crash while it reports an error as JSON: conda 26.9.4 with
    `--json` and the spec `numpy|pandas` prints nothing on stdout and a
    130-line traceback on stderr ending in "TypeError: Object of type
    InvalidMatchSpec is not JSON serializable". The reason ("Invalid spec
    'numpy|pandas': package name contains invalid characters (|)") is in
    conda's exception lines far above, which the tail an `InstallerError`
    shows would leave out.
    """
    reasons = list(dict.fromkeys(m.group(0).strip() for m in _CONDA_EXCEPTION_RE.finditer(stderr)))
    if not reasons:
        return stderr
    raised = _EXCEPTION_LINE_RE.findall(stderr)
    last = raised[-1].strip() if raised else stderr.rstrip().splitlines()[-1].strip()
    return "\n".join([*reasons, *([] if last in reasons else [last])])


def _failure_message(output: str, fallback: str) -> str:
    """The reason in the JSON of a failed `--json` run (conda: `message`; mamba: logged errors).

    Without JSON: `output`, else `fallback` (stderr) reduced to conda's own
    exception lines if it is a traceback (`_crash_reason`).
    """
    try:
        document: object = json.loads(output)
    except ValueError:
        return output.strip() or _crash_reason(fallback)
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

    def _subprocess_env(self, pins: Mapping[str, str] | None) -> dict[str, str]:
        """`CONDA_SET_ENV` plus the `pinned_packages` variables holding `pins` as `name==version`.

        `pins` maps conda name -> version. A value a variable already has
        (the user's own pins) is kept.
        """
        env = dict(CONDA_SET_ENV)
        if not pins:
            return env
        specs = [f"{name}=={version}" for name, version in sorted(pins.items())]
        for var, sep in _PINNED_ENV[self._flavor]:
            existing = os.environ.get(var)
            env[var] = sep.join([existing, *specs] if existing else specs)
        return env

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
            stdout = self._run(cmd, live=False, set_env=self._subprocess_env(pins)).stdout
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
            self._command(exe, pinned, target, args, []),
            live=live,
            set_env=self._subprocess_env(pins),
        )


class MambaInstaller(CondaInstaller):
    """mamba, same commands as conda."""

    name: ClassVar[InstallerName] = "mamba"
