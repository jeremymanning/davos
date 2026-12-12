import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import ClassVar, Final, Literal

from packaging.version import Version

from davos.core.installers.base import InstallPlan, Installer, InstallTarget
from davos.core.onion import InstallerName

__all__ = [
    'CONDA_DROP_ENV',
    'CONDA_SET_ENV',
    'CondaInstaller',
    'MambaInstaller',
    'conda_parent_pins',
    'conda_root_prefix',
    'find_conda',
    'is_base_environment',
    'parse_conda_version',
    'record_python_dists',
]

CONDA_DROP_ENV: Final[tuple[str, ...]]
CONDA_SET_ENV: Final[dict[str, str]]

_BASE_LINE_RE: Final[re.Pattern[str]]
_VERSION_RE: Final[re.Pattern[str]]
_DIST_INFO_RE: Final[re.Pattern[str]]
_SPEC_NAME_RE: Final[re.Pattern[str]]
_CONDA_EXCEPTION_RE: Final[re.Pattern[str]]
_EXCEPTION_LINE_RE: Final[re.Pattern[str]]
_PINNED_ENV: Final[dict[str, tuple[tuple[str, str], ...]]]
_version_cache: dict[tuple[str, ...], Version]
_root_cache: dict[tuple[str, str | None], Path]
_records_cache: dict[str, tuple[int, tuple[tuple[str, str, frozenset[str]], ...]]]

def find_conda(flavor: Literal["conda", "mamba"]) -> Path | None: ...
def parse_conda_version(text: str) -> Version: ...
def conda_root_prefix(exe: Path) -> Path: ...
def is_base_environment(prefix: Path, exe: Path) -> bool: ...
def record_python_dists(record: Mapping[str, object]) -> set[str]: ...
def _python_records(prefix: Path) -> tuple[tuple[str, str, frozenset[str]], ...]: ...
def conda_parent_pins(pins: Mapping[str, str], parent: Path, requirements: Sequence[str]) -> dict[str, str]: ...
def _target_python_pin(target: InstallTarget) -> list[str]: ...
def _crash_reason(stderr: str) -> str: ...
def _failure_message(output: str, fallback: str) -> str: ...

class CondaInstaller(Installer):
    name: ClassVar[InstallerName]
    drop_env: ClassVar[tuple[str, ...]]
    takes_pins: ClassVar[bool]
    @property
    def _flavor(self) -> Literal["conda", "mamba"]: ...
    def unavailable_reason(self) -> str: ...
    def _subprocess_env(self, pins: Mapping[str, str] | None) -> dict[str, str]: ...
    def _executable(self) -> Path: ...
    def _check_target(self, exe: Path, target: InstallTarget) -> None: ...
    @staticmethod
    def _command(exe: Path, requirements: Sequence[str], target: InstallTarget, args: Sequence[str],
                 extra: Sequence[str]) -> list[str]: ...
    def dry_run(self, requirements: Sequence[str], target: InstallTarget, args: Sequence[str], *,
                pins: Mapping[str, str] | None = ...) -> InstallPlan: ...
    def install(self, requirements: Sequence[str], target: InstallTarget, args: Sequence[str], *,
                live: bool, pins: Mapping[str, str] | None = ...) -> None: ...

class MambaInstaller(CondaInstaller):
    name: ClassVar[InstallerName]
