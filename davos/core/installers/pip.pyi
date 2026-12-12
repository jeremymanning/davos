import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import ClassVar, Final, Literal

from packaging.version import Version

from davos.core.installers.base import InstallPlan, Installer, InstallTarget
from davos.core.onion import InstallerName

__all__ = [
    'PIP_LOCATION_ENV',
    'PipInstaller',
    'location_settings',
]

MIN_PIP_VERSION: Final[Version]
PIP_LOCATION_ENV: Final[tuple[str, ...]]

_version_cache: dict[tuple[str, ...], Version]
_location_cache: dict[tuple[str, ...], Path]
_PIP_LOCATION_RE: Final[re.Pattern[str]]
_VENV_RUNNER: Final[str]
LOCATION_KEYS: Final[frozenset[str]]
_FALSE_VALUES: Final[frozenset[str]]
_DEBUG_FILE_RE: Final[re.Pattern[str]]
_DEBUG_SETTING_RE: Final[re.Pattern[str]]
_DEBUG_ENV_VAR_RE: Final[re.Pattern[str]]

def _moves_install(key: str, value: str) -> bool: ...
def _file_settings(path: str) -> list[tuple[str, str]]: ...
def _loads_no_files(lines: Sequence[str]) -> bool: ...
def location_settings(debug_output: str, *, isolated: bool = False) -> list[tuple[str, str, str]]: ...

def _pip_command() -> list[str]: ...
def _linked_parent_prefix(target: InstallTarget) -> str | None: ...
def _bad_link_message(link: Path, why: str) -> str: ...
def _pip_runner() -> Path: ...
def _parse_pip_version(text: str) -> Version: ...

class PipInstaller(Installer):
    name: ClassVar[InstallerName]
    drop_env: ClassVar[tuple[str, ...]]
    def _version(self) -> tuple[Version | None, str]: ...
    def unavailable_reason(self) -> str: ...
    def _command(self, requirements: Sequence[str], target: InstallTarget, args: Sequence[str],
                 extra: Sequence[str]) -> list[str]: ...
    def _check_configuration(self, target: InstallTarget, args: Sequence[str]) -> None: ...
    def dry_run(self, requirements: Sequence[str], target: InstallTarget, args: Sequence[str], *,
                pins: Mapping[str, str] | None = ...) -> InstallPlan: ...
    def install(self, requirements: Sequence[str], target: InstallTarget, args: Sequence[str], *,
                live: bool, pins: Mapping[str, str] | None = ...) -> None: ...
