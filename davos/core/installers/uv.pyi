import re
from collections.abc import Mapping, Sequence
from contextlib import AbstractContextManager
from pathlib import Path
from typing import ClassVar, Final, Literal

from packaging.version import Version

from davos.core.installers.base import InstallPlan, Installer, InstallTarget
from davos.core.onion import InstallerName

__all__ = [
    'UV_LOCATION_ENV',
    'UvInstaller',
    'find_uv',
    'parse_uv_version',
]

MIN_UV_VERSION: Final[Version]
UV_LOCATION_ENV: Final[tuple[str, ...]]

_VERSION_RE: Final[re.Pattern[str]]
_QUIET_RE: Final[re.Pattern[str]]
_version_cache: dict[tuple[str, ...], Version]

def find_uv() -> Path | None: ...
def parse_uv_version(text: str) -> Version: ...
def _constraint_args(pins: Mapping[str, str] | None) -> AbstractContextManager[list[str]]: ...
def _without_quiet(args: Sequence[str]) -> list[str]: ...

class UvInstaller(Installer):
    name: ClassVar[InstallerName]
    drop_env: ClassVar[tuple[str, ...]]
    takes_pins: ClassVar[bool]
    def _version(self, exe: Path) -> tuple[Version | None, str]: ...
    def unavailable_reason(self) -> str: ...
    @staticmethod
    def _command(exe: Path, requirements: Sequence[str], target: InstallTarget, args: Sequence[str],
                 extra: Sequence[str]) -> list[str]: ...
    def _executable(self) -> Path: ...
    def dry_run(self, requirements: Sequence[str], target: InstallTarget, args: Sequence[str], *,
                pins: Mapping[str, str] | None = ...) -> InstallPlan: ...
    def requested_name(self, requirements: Sequence[str], target: InstallTarget, args: Sequence[str]) -> str: ...
    def install(self, requirements: Sequence[str], target: InstallTarget, args: Sequence[str], *,
                live: bool, pins: Mapping[str, str] | None = ...) -> None: ...
