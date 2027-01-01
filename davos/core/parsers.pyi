from argparse import Action, ArgumentParser, Namespace
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Final, Literal, NoReturn, TypeVar, overload

from davos.core.onion import InstallerName

__all__ = [
    'conda_parser',
    'EditableAction',
    'get_parser',
    'mamba_parser',
    'OnionParser',
    'pip_parser',
    'PINNED_VERSIONS',
    'RESERVED_OPTIONS',
    'ReservedAction',
    'SubtractAction',
    'uv_parser',
]

_N = TypeVar('_N')

class OnionParser(ArgumentParser):
    _args: str | None
    kinds: dict[str, str]
    path_options: frozenset[str]
    dropped: frozenset[str]
    def long_option_strings(self) -> frozenset[str]: ...
    def option_tokens(self, options: Mapping[str, object]) -> tuple[tuple[str, str | None], ...]: ...
    @overload
    def parse_args(self, args: Iterable[str] | None = ..., namespace: None = ...) -> Namespace: ...
    @overload
    def parse_args(self, args: Iterable[str] | None, namespace: _N) -> _N: ...
    @overload
    def parse_args(self, *, namespace: _N) -> _N: ...
    def _join_direct_reference(self, args: list[str]) -> list[str]: ...
    def _is_option_value(self, before: str) -> bool: ...
    @staticmethod
    def _checked_marker(rest: str, text: str) -> str: ...
    def _reject_dash_values(self, ns: Namespace) -> None: ...
    def error(self, message: str) -> NoReturn: ...

class EditableAction(Action):
    def __init__(self, option_strings: Sequence[str], dest: Literal['editable'], default: bool | None = ...,
                 metavar: str | tuple[str, ...] | None = ..., help: str | None = ...) -> None: ...
    def __call__(self, parser: ArgumentParser, namespace: Namespace, values: str | Sequence[Any] | None,
                 option_string: str | None = ...) -> None: ...

class SubtractAction(Action):
    def __init__(self, option_strings: Sequence[str], dest: str, default: object | None = ..., required: bool = ...,
                 help: str | None = ...) -> None: ...
    def __call__(self, parser: ArgumentParser, namespace: Namespace, values: str | Sequence[Any] | None,
                 option_string: str | None = ...) -> None: ...

class ReservedAction(Action):
    reason: str
    def __init__(self, option_strings: Sequence[str], dest: str, *, nargs: Literal[0] | None = ..., reason: str = ...,
                 default: object | None = ..., help: str | None = ...) -> None: ...
    def __call__(self, parser: ArgumentParser, namespace: Namespace, values: object,
                 option_string: str | None = ...) -> NoReturn: ...

PINNED_VERSIONS: Final[dict[InstallerName, str]]
RESERVED_OPTIONS: Final[Mapping[InstallerName, Mapping[str, str]]]

pip_parser: Final[OnionParser]
uv_parser: Final[OnionParser]
conda_parser: Final[OnionParser]
mamba_parser: Final[OnionParser]

def get_parser(installer: InstallerName) -> OnionParser: ...
