"""pip, driven through `--python <target>` and `--report -` JSON."""

from __future__ import annotations

import json
import re
import subprocess
import sys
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
)


def _pip_command() -> list[str]:
    from davos import config

    if config.pip_executable_explicit and config.pip_executable is not None:
        return [config.pip_executable]
    return [sys.executable, "-m", "pip"]


class PipInstaller(Installer):
    """pip, run as `pip --python <target python> install ...`."""

    name: ClassVar[InstallerName] = "pip"

    def _version(self) -> tuple[Version | None, str]:
        """(pip's version, "") or (None, why it could not be determined)."""
        cmd = [*_pip_command(), "--version"]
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
        extra = ["--dry-run", "--quiet", "--report", "-"]
        cmd = self._command(requirements, target, args, extra)
        try:
            out = run_command(cmd, live=False, env=installer_env(PIP_LOCATION_ENV)).stdout
        except subprocess.CalledProcessError as e:
            raise InstallerError.from_error(e) from e
        report = json.loads(out)
        new = {
            item["metadata"]["name"]: item["metadata"]["version"] for item in report["install"]
        }
        return self._plan_from_new_versions(new, target)

    def install(
        self, requirements: Sequence[str], target: InstallTarget, args: Sequence[str], *, live: bool
    ) -> None:
        cmd = self._command(requirements, target, args, [])
        try:
            run_command(cmd, live=live, env=installer_env(PIP_LOCATION_ENV))
        except subprocess.CalledProcessError as e:
            raise InstallerError.from_error(e) from e
