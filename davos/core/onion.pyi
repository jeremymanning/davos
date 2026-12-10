from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, Literal, TypeAlias

__all__ = [
    'InstallerName',
    'Onion',
    'OptionValue',
    'SmuggleRequest',
]

InstallerName: TypeAlias = Literal["pip", "uv", "conda", "mamba"]
OptionValue: TypeAlias = bool | int | str | tuple[str, ...]

_INSTALLERS: Final[tuple[InstallerName, ...]]

@dataclass(frozen=True)
class Onion:
    installer: InstallerName
    args_str: str
    requirement: str
    install_name: str
    version_spec: str
    is_editable: bool
    options: Mapping[str, OptionValue]
    cache_key: str
    @classmethod
    def parse(cls, onion_text: str) -> Onion: ...
    @classmethod
    def bare(cls, import_name: str) -> Onion: ...
    @staticmethod
    def _make_cache_key(installer: InstallerName, requirement: str, is_editable: bool,
                        options: Mapping[str, OptionValue]) -> str: ...
    def option_args(self) -> tuple[str, ...]: ...

@dataclass(frozen=True)
class SmuggleRequest:
    name: str
    onion: Onion
    top_level: bool
    @property
    def top_name(self) -> str: ...
