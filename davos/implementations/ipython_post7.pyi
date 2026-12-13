from typing import Literal, TypeVar
from davos.implementations import _SmuggleFunc, _IPyPost7FullParserFunc, _LineParserFunc

__all__ = [
    'generate_parser_func',
]

def _activate_helper(smuggle_func: _SmuggleFunc, parser_func: _IPyPost7FullParserFunc) -> None: ...
def _deactivate_helper(smuggle_func: _SmuggleFunc, parser_func: _IPyPost7FullParserFunc) -> None: ...
def generate_parser_func(line_parser: _LineParserFunc) -> _IPyPost7FullParserFunc: ...
