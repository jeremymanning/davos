from argparse import ArgumentError
from subprocess import CalledProcessError
from typing import Final
from davos.core.installers.base import PlannedChange

__all__ = [
    'DavosError',
    'DavosConfigError',
    'DavosParserError',
    'OnionParserError',
    'OnionArgumentError',
    'DavosProjectError',
    'ProjectEnvironmentError',
    'ProjectNotebookNotFoundError',
    'SmugglerError',
    'ImportedPackageConflictError',
    'InstallerFallbackWarning',
    'InstallerUnavailableError',
    'OutsideProjectError',
    'OutsideProjectWarning',
    'InstallerError'
]

OUTPUT_TAIL_LINES: Final[int]

class DavosError(Exception):
    def __str__(self) -> str: ...

class DavosConfigError(DavosError):
    field: str
    msg: str
    def __init__(self, field: str, msg: str) -> None: ...

class DavosParserError(SyntaxError, DavosError):
    def __init__(self, msg: str | None = ..., target_text: str | None = ..., target_offset: int = ...) -> None: ...

class OnionParserError(DavosParserError): ...

class OnionArgumentError(ArgumentError, OnionParserError):
    def __init__(self, msg: str | None, argument: str | None = ..., onion_txt: str | None = ...) -> None: ...


class DavosProjectError(DavosError): ...

class ProjectNotebookNotFoundError(DavosProjectError, FileNotFoundError): ...

class ProjectEnvironmentError(DavosProjectError): ...

class SmugglerError(DavosError): ...

class TheNightIsDarkAndFullOfErrors(SmugglerError): ...

class UnsafeTargetError(SmugglerError): ...

class OutsideProjectError(SmugglerError): ...

class OutsideProjectWarning(UserWarning): ...

class InstallerUnavailableError(SmugglerError):
    installer: str
    reason: str
    def __init__(self, installer: str, reason: str, msg: str | None = ...) -> None: ...

class ImportedPackageConflictError(SmugglerError):
    conflicts: tuple[PlannedChange, ...]
    def __init__(self, msg: str, conflicts: tuple[PlannedChange, ...]) -> None: ...

class InstallerFallbackWarning(UserWarning): ...

class InstallerError(SmugglerError, CalledProcessError):
    show_output: bool
    @classmethod
    def from_error(cls, cpe: CalledProcessError, show_output: bool | None = ...) -> InstallerError: ...
    def __init__(self, returncode: int, cmd: str, output: str | None = ..., stderr: str | None = ...,
                 show_output: bool | None = ...) -> None: ...
    def __str__(self) -> str: ...

def _tail(text: str) -> str: ...

def warn_safely(message: str | Warning, category: type[Warning] = ..., stacklevel: int = ..., *,
                origin: tuple[str, int] | None = ...) -> None: ...
def _module_of(filename: str) -> tuple[str | None, dict[str, object] | None]: ...
