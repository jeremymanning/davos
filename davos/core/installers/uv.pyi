import re
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import ClassVar, Final, Literal

from packaging.version import Version

from davos.core.installers.base import InstallPlan, Installer, InstallTarget
from davos.core.onion import InstallerName

__all__ = list[Literal['UV_LOCATION_ENV', 'UvInstaller', 'find_uv', 'parse_uv_version']]

MIN_UV_VERSION: Final[Version]
UV_LOCATION_ENV: Final[tuple[str, ...]]

_VERSION_RE: Final[re.Pattern[str]]
_version_cache: dict[Path, Version]

def find_uv() -> Path | None: ...
def parse_uv_version(text: str) -> Version: ...

class UvInstaller(Installer):
    name: ClassVar[InstallerName]
    @staticmethod
    def _version(exe: Path) -> tuple[Version | None, str]: ...
    def unavailable_reason(self) -> str: ...
    def available(self) -> bool: ...
    @staticmethod
    def _command(exe: Path, requirements: Sequence[str], target: InstallTarget, args: Sequence[str],
                 extra: Sequence[str]) -> list[str]: ...
    def _require_uv(self) -> Path: ...
    @staticmethod
    def _run(cmd: list[str], *, live: bool) -> subprocess.CompletedProcess[str]: ...
    def dry_run(self, requirements: Sequence[str], target: InstallTarget, args: Sequence[str]) -> InstallPlan: ...
    def install(self, requirements: Sequence[str], target: InstallTarget, args: Sequence[str], *,
                live: bool) -> None: ...
