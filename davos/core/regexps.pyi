from re import Pattern
from typing import Final, Literal

__all__ = [
    'onion_regex',
    'smuggle_statement_regex',
]

_name_re: Final[Literal[r'[a-zA-Z_]\w*']]

_smuggle_subexprs: Final[dict[str, str]]

onion_regex: Final[Pattern[str]]
smuggle_statement_regex: Final[Pattern[str]]
