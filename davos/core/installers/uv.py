"""uv, driven through `--python <target>` and `--output-format json`."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sysconfig
from collections.abc import Sequence
from pathlib import Path
from typing import ClassVar, Final

from packaging.version import InvalidVersion, Version

from davos.core.exceptions import InstallerError
from davos.core.installers.base import InstallPlan, Installer, InstallTarget, installer_env
from davos.core.onion import InstallerName
from davos.core.process import run_command

__all__ = ["UV_LOCATION_ENV", "UvInstaller", "find_uv", "parse_uv_version"]

MIN_UV_VERSION: Final = Version("0.13.0")  # first uv with `pip install --output-format json`

# Variables that could move an install out of the target environment (or choose
# another config/project/working directory). Sources: the `[env: ...]` entries
# of `uv pip install --help` (uv 0.13.13): UV_SYSTEM_PYTHON (`--system`),
# UV_PYTHON (`--python`), UV_BREAK_SYSTEM_PACKAGES, UV_CONFIG_FILE,
# UV_PROJECT, UV_WORKING_DIR; plus UV_PROJECT_ENVIRONMENT (uv's environment
# variable reference: the project environment path) and the virtual
# environment variables uv consults when it has no `--python`. `--target`,
# `--prefix` and `--user` have no environment variable.
UV_LOCATION_ENV: Final[tuple[str, ...]] = (
    "UV_SYSTEM_PYTHON",
    "UV_PYTHON",
    "UV_BREAK_SYSTEM_PACKAGES",
    "UV_CONFIG_FILE",
    "UV_PROJECT",
    "UV_PROJECT_ENVIRONMENT",
    "UV_WORKING_DIR",
    "VIRTUAL_ENV",
    "CONDA_PREFIX",
)

_VERSION_RE: Final = re.compile(r"uv (\S+)")

_version_cache: dict[Path, Version] = {}


def find_uv() -> Path | None:
    """The `uv` of the running interpreter's scripts directory, else the one on `PATH`."""
    exe_name = "uv.exe" if sysconfig.get_platform().startswith("win") else "uv"
    candidate = Path(sysconfig.get_path("scripts")) / exe_name
    if candidate.is_file():
        return candidate
    found = shutil.which("uv")
    return Path(found) if found is not None else None


def parse_uv_version(text: str) -> Version:
    """`"uv 0.13.13 (f213d1e48 2026-12-04 ...)"` -> `Version("0.13.13")`."""
    match = _VERSION_RE.match(text.strip())
    if match is None:
        raise ValueError(f"could not read the uv version from {text!r}")
    try:
        return Version(match.group(1))
    except InvalidVersion as e:
        raise ValueError(f"could not parse the uv version {match.group(1)!r}") from e


class UvInstaller(Installer):
    """uv, run as `uv pip install --python <target python> ...`."""

    name: ClassVar[InstallerName] = "uv"

    @staticmethod
    def _version(exe: Path) -> tuple[Version | None, str]:
        """(uv's version, "") or (None, why it could not be determined). Failures are not cached."""
        if exe in _version_cache:
            return _version_cache[exe], ""
        cmd = [str(exe), "--version"]
        try:
            out = run_command(cmd, live=False, env=installer_env(UV_LOCATION_ENV)).stdout
            version = parse_uv_version(out)
        except (OSError, subprocess.CalledProcessError, ValueError) as e:
            return None, f"`{' '.join(cmd)}` failed: {e}"
        _version_cache[exe] = version
        return version, ""

    def unavailable_reason(self) -> str:
        exe = find_uv()
        if exe is None:
            return "uv executable not found"
        version, reason = self._version(exe)
        if version is None:
            return f"uv is not usable: {reason}"
        if version < MIN_UV_VERSION:
            return f"uv>={MIN_UV_VERSION} required for --output-format json (found {version})"
        return ""

    def available(self) -> bool:
        return self.unavailable_reason() == ""

    @staticmethod
    def _command(
        exe: Path,
        requirements: Sequence[str],
        target: InstallTarget,
        args: Sequence[str],
        extra: Sequence[str],
    ) -> list[str]:
        # `--no-config`: no discovered uv.toml / pyproject.toml / UV_CONFIG_FILE
        # (e.g. `[pip] target = ...`) may redirect the install.
        return [
            str(exe),
            "pip",
            "install",
            "--no-config",
            "--python",
            str(target.python),
            *args,
            *extra,
            "--",
            *requirements,
        ]

    def _require_uv(self) -> Path:
        exe = find_uv()
        if exe is None:
            raise InstallerError(
                returncode=1, cmd="uv", stderr="uv executable not found", show_output=True
            )
        return exe

    @staticmethod
    def _run(cmd: list[str], *, live: bool) -> subprocess.CompletedProcess[str]:
        try:
            return run_command(cmd, live=live, env=installer_env(UV_LOCATION_ENV))
        except subprocess.CalledProcessError as e:
            raise InstallerError.from_error(e) from e
        except OSError as e:
            raise InstallerError(
                returncode=1, cmd=" ".join(cmd), stderr=f"could not run uv: {e}", show_output=True
            ) from e

    def dry_run(
        self, requirements: Sequence[str], target: InstallTarget, args: Sequence[str]
    ) -> InstallPlan:
        exe = self._require_uv()
        extra = ["--dry-run", "--output-format", "json"]
        cmd = self._command(exe, requirements, target, args, extra)
        stdout = self._run(cmd, live=False).stdout
        try:
            document: object = json.loads(stdout)
            if not isinstance(document, dict):
                raise TypeError(f"expected a JSON object, got {type(document).__name__}")
            new: dict[str, str] = {}
            for change in document["changes"]:
                action = change["action"]
                if action == "installed":
                    new[str(change["name"])] = str(change["version"])
                elif action != "uninstalled":
                    raise ValueError(f"unknown change action {action!r}")
        except (ValueError, KeyError, TypeError) as e:
            version, _ = self._version(exe)
            raise InstallerError(
                returncode=1,
                cmd=" ".join(cmd),
                stderr=f"could not read the dry-run output of uv {version}: {e!r}",
                show_output=True,
            ) from e
        return self._plan_from_new_versions(new, target)

    def install(
        self, requirements: Sequence[str], target: InstallTarget, args: Sequence[str], *, live: bool
    ) -> None:
        self._run(self._command(self._require_uv(), requirements, target, args, []), live=live)
