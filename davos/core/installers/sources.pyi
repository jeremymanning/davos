import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from importlib.metadata import Distribution
from typing import Final

__all__ = [
    'Copy',
    'DirectRequest',
    'Source',
    'checkout_commit',
    'find_copy',
    'parse_direct',
    'same_source',
    'source_from',
    'source_of',
]

_URL_RE: Final[re.Pattern[str]]
_FULL_COMMIT_RE: Final[re.Pattern[str]]
_COMMIT_RE: Final[re.Pattern[str]]
_REMOTE_TIMEOUT: Final[float]

@dataclass(frozen=True)
class Source:
    url: str
    commit: str | None = ...
    subdirectory: str = ...
    is_dir: bool = ...
    editable: bool = ...
    sha256: str | None = ...
    @property
    def path(self) -> str | None: ...
    @property
    def label(self) -> str: ...

@dataclass(frozen=True)
class Copy:
    name: str
    version: str | None
    source: Source

@dataclass(frozen=True)
class DirectRequest:
    url: str
    vcs: str | None
    ref: str | None
    name: str | None
    extras: tuple[str, ...]
    subdirectory: str
    editable: bool
    sha256: str | None
    @property
    def source(self) -> Source: ...

def _plain(url: str) -> str: ...
def parse_direct(requirement: str, *, editable: bool = ...) -> DirectRequest | None: ...
def source_from(document: object) -> Source | None: ...
def source_of(dist: Distribution) -> Source | None: ...
def same_source(a: Source, b: Source) -> bool: ...
def checkout_commit(folder: str) -> str | None: ...
def _git_env() -> dict[str, str]: ...
def _remote_commit(request: DirectRequest) -> str | None: ...
def _repository(url: str) -> str: ...
def _copies(dirs: Sequence[str]) -> Iterator[Copy]: ...
def _is_archive(request: DirectRequest, copy: Copy, trust_url: bool) -> bool: ...
def find_copy(request: DirectRequest, dirs: Sequence[str], *, trust_url: bool) -> Copy | None: ...
