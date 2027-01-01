"""uv, driven through `--python <target>` and `--output-format json`."""

from __future__ import annotations

import json
import re
import shutil
import os
import sysconfig
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import ClassVar, Final

from packaging.version import InvalidVersion, Version

from davos.core.installers.base import InstallPlan, Installer, InstallTarget
from davos.core.onion import InstallerName

__all__ = ["UV_LOCATION_ENV", "UvInstaller", "find_uv", "parse_uv_version"]

MIN_UV_VERSION: Final = Version("0.13.0")  # first uv with `pip install --output-format json`

# Variables that could move an install out of the target environment (or choose
# another config/project/working directory). Sources: the `[env: ...]` entries
# of `uv pip install --help` (uv 0.14.0): UV_PIP_SYSTEM_PYTHON (`--system`;
# UV_SYSTEM_PYTHON before 0.14, which 0.14 still reads), UV_PYTHON
# (`--python`), UV_BREAK_SYSTEM_PACKAGES, UV_CONFIG_FILE, UV_PROJECT,
# UV_WORKING_DIR; plus UV_PROJECT_ENVIRONMENT (uv's environment variable
# reference: the project environment path) and the virtual environment
# variables uv consults when it has no `--python`. `--target`, `--prefix`
# and `--user` have no environment variable.
UV_LOCATION_ENV: Final[tuple[str, ...]] = (
    "UV_SYSTEM_PYTHON",
    "UV_PIP_SYSTEM_PYTHON",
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

_version_cache: dict[tuple[str, ...], Version] = {}
_QUIET_RE: Final = re.compile(r"-q+|--quiet")


def find_uv() -> Path | None:
    """The `uv` of the running interpreter's scripts directory, else the one on `PATH`."""
    exe_name = "uv.exe" if os.name == "nt" else "uv"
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


def _without_quiet(args: Sequence[str]) -> list[str]:
    """`args` minus `-q`/`-qq`/`--quiet`: any of them empties the JSON dry-run on stdout."""
    return [arg for arg in args if _QUIET_RE.fullmatch(arg) is None]


@contextmanager
def _constraint_args(pins: Mapping[str, str] | None) -> Iterator[list[str]]:
    """`["--constraints", <file pinning name==version per pin>]` (`[]` without pins).

    The file is deleted on exit.
    """
    if not pins:
        yield []
        return
    with tempfile.TemporaryDirectory(prefix="davos-uv-") as tmp:
        path = Path(tmp) / "constraints.txt"
        path.write_text(
            "".join(f"{name}=={version}\n" for name, version in sorted(pins.items())),
            encoding="utf-8",
        )
        yield ["--constraints", str(path)]


class UvInstaller(Installer):
    """uv, run as `uv pip install --python <target python> ...`."""

    name: ClassVar[InstallerName] = "uv"
    drop_env: ClassVar[tuple[str, ...]] = UV_LOCATION_ENV
    # uv does not read `_davos_parent.pth`: without pins it would plan to
    # replace parent packages that are already imported
    takes_pins: ClassVar[bool] = True

    def _version(self, exe: Path) -> tuple[Version | None, str]:
        cmd = [str(exe), "--version"]
        return self._probe_version(cmd, parse_uv_version, _version_cache)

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

    def _executable(self) -> Path:
        """The uv executable, or `InstallerError` with `unavailable_reason()` if unusable."""
        self._require_available()
        exe = find_uv()
        assert exe is not None  # _require_available() found it
        return exe

    def dry_run(
        self,
        requirements: Sequence[str],
        target: InstallTarget,
        args: Sequence[str],
        *,
        pins: Mapping[str, str] | None = None,
    ) -> InstallPlan:
        exe = self._executable()
        with _constraint_args(pins) as constraints:
            extra = [*constraints, "--dry-run", "--output-format", "json"]
            cmd = self._command(exe, requirements, target, _without_quiet(args), extra)
            stdout = self._run(cmd, live=False).stdout
        try:
            document: object = json.loads(stdout)
            if not isinstance(document, dict):
                raise TypeError(f"expected a JSON object, got {type(document).__name__}")
            new: dict[str, str | None] = {}
            for change in document["changes"]:
                action = change["action"]
                if action == "installed":
                    # no "version" for what uv has yet to build (uv 0.13.0 to
                    # 0.13.13): an editable, path or URL requirement whose
                    # wheel isn't in uv's cache
                    version = change.get("version")
                    new[str(change["name"])] = None if version is None else str(version)
                elif action != "uninstalled":
                    raise ValueError(f"unknown change action {action!r}")
        except (ValueError, KeyError, TypeError) as e:
            version, _ = self._version(exe)
            raise self._unreadable_output(cmd, "dry-run output", version, e) from e
        return self._plan_from_new_versions(new, target)

    def requested_name(
        self, requirements: Sequence[str], target: InstallTarget, args: Sequence[str]
    ) -> str:
        """
        The name of the distribution that a requirement without one (a URL or path) asks for.

        A plan doesn't say which of its changes that is, and can have only
        dependencies. Without dependencies it is the only change, or none
        if what is there is right; then uv plans to install that again.
        """
        alone = list(args)
        if "--no-deps" not in alone:  # (uv accepts it only once)
            alone.append("--no-deps")
        changes = self.dry_run(requirements, target, alone).changes
        if not changes:
            alone.append("--reinstall")
            changes = self.dry_run(requirements, target, alone).changes
        if len(changes) != 1:
            exe = self._executable()
            cmd = self._command(exe, requirements, target, alone, ["--dry-run"])
            error = ValueError(f"expected one package, got {[change.name for change in changes]}")
            raise self._unreadable_output(cmd, "dry-run output", self._version(exe)[0], error)
        return changes[0].name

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
        with _constraint_args(pins) as constraints:
            self._run(self._command(exe, requirements, target, args, constraints), live=live)
