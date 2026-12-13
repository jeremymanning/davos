from collections.abc import Callable
from typing import Literal

__all__ = [
    'transform_lines',
]

def transform_lines(lines: list[str], line_parser: Callable[[str], str]) -> list[str]: ...
