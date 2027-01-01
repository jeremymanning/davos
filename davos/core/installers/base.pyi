import os
import subprocess
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from importlib.metadata import Distribution, PackagePath
from pathlib import Path, PurePath
from typing import ClassVar, Final, Literal

from packaging.version import Version

from davos.core.exceptions import InstallerError
from davos.core.onion import InstallerName

__all__ = [
    'InstallPlan',
    'InstallTarget',
    'Installer',
    'PlannedChange',
    'conda_python_version',
    'dist_files',
    'installed_versions',
    'installer_env',
    'name_and_version',
    'records_file',
    'same_path',
    'same_version',
    'unwritable_dir',
    'versions_in',
]

PARENT_PTH: Final[str]

def installer_env(drop: Iterable[str]) -> dict[str, str]: ...
def same_path(a: str | os.PathLike[str], b: str | os.PathLike[str]) -> bool: ...
def same_version(a: str, b: str) -> bool: ...
def conda_python_version(prefix: Path) -> str | None: ...
def _site_packages(prefix: Path, python_version: str | None = ...,
                   key: Literal["purelib", "platlib"] = ...) -> Path: ...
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
    new_version: str | None
    def __post_init__(self) -> None: ...

@dataclass(frozen=True)
class InstallPlan:
    changes: tuple[PlannedChange, ...]
    @property
    def is_noop(self) -> bool: ...
    def describe(self) -> str: ...

def _parent_paths(site_packages: Path) -> list[Path]: ...
def _own_site_dirs(target: InstallTarget) -> list[str]: ...
def unwritable_dir(target: InstallTarget) -> Path | None: ...

def name_and_version(dist: Distribution) -> tuple[str, str] | None: ...
def dist_files(dist: Distribution) -> list[PackagePath]: ...
def records_file(dist: Distribution, file: str) -> bool: ...
def versions_in(paths: Iterable[str]) -> dict[str, str]: ...

def installed_versions(target: InstallTarget, *, own_only: bool = ...) -> dict[str, str]: ...

class Installer(ABC):
    name: ClassVar[InstallerName]
    drop_env: ClassVar[tuple[str, ...]]
    def __init_subclass__(cls, **kwargs: object) -> None: ...
    def available(self) -> bool: ...
    @abstractmethod
    def unavailable_reason(self) -> str: ...
    def _require_available(self) -> None: ...
    def _run(self, cmd: list[str], *, live: bool,
             set_env: Mapping[str, str] | None = ...) -> subprocess.CompletedProcess[str]: ...
    def _probe_version(self, cmd: list[str], parse: Callable[[str], Version],
                       cache: dict[tuple[str, ...], Version]) -> tuple[Version | None, str]: ...
    def _unreadable_output(self, cmd: Sequence[str], what: str, version: Version | None,
                           error: Exception) -> InstallerError: ...
    takes_pins: ClassVar[bool]
    @abstractmethod
    def dry_run(self, requirements: Sequence[str], target: InstallTarget, args: Sequence[str], *,
                pins: Mapping[str, str] | None = ...) -> InstallPlan: ...
    @abstractmethod
    def install(self, requirements: Sequence[str], target: InstallTarget, args: Sequence[str], *,
                live: bool, pins: Mapping[str, str] | None = ...) -> None: ...
    def _plan_from_new_versions(self, new: Mapping[str, str | None], target: InstallTarget) -> InstallPlan: ...
