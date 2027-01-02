import os
from collections.abc import Collection, Iterable, Iterator, Sequence
from importlib.metadata import Distribution
from types import ModuleType
from typing import NamedTuple

from packaging.specifiers import SpecifierSet

__all__ = [
    'Misload',
    'OtherCheckout',
    'file_exists',
    'find_misload',
    'find_other_checkout',
    'gone_file',
    'required_dists',
    'requirements_met',
]

class Misload(NamedTuple):
    module: str
    file: str
    dist: str
    wanted: str
    found: str | None
    missing: bool

class OtherCheckout(NamedTuple):
    module: str
    file: str
    dist: str
    checkout: str

def requirements_met(dist: str, extras: Iterable[str], dirs: Sequence[str]) -> bool: ...
def required_dists(dist: str, extras: Iterable[str],
                 dirs: Sequence[str]) -> Iterator[tuple[str, SpecifierSet]]: ...

class _Copy:
    version: str
    root: str
    lists_modules: bool
    _record: str
    _tops: dict[str, bool]
    def __init__(self, dist: Distribution, version: str) -> None: ...
    def has(self, name: str) -> bool: ...

def _copies(canonical: str, dirs: Iterable[str]) -> list[_Copy]: ...
def _wanted_version(copies: Sequence[_Copy], specifier: SpecifierSet | None) -> str | None: ...

class _Imported(NamedTuple):
    file: str
    root: str
    @property
    def shared(self) -> bool: ...

def _imported(name: str, real: dict[str, str]) -> _Imported | None: ...
def _ancestors(name: str) -> list[str]: ...
def file_exists(file: str) -> bool: ...
def gone_file(module: ModuleType, folder: str | os.PathLike[str]) -> str | None: ...
def find_misload(name: str, dist: str, specifier: SpecifierSet | None, *,
                 visible: Sequence[str], own: Sequence[str], planned: Collection[str] | None,
                 new: Collection[str]) -> Misload | None: ...
def _checkout_of(dist: Distribution) -> str | None: ...
def find_other_checkout(name: str, dists: Iterable[str], *, visible: Sequence[str],
                        own: Sequence[str], new: Collection[str]) -> OtherCheckout | None: ...
def _is_private(root: str, site_dirs: Sequence[str]) -> bool: ...
def _requested_misload(dist: str, right: Sequence[_Copy],
                       imported: dict[str, _Imported]) -> Misload | None: ...
def _other_misload(imported: dict[str, _Imported], own: Sequence[str],
                   planned: Collection[str] | None, smuggled: str | None,
                   new: Collection[str]) -> Misload | None: ...
def _continues(module: str, dist: str, root: str, new: Collection[str]) -> bool: ...
