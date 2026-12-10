from collections.abc import Callable
from typing import Literal

__all__ = list[Literal['transform_lines']]

def _logical_line_ends(lines: list[str]) -> list[int]: ...
def transform_lines(lines: list[str], line_parser: Callable[[str], str]) -> list[str]: ...
