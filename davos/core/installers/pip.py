"""pip, driven through `--python <target>` and `--report -` JSON."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from collections.abc import Sequence
from typing import ClassVar, Final

from packaging.version import InvalidVersion, Version

from davos.core.exceptions import InstallerError
from davos.core.installers.base import InstallPlan, Installer, InstallTarget, installer_env
from davos.core.onion import InstallerName
from davos.core.process import run_command

__all__ = ["PIP_LOCATION_ENV", "PipInstaller"]

MIN_PIP_VERSION: Final = Version("22.3")  # first pip with the `--python` option

# pip maps every long option to `PIP_<OPTION>`; these would move an install
# (or add requirements) outside the target environment.
PIP_LOCATION_ENV: Final[tuple[str, ...]] = (
    "PIP_TARGET",
    "PIP_PREFIX",
    "PIP_ROOT",
    "PIP_USER",
    "PIP_SRC",
    "PIP_PYTHON",
    "PIP_REQUIREMENT",
    "PIP_EDITABLE",
    # `_PIP_RUNNING_IN_SUBPROCESS` makes pip ignore `--python` entirely
    # (pip/_internal/cli/main_parser.py); the others would stop the install
    # (`PIP_DRY_RUN`) or collide with davos's own `--report`.
    "_PIP_RUNNING_IN_SUBPROCESS",
    "PIP_DRY_RUN",
    "PIP_REPORT",
)


_version_cache: dict[tuple[str, ...], tuple[Version | None, str]] = {}


def _pip_command() -> list[str]:
    from davos import config

    if config.pip_executable_explicit and config.pip_executable is not None:
        return [config.pip_executable]
    return [sys.executable, "-m", "pip"]


class PipInstaller(Installer):
    """pip, run as `pip --python <target python> install ...`."""

    name: ClassVar[InstallerName] = "pip"

    def _version(self) -> tuple[Version | None, str]:
        """(pip's version, "") or (None, why it could not be determined).

        Cached per pip command, so a changed `config.pip_executable` re-probes.
        """
        cmd = _pip_command()
        key = tuple(cmd)
        if key not in _version_cache:
            result = self._probe_version(cmd)
            if result[0] is None:  # failures are not cached: pip may be installed later
                return result
            _version_cache[key] = result
        return _version_cache[key]

    @staticmethod
    def _probe_version(pip_cmd: list[str]) -> tuple[Version | None, str]:
        cmd = [*pip_cmd, "--version"]
        try:
            out = run_command(cmd, live=False, env=installer_env(PIP_LOCATION_ENV)).stdout
        except (OSError, subprocess.CalledProcessError) as e:
            return None, f"`{' '.join(cmd)}` failed: {e}"
        match = re.match(r"pip (\S+)", out)
        if match is None:
            return None, f"could not read the pip version from {out!r}"
        try:
            return Version(match.group(1)), ""
        except InvalidVersion:
            return None, f"could not parse the pip version {match.group(1)!r}"

    def unavailable_reason(self) -> str:
        version, reason = self._version()
        if version is None:
            return f"pip is not usable: {reason}"
        if version < MIN_PIP_VERSION:
            return (
                f"pip {version} is too old: davos needs pip >= {MIN_PIP_VERSION} "
                "for the `--python` option"
            )
        return ""

    def available(self) -> bool:
        return self.unavailable_reason() == ""

    def _command(
        self,
        requirements: Sequence[str],
        target: InstallTarget,
        args: Sequence[str],
        extra: Sequence[str],
    ) -> list[str]:
        from davos import config

        return [
            *_pip_command(),
            "--python",
            str(target.python),
            "install",
            "--disable-pip-version-check",
            *(["--no-input"] if config.noninteractive else []),
            *args,
            *extra,
            "--",
            *requirements,
        ]

    def dry_run(
        self, requirements: Sequence[str], target: InstallTarget, args: Sequence[str]
    ) -> InstallPlan:
        with tempfile.TemporaryDirectory(prefix="davos-pip-") as tmp:
            report_file = Path(tmp) / "report.json"
            extra = ["--dry-run", "--quiet", "--report", str(report_file)]
            cmd = self._command(requirements, target, args, extra)
            self._run(cmd, live=False)
            try:
                report = json.loads(report_file.read_text(encoding="utf-8"))
                new = {
                    item["metadata"]["name"]: item["metadata"]["version"]
                    for item in report["install"]
                }
            except (OSError, ValueError, KeyError, TypeError) as e:
                version, _ = self._version()
                raise InstallerError(
                    returncode=1,
                    cmd=" ".join(cmd),
                    stderr=f"could not read the installation report of pip {version}: {e!r}",
                    show_output=True,
                ) from e
        return self._plan_from_new_versions(new, target)

    @staticmethod
    def _run(cmd: list[str], *, live: bool) -> None:
        try:
            run_command(cmd, live=live, env=installer_env(PIP_LOCATION_ENV))
        except subprocess.CalledProcessError as e:
            raise InstallerError.from_error(e) from e
        except OSError as e:
            raise InstallerError(
                returncode=1,
                cmd=" ".join(cmd),
                stderr=f"could not run pip: {e}",
                show_output=True,
            ) from e

    def install(
        self, requirements: Sequence[str], target: InstallTarget, args: Sequence[str], *, live: bool
    ) -> None:
        self._run(self._command(requirements, target, args, []), live=live)
