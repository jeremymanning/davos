from collections.abc import Sequence
from typing import ClassVar, Final, Literal

from packaging.version import Version

from davos.core.installers.base import InstallPlan, Installer, InstallTarget
from davos.core.onion import InstallerName

__all__ = list[Literal['PIP_LOCATION_ENV', 'PipInstaller']]

MIN_PIP_VERSION: Final[Version]
PIP_LOCATION_ENV: Final[tuple[str, ...]]

_version_cache: dict[tuple[str, ...], Version]

def _pip_command() -> list[str]: ...
def _parse_pip_version(text: str) -> Version: ...

class PipInstaller(Installer):
    name: ClassVar[InstallerName]
    drop_env: ClassVar[tuple[str, ...]]
    def _version(self) -> tuple[Version | None, str]: ...
    def unavailable_reason(self) -> str: ...
    def _command(self, requirements: Sequence[str], target: InstallTarget, args: Sequence[str],
                 extra: Sequence[str]) -> list[str]: ...
    def dry_run(self, requirements: Sequence[str], target: InstallTarget, args: Sequence[str]) -> InstallPlan: ...
    def install(self, requirements: Sequence[str], target: InstallTarget, args: Sequence[str], *,
                live: bool) -> None: ...
