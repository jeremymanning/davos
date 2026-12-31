from collections.abc import Callable, Sequence
from typing import Final, Literal, Protocol
from davos.core.config import DavosConfig

__all__ = [
    'auto_restart_rerun',
    'full_parser',
    'generate_parser_func',
    'prompt_restart_rerun_buttons',
]

class _SmuggleFunc(Protocol):
    def __call__(self, name: str, onion: str | None = ..., *, top_level: bool = ...) -> object: ...

class _IPyPost7FullParserFunc(Protocol):
    has_side_effects: Literal[True]
    def __call__(self, lines: list[str]) -> list[str]: ...

_LineParserFunc = Callable[[str], str]
_FullParserFunc = _LineParserFunc | _IPyPost7FullParserFunc

_activate_helper: Callable[[_SmuggleFunc, _FullParserFunc], None]
_deactivate_helper: Callable[[_SmuggleFunc, _FullParserFunc], None]
_set_custom_showsyntaxerror: Callable[[], None]
auto_restart_rerun: Callable[[Sequence[str], float, Callable[[], object]], None]
full_parser: _FullParserFunc
generate_parser_func: Callable[[_LineParserFunc], _FullParserFunc]
import_environment: Final[Literal['Colaboratory', 'IPython>=7.0', 'Python']]
prompt_restart_rerun_buttons: Callable[[Sequence[str]], None]

def _active_fget(conf: DavosConfig) -> bool: ...
def _active_fset(conf: DavosConfig, value: bool) -> None: ...
