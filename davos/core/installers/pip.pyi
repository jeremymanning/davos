from collections.abc import Sequence
from typing import ClassVar, Final, Literal

from packaging.version import Version

from davos.core.installers.base import InstallPlan, Installer, InstallTarget
from davos.core.onion import InstallerName

__all__ = list[Literal['PIP_LOCATION_ENV', 'PipInstaller']]

MIN_PIP_VERSION: Final[Version]
PIP_LOCATION_ENV: Final[tuple[str, ...]]

def _pip_command() -> list[str]: ...

class PipInstaller(Installer):
    name: ClassVar[InstallerName]
    def _version(self) -> tuple[Version | None, str]: ...
    def unavailable_reason(self) -> str: ...
    def available(self) -> bool: ...
    def _command(self, requirements: Sequence[str], target: InstallTarget, args: Sequence[str],
                 extra: Sequence[str]) -> list[str]: ...
    def dry_run(self, requirements: Sequence[str], target: InstallTarget, args: Sequence[str]) -> InstallPlan: ...
    def install(self, requirements: Sequence[str], target: InstallTarget, args: Sequence[str], *,
                live: bool) -> None: ...
