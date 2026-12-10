import subprocess
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePath
from typing import ClassVar, Final, Literal

from packaging.version import Version

from davos.core.exceptions import InstallerError
from davos.core.onion import InstallerName

__all__ = list[Literal['InstallPlan', 'InstallTarget', 'Installer', 'PlannedChange', 'installed_versions',
                       'installer_env']]

PARENT_PTH: Final[str]

def installer_env(drop: Iterable[str]) -> dict[str, str]: ...
def _site_packages(prefix: Path, python_version: str | None = ...) -> Path: ...
def _python_relative_path(kind: Literal["venv", "conda"], os_name: str) -> PurePath: ...

@dataclass(frozen=True)
class InstallTarget:
    python: Path
    prefix: Path
    site_packages: Path
    kind: Literal["venv", "conda", "interpreter"]
    @classmethod
    def running_interpreter(cls) -> InstallTarget: ...
    @classmethod
    def from_prefix(
        cls, prefix: Path, kind: Literal["venv", "conda"], python_version: str | None = ...
    ) -> InstallTarget: ...

@dataclass(frozen=True)
class PlannedChange:
    name: str
    old_version: str | None
    new_version: str
    def __post_init__(self) -> None: ...

@dataclass(frozen=True)
class InstallPlan:
    changes: tuple[PlannedChange, ...]
    @property
    def is_noop(self) -> bool: ...
    def describe(self) -> str: ...

def _parent_paths(site_packages: Path) -> list[Path]: ...
def installed_versions(target: InstallTarget) -> dict[str, str]: ...

class Installer(ABC):
    name: ClassVar[InstallerName]
    drop_env: ClassVar[tuple[str, ...]]
    def __init_subclass__(cls, **kwargs: object) -> None: ...
    def available(self) -> bool: ...
    @abstractmethod
    def unavailable_reason(self) -> str: ...
    def _require_available(self) -> None: ...
    def _run(self, cmd: list[str], *, live: bool) -> subprocess.CompletedProcess[str]: ...
    def _probe_version(self, cmd: list[str], parse: Callable[[str], Version],
                       cache: dict[tuple[str, ...], Version]) -> tuple[Version | None, str]: ...
    def _unreadable_output(self, cmd: Sequence[str], what: str, version: Version | None,
                           error: Exception) -> InstallerError: ...
    @abstractmethod
    def dry_run(self, requirements: Sequence[str], target: InstallTarget, args: Sequence[str]) -> InstallPlan: ...
    @abstractmethod
    def install(self, requirements: Sequence[str], target: InstallTarget, args: Sequence[str], *,
                live: bool) -> None: ...
    def _plan_from_new_versions(self, new: Mapping[str, str], target: InstallTarget) -> InstallPlan: ...
