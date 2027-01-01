"""
Parsed onion comments and smuggle requests.

An `Onion` is the immutable result of parsing one onion comment (e.g.,
`# pip: numpy==2.1`) with the installer-specific parser from
`davos.core.parsers`. A `SmuggleRequest` pairs an `Onion` with the
module name being smuggled.
"""


__all__ = ['InstallerName', 'Onion', 'OptionValue', 'SmuggleRequest']


import re
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Literal, Mapping, TypeAlias

from packaging.requirements import InvalidRequirement, Requirement

from davos.core.exceptions import OnionParserError
from davos.core.parsers import get_parser


# Spelled as a union of single Literals so mypy.stubtest sees a Union, as in the stub.
InstallerName: TypeAlias = Literal["pip"] | Literal["uv"] | Literal["conda"] | Literal["mamba"]
OptionValue = bool | int | str | tuple[str, ...]

_INSTALLERS = ("pip", "uv", "conda", "mamba")
# `.`, `..`, `./x`, `../x`, `/x`, `~`, `~/x` (and `\` or drive-letter
# equivalents on Windows)
_LOCAL_PATH_RE = re.compile(r'^(?:\.{1,2}|~)?(?:[/\\]|$)|^[A-Za-z]:[/\\]')
# version-specifier delimiters, longest first within each prefix class
_SPEC_DELIMS = ('===', '==', '<=', '>=', '!=', '~=', '<', '>', '=')


def _resolve(path: str) -> str:
    return str(Path(path).expanduser().resolve())


def _split_spec(full_spec: str) -> tuple[str, str]:
    """Split a requirement into `(install_name, version_spec)`."""
    if ' @ ' in full_spec:
        # `name[extra] @ <url>`, spaced this way by the parser
        name, _sep, url = full_spec.partition(' @ ')
        return name.partition('[')[0], f'@ {url}'
    if '+' in full_spec:
        # installing from local/remote VCS: `@<ref>` (not a setuptools
        # extra) is the version spec and is removed from the name
        before, _sep, after = full_spec.rpartition('@')
        if '+' in before:
            version_spec = f'@{after.split("#")[0]}'
            return full_spec.replace(version_spec, ''), version_spec
        return full_spec, ''
    if '/' in full_spec:
        # local project or PEP 440 direct reference
        return full_spec, ''
    # requirement specifier; split on ',' to handle 'pkg>=1.0,<=2.0'
    first_subspec = full_spec.split(',')[0]
    for delim in _SPEC_DELIMS:
        if delim in first_subspec:
            ix = full_spec.index(delim)
            return full_spec[:ix], full_spec[ix:]
    return full_spec, ''


def _cache_key_requirement(requirement: str) -> str:
    if _LOCAL_PATH_RE.match(requirement):
        return _resolve(requirement)
    try:
        return str(Requirement(requirement))
    except InvalidRequirement:
        return requirement


@dataclass(frozen=True)
class Onion:
    """
    A single package to be smuggled, as described by an onion comment.

    Attributes
    ----------
    installer : {'pip', 'uv', 'conda', 'mamba'}
        The program that installs the package if it is missing.
    args_str : str
        The whitespace-normalized text after `<installer>:`.
    requirement : str
        The package requirement, with surrounding quotes stripped.
    install_name : str
        The package name (or VCS/path/URL) without a version specifier.
    version_spec : str
        The version specifier (or VCS `@ref`), or `''`.
    is_editable : bool
        Whether the package is installed with `-e/--editable`.
    options : Mapping[str, OptionValue]
        Parsed installer options (argparse `dest` -> value), excluding
        the requirement and `-e/--editable`.
    cache_key : str
        Identifies the requirement and its normalized options, so the
        same package smuggled with the same options is recognized.
    """

    installer: InstallerName
    args_str: str
    requirement: str
    install_name: str
    version_spec: str
    is_editable: bool
    options: Mapping[str, OptionValue] = field(hash=False)
    cache_key: str

    @classmethod
    def parse(cls, onion_text):
        """Parse an onion comment (`"# pip: ..."` or `"pip: ..."`)."""
        text = onion_text.lstrip('# ')
        installer, sep, args_str = text.partition(':')
        installer = installer.strip()
        if not sep or installer not in _INSTALLERS:
            raise OnionParserError(
                f"Unsupported installer in onion comment: {onion_text!r}. "
                f"Supported installers are: {', '.join(_INSTALLERS)}",
                target_text=onion_text
            )
        args_str = ' '.join(args_str.split())
        parser = get_parser(installer)
        parsed = dict(vars(parser.parse_args(args_str.split())))
        spec = parsed.pop('spec')
        # (`name @ <url>` has no quotes around it here, but can end in one
        # of its environment marker's)
        requirement = spec if ' @ ' in spec else spec.strip("'\"")
        is_editable = parsed.pop('editable', False)
        options = {
            dest: tuple(value) if isinstance(value, list) else value
            for dest, value in parsed.items()
        }
        install_name, version_spec = _split_spec(requirement)
        return cls(
            installer=installer,
            args_str=args_str,
            requirement=requirement,
            install_name=install_name,
            version_spec=version_spec,
            is_editable=is_editable,
            options=MappingProxyType(options),
            cache_key=cls._make_cache_key(installer, requirement,
                                          is_editable, options)
        )

    @classmethod
    def bare(cls, import_name):
        """The onion for a `smuggle` statement without an onion comment."""
        return cls(
            installer='pip',
            args_str='',
            requirement=import_name,
            install_name=import_name,
            version_spec='',
            is_editable=False,
            options=MappingProxyType({}),
            cache_key=f'pip;{import_name}'
        )

    @staticmethod
    def _make_cache_key(installer, requirement, is_editable, options):
        parser = get_parser(installer)
        pairs = [('--editable', None)] if is_editable else []
        pairs.extend(parser.option_tokens(options))
        # stable sort by option name: the order of values given to one
        # repeated option (e.g., uv `--index a --index b`) is kept
        pairs.sort(key=lambda pair: pair[0])
        tokens = []
        for opt, value in pairs:
            if value is None:
                tokens.append(opt)
            elif opt in parser.path_options:
                tokens.append(f'{opt}={_resolve(value)}')
            else:
                tokens.append(f'{opt}={value}')
        return (f'{installer};{_cache_key_requirement(requirement)}' +
                ''.join(f';{token}' for token in tokens))

    def option_args(self):
        """
        Canonical installer arguments for `self.options`.

        Long-form tokens in parser definition order, e.g.
        `('--channel', 'conda-forge')`. `-y/--yes` is never included
        (davos always passes it).
        """
        parser = get_parser(self.installer)
        return tuple(
            token
            for opt, value in parser.option_tokens(self.options)
            for token in ((opt,) if value is None else (opt, value))
        )


@dataclass(frozen=True)
class SmuggleRequest:
    """A module to smuggle, and how to install it if it is missing."""

    name: str
    onion: Onion
    top_level: bool

    @property
    def top_name(self):
        """The top-level package of `name`."""
        return self.name.partition('.')[0]
