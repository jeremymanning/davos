"""
Command line parser reimplementations for Onion comments.

This module reimplements the command line parsers for installer programs
supported by `davos` (`pip`, `uv`, `conda`, and `mamba`). The
reimplementations are slightly modified to parse arguments supplied via
Onion comments. Each installer's option table is derived from the real
tool's `install --help` (see `PINNED_VERSIONS`).
"""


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
    'uv_parser'
]


import re
import sys
from argparse import (
    Action,
    ArgumentError,
    ArgumentTypeError,
    ArgumentParser,
    SUPPRESS
)

from packaging.markers import InvalidMarker, Marker

from davos.core.exceptions import OnionArgumentError, OnionParserError


# `name[extra] @ <url>` (PEP 508), and what follows it. The spaces are
# optional, except that one comes before what ends the URL.
_DIRECT_REFERENCE_RE = re.compile(
    r'''(?<!\S)(?P<quote>['"]?)'''
    r'(?P<name>[A-Za-z0-9](?:[\w.-]*[A-Za-z0-9])?) ?(?P<extras>\[[^\]]*\])?'
    r' ?@ ?(?P<url>[A-Za-z][\w+.-]+:[^\s\'"]+)(?P<rest>.*)'
)
# the options after an unquoted environment marker
_NEXT_OPTION_RE = re.compile(r' (?=-)')


class OnionParser(ArgumentParser):
    """
    `argparse.ArgumentParser` subclass for parsing Onion comments.

    This class is essentially used to reimplement the installer
    programs' existing command line parsers with some slight tweaks
    specific to parsing Onion comments during the notebook's pre-cell
    execution phase. Since the arguments are eventually passed to the
    actual installer's parser, this is, admittedly, slightly redundant.
    However, it affords a number of advantages, such as:
        - protecting against shell injections (e.g., `# pip: --upgrade
          numpy && rm -rf /` fails due to the OnionParser, but would
          otherwise execute successfully)
        - detecting errors quickly, before spawning a subprocesses
        - allowing `davos` to adopt per-smuggle-command behaviors based
          on user-provided arguments (e.g., `--force-reinstall`,
          `-I/--ignore-installed`, `--no-input`, `-v/--verbose`, etc.)

    See Also
    --------
    argparse.ArgumentParser :
        https://docs.python.org/3/library/argparse.html#argumentparser-objects

    Notes
    -----
    The accepted options of each installer's parser are based on the
    versions in `PINNED_VERSIONS`, regardless of the user's local
    version. However, the vast majority of options are consistent across
    versions.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._args = None
        # option string -> arity kind ('flag', 'value', 'multi', ...)
        self.kinds = {}
        # canonical option strings whose values are filesystem paths
        self.path_options = frozenset()
        # canonical option strings that are accepted but never forwarded
        self.dropped = frozenset()

    def long_option_strings(self):
        """All accepted (non-reserved) `--long` option strings."""
        return frozenset(
            opt
            for action in self._actions
            if not isinstance(action, ReservedAction)
            for opt in action.option_strings
            if opt.startswith('--')
        )

    def option_tokens(self, options):
        """
        Canonical (option, value) pairs for parsed `options`.

        Pairs are in parser definition order, use the first long form of
        each option, and have `None` as the value for flags. Counted
        flags repeat (`-vv` -> two `--verbose`), repeatable options
        yield one pair per value, and options in `self.dropped` are
        omitted. The spec and `-e/--editable` are not included.
        """
        tokens = []
        for action in self._actions:
            if (
                    not action.option_strings or
                    isinstance(action, (ReservedAction, EditableAction))
            ):
                continue
            value = options.get(action.dest)
            if value is None:
                continue
            opt = next((s for s in action.option_strings
                        if s.startswith('--')), action.option_strings[0])
            if opt in self.dropped:
                continue
            kind = self.kinds[action.option_strings[0]]
            if kind == 'flag':
                if value:
                    tokens.append((opt, None))
            elif kind == 'count':
                tokens.extend([(opt, None)] * max(value, 0))
            elif kind == 'subtract':
                tokens.extend([(opt, None)] * max(-value, 0))
            elif kind == 'multi':
                tokens.extend((opt, str(v)) for v in value)
            else:
                tokens.append((opt, str(value)))
        return tuple(tokens)

    # pylint: disable=signature-differs
    def parse_args(self, args=None, namespace=None):
        """
        Parse installer options as command line arguments.

        Parameters
        ----------
        args : iterable of str, optional
            Command line arguments for the installer program specified
            in an Onion comment, split into a list of strings. If `None`
            (default), uses `sys.argv[1:]`, like `argparse`.
        namespace : object, optional
            An object whose namespace should be populated with the
            parsed arguments. If `None` (default), creates a new, empty
            `argparse.Namespace` object.

        Returns
        -------
        object
            The populated object passed as `namespace`
        """
        # pylint: disable=attribute-defined-outside-init
        if args is None:
            args = sys.argv[1:]
        args = list(args)
        self._args = ' '.join(args)
        try:
            args = self._join_direct_reference(args)
            ns, extras = super().parse_known_args(args=args,
                                                  namespace=namespace)
        except (ArgumentError, ArgumentTypeError) as e:
            if isinstance(e, OnionArgumentError):
                raise
            if isinstance(e, ArgumentError):
                msg = e.message
                # Python 3.13+ raises a missing required (positional /
                # editable) group as an `ArgumentError` instead of
                # calling `self.error()`, so word it the same way
                if (
                        msg.startswith('one of the arguments ') and
                        msg.endswith(' is required')
                ):
                    msg = 'Onion comment must specify a package name'
                raise OnionArgumentError(msg=msg,
                                         argument=e.argument_name,
                                         onion_txt=self._args) from None
            raise OnionArgumentError(msg=e.args[0],
                                     onion_txt=self._args) from None
        else:
            self._reject_dash_values(ns)
            if extras:
                msg = f"Unrecognized arguments: {' '.join(extras)}"
                raise OnionArgumentError(msg=msg,
                                         argument=extras[0],
                                         onion_txt=self._args)
            return ns
        finally:
            # noinspection PyAttributeOutsideInit
            self._args = None

    def _join_direct_reference(self, args):
        """
        `args` with a `name[extra] @ <url>` requirement as one argument.

        An environment marker (`; python_version >= "3.12"`) is part of
        it. One that is false here is an error: the installer would
        install nothing.
        """
        text = ' '.join(args)
        match = _DIRECT_REFERENCE_RE.search(text)
        while match is not None and self._is_option_value(text[:match.start()]):
            # e.g. a proxy or a channel: `user@host:8080`
            match = _DIRECT_REFERENCE_RE.search(text, match.start('rest'))
        if match is None:
            return args
        if not any(isinstance(a, EditableAction) for a in self._actions):
            tool = self.prog.partition(' ')[0]
            raise OnionArgumentError(
                msg=f"{tool} can't install '<name> @ <url>'. Use a 'pip:' or "
                    "'uv:' onion comment for it",
                argument=match['url'],
                onion_txt=text
            )
        quote, rest = match['quote'], match['rest']
        written = text[match.start():match.start('rest')]
        if not quote and ' ' not in written and not rest.startswith(' ;'):
            return args  # (one argument already)
        if quote:
            rest, closed, after = rest.partition(quote)
            if not closed or after[:1].strip():
                raise OnionArgumentError(msg='No closing quotation',
                                         argument=match['url'],
                                         onion_txt=text)
        elif rest.startswith(' ;'):
            rest, *options = _NEXT_OPTION_RE.split(rest, maxsplit=1)
            after = ''.join(options)
        else:
            rest, after = '', rest
        requirement = (f"{match['name']}{(match['extras'] or '').replace(' ', '')}"
                       f" @ {match['url']}")
        if rest.strip():
            requirement += f' ; {self._checked_marker(rest, text)}'
        return [*text[:match.start()].split(), requirement, *after.split()]

    def _is_option_value(self, before):
        """Whether what follows `before` is the value of an option (other than `-e`)."""
        last = before.split()[-1:]
        action = self._option_string_actions.get(last[0]) if last else None
        return (action is not None and action.nargs != 0 and
                not isinstance(action, EditableAction))

    @staticmethod
    def _checked_marker(rest, text):
        """The environment marker in `rest` (what follows a URL), if it is true here."""
        separator, _, marker_text = rest.strip().partition(';')
        try:
            if separator:
                raise InvalidMarker(f"unexpected {separator!r} after the URL")
            marker = Marker(marker_text.strip())
        except InvalidMarker as e:
            reason = str(e).partition('\n')[0]
            raise OnionArgumentError(
                msg=f"Invalid environment marker: {reason}",
                argument=rest.strip(),
                onion_txt=text
            ) from None
        if not marker.evaluate({'extra': ''}):
            raise OnionArgumentError(
                msg=f"The environment marker '{marker}' is false here, so "
                    "nothing would be installed",
                argument=rest.strip(),
                onion_txt=text
            )
        return str(marker)

    def _reject_dash_values(self, ns):
        """
        Reject requirements and option values that start with '-'.

        Such values (`-- --target=/x`, `'--user'`, `--index=--system`,
        `-e=--prefix=/x`) would be read as options by the real installer,
        bypassing the reserved-option checks.
        """
        for dest, value in vars(ns).items():
            values = value if isinstance(value, list) else [value]
            for val in values:
                if isinstance(val, str) and val.strip('\'"').startswith('-'):
                    what = 'requirement' if dest == 'spec' else f'value of {dest}'
                    raise OnionArgumentError(
                        msg=f"The {what} {val!r} cannot start with '-': it "
                            "would be read as an installer option",
                        argument=val,
                        onion_txt=self._args
                    )

    def error(self, message):
        """
        Raise an OnionArgumentError with a given message.

        This is needed to override `argparse.ArgumentParser.error()`,
        which exits the program when called (in response to an exception
        being raised) because `argparse.ArgumentParser` is generally
        intended for command line interfaces. This version attempts to
        affect the stack trace displayed for the user as little as
        possible, while also ensuring all exceptions raised inherit from
        `SyntaxError` so they can be successfully raised during the
        notebook cell pre-execution step.

        Parameters
        ----------
        message : str
            The error message to be displayed for the raised exception.
        """
        if sys.exc_info()[1] is not None:
            raise    # pylint: disable=misplaced-bare-raise
        if (
                message.startswith('one of the arguments ') and
                message.endswith(' is required')
        ):
            message = 'Onion comment must specify a package name'
        raise OnionArgumentError(msg=message, onion_txt=self._args)


class EditableAction(Action):
    """
    `argparse.Action` subclass for pip's `-e/--editable <path/url>` arg.

    The `-e/--editable` argument is implemented in a slightly unusual
    way in order to allow the OnionParser to mimic the behavior of the
    real `pip install` command's far more complex parser. The argument
    is optional (default: `False`), and is mutually exclusive with the
    positional `spec` argument. If provided, it accepts/requires a
    single value (metavar: `'<path/url>'`). However, rather than storing
    the value in the `argparse.Namespace` object's "editable" attribute,
    the EditableAction stores `editable=True` and assigns the passed
    value to "`spec`". This way:
        1. As with the real `pip install` command, the project path/url
           for an editable install must immediately follow the
           `-e/--editable` argument (i.e., `/some/file/path -e` is
           invalid)
        2. The parser accepts only a single regular or editable package
           spec (since an Onion comment can only ever refer to a single
           package).
        3. After parsing, argument values and types are consistent and
           easier to handle: `spec` will always be the package spec and
           `editable` will always be a `bool`.
    """

    # noinspection PyShadowingBuiltins
    def __init__(
            self,
            option_strings,
            dest,
            default=None,
            metavar=None,
            help=None
    ):
        """
        Parameters
        ----------
        option_strings : sequence of str
            Command line option strings which should be associated with
            this action.
        dest : str
            The name of the attribute to hold the created object(s).
        default : multiple types, optional
            The value to be produced if the option is not specified
            (default: `None`).
        metavar : str, optional
            The name to be used for the option's argument with the help
            string. If `None` (default), the `dest` value will be used
            as the name.
        help : str, optional
            The help string describing the argument.

        Notes
        -----
        `argparse.Action` subclass constructors must take `dest` as a
        positional argument, but `self.dest` will always be `'editable'`
        for EditableAction instances.
        """
        super().__init__(option_strings, dest, default=default,
                         metavar=metavar, help=help)

    def __call__(self, parser, namespace, values, option_string=None):
        setattr(namespace, 'editable', True)
        setattr(namespace, 'spec', values)


class SubtractAction(Action):
    """
    `argparse.Action` subclass for subtracting from an attribute.

    This action functions as the inverse of the `argparse` module's
    built-in `'count'` action (`argparse._CountAction`). For each
    occurrence of a given keyword argument, it *subtracts* 1 from the
    specified namespace attribute (`dest`). Generally, it can be used to
    implement an argument whose presence negates that of a different
    argument. For example, the `pip install` command accepts both
    `-v`/`--verbose` and `-q`/`--quiet` options, which have opposite
    effects on the stdout generated during installation, and both of
    which may be passed multiple times. Assigning the `'count'` action
    to `-v`/`--verbose`, the `SubtractAction` to `-q`/`--quiet`, and a
    common `dest` to both of the two allows the ultimate verbosity to be
    the net value of the two.
    """

    # noinspection PyShadowingBuiltins
    def __init__(
            self,
            option_strings,
            dest,
            default=None,
            required=False,
            help=None
    ):
        """
        Parameters
        ----------
        option_strings : sequence of str
            Command-line option strings which should be associated with
            this action.
        dest : str
            The name of the attribute to subtract from.
        default : multiple types, optional
            The value to be produced if the option is not specified
            (default: `None`).
        required : bool, optional
            Whether the option must be specified at the command line
            (default: `False`).
        help : str, optional
            The help string describing the argument.
        """
        super().__init__(option_strings=option_strings, dest=dest, nargs=0,
                         default=default, required=required, help=help)

    def __call__(self, parser, namespace, values, option_string=None):
        curr_count = getattr(namespace, self.dest, 0)
        setattr(namespace, self.dest, curr_count - 1)


class ReservedAction(Action):
    """
    `argparse.Action` subclass for options that `davos` reserves.

    Reserved options are registered with the same arity as the real
    installer's option (so that `-t /x` and `--target=/x` are consumed
    correctly), but raise an error as soon as they are encountered. The
    option strings are collected in `RESERVED_OPTIONS`.
    """

    # noinspection PyShadowingBuiltins
    def __init__(
            self,
            option_strings,
            dest,
            *,
            nargs=None,
            reason='',
            default=None,
            help=None
    ):
        super().__init__(option_strings=option_strings, dest=dest, nargs=nargs,
                         default=default, help=help)
        self.reason = reason

    def __call__(self, parser, namespace, values, option_string=None):
        opt = option_string or self.option_strings[0]
        raise ArgumentError(self, f"'{opt}' is reserved by davos: {self.reason}")


# ======== Per-installer option tables ========
# Each table is derived from the output of the real tool's
# `install --help` at the version pinned in `PINNED_VERSIONS`. In a
# table, "A/B" is one option with aliases A and B (the first long form
# is canonical), and whitespace separates distinct options. Arity:
#   flag     - takes no value
#   value    - takes exactly one value (last occurrence wins)
#   multi    - takes exactly one value, may be repeated (all are kept)
#   count    - flag that may be repeated (-vv)
#   subtract - flag whose occurrences subtract from the `verbosity` count
# Options that take several values at once (e.g. `mamba --category A B`)
# are registered as `multi`: a repeated flag is accepted, but the
# requirement can never be swallowed as an extra value.
PINNED_VERSIONS = {
    'pip': '26.3',
    'uv': '0.14.0',
    'conda': '26.9.4',
    'mamba': '2.10.0'
}

_OPTIONS = {
    'pip': {
        'flag': (
            '--no-deps --pre -U/--upgrade --force-reinstall '
            '-I/--ignore-installed --ignore-requires-python '
            '--no-build-isolation --check-build-dependencies '
            '--break-system-packages --compile --no-compile '
            '--no-warn-script-location --no-warn-conflicts --require-hashes '
            '--no-require-hashes --no-clean --prefer-binary --no-index '
            '--debug --isolated --require-virtualenv --no-input '
            '--no-proxy-env --no-cache-dir --disable-pip-version-check '
            '--no-color'
        ),
        'value': (
            '--upgrade-strategy --progress-bar --root-user-action --log '
            '--keyring-provider --proxy --retries --timeout --exists-action '
            '--trusted-host --cert --client-cert --cache-dir -i/--index-url '
            '--uploaded-prior-to --use-feature --use-deprecated '
            '--resume-retries'
        ),
        'multi': (
            '-c/--constraint --build-constraint -C/--config-settings '
            '--all-releases --only-final --no-binary --only-binary '
            '--extra-index-url -f/--find-links --refresh-package'
        ),
        'count': '-v/--verbose',
        'subtract': '-q/--quiet',
    },
    'uv': {
        'flag': (
            '--no-editable --all-extras --no-deps --require-hashes '
            '--no-verify-hashes --require-build-hashes '
            '--break-system-packages --no-break-system-packages --no-build '
            '--exact --strict --no-index -U/--upgrade --no-sources '
            '--reinstall --compile-bytecode --no-build-isolation '
            '-n/--no-cache --refresh --managed-python --no-managed-python '
            '--no-python-downloads --system-certs --offline --no-progress '
            '--no-config'
        ),
        'value': (
            '--cert --torch-backend --default-index -i/--index-url '
            '--index-strategy --keyring-provider --resolution --prerelease '
            '--fork-strategy --exclude-newer --link-mode --cache-dir '
            '--color --tls-ca-store'
        ),
        'multi': (
            '--no-editable-package -c/--constraints --overrides --excludes '
            '-b/--build-constraints --extra --no-binary --only-binary '
            '--index --extra-index-url -f/--find-links '
            '-P/--upgrade-package --prerelease-package '
            '--exclude-newer-package --no-sources-package '
            '--reinstall-package -C/--config-setting '
            '--config-settings-package --no-build-isolation-package '
            '--refresh-package --allow-insecure-host'
        ),
        'count': '-q/--quiet -v/--verbose',
    },
    'conda': {
        'flag': (
            '--override-frozen --dev --use-local -O/--override-channels '
            '--no-lock --repodata-use-zst --no-repodata-use-zst '
            '--repodata-use-shards --no-repodata-use-shards '
            '--strict-channel-priority --no-channel-priority --no-deps '
            '--no-pin --force-reinstall '
            '--freeze-installed/--no-update-deps --update-deps '
            '-S/--satisfied-skip-solve --update-specs --copy '
            '--no-shortcuts --clobber -C/--use-index-cache -k/--insecure '
            '--offline -q/--quiet -y/--yes --show-channel-urls'
        ),
        'value': (
            '--environment-specifier/--env-spec --format '
            '--exclude-newer --solver'
        ),
        'multi': '-c/--channel --repodata-fn --experimental',
        'count': '-v/--verbose',
    },
    'mamba': {
        'flag': (
            '--override-channels --strict-channel-priority '
            '--no-channel-priority --skip-run-link-scripts '
            '--run-link-scripts --no-pin --pin --no-py-pin --py-pin --pyc '
            '--no-pyc --allow-uninstall --no-allow-uninstall '
            '--allow-downgrade --no-allow-downgrade --allow-softlinks '
            '--no-allow-softlinks --always-softlink --no-always-softlink '
            '--always-copy/--copy --no-always-copy '
            '--no-shortcuts --extra-safety-checks '
            '--no-extra-safety-checks '
            '--mamba-repodata-parsing --no-mamba-repodata-parsing '
            '--no-deps --freeze-installed --force-reinstall --no-rc '
            '--no-env -q/--quiet -y/--yes --offline --use-uv '
            '--ssl-no-revoke --retry-clean-cache'
        ),
        'value': (
            '--channel-priority --channel-alias --lock-timeout '
            '--safety-checks --log-level --ssl-verify --cacert-path '
            '--repodata-ttl --exclude-newer'
        ),
        'multi': (
            '-c/--channel --category --rc-file --exclude-newer-package'
        ),
        'count': '-v/--verbose',
    },
}

_LOCATION = "davos installs only into the active Project environment"
_INTERNAL = "davos uses this option internally"
_SOURCE = "an onion comment names exactly one package"
_ONLY_DEPS = "the smuggled package itself would not be installed"
_PLATFORM = "only valid with a different install target"

# (reason, arity, options) rows, in the same notation as `_OPTIONS`
_RESERVED = {
    'pip': (
        (_LOCATION, 'flag', '--user'),
        (_LOCATION, 'value', '-t/--target --root --prefix --src --python'),
        (_INTERNAL, 'flag', '--dry-run'),
        (_INTERNAL, 'value', '--report'),
        (_ONLY_DEPS, 'flag', '--only-deps'),
        (_SOURCE, 'value', '-r/--requirement --requirements-from-script '
                           '--group'),
        (_PLATFORM, 'value', '--platform --python-version --implementation '
                             '--abi'),
    ),
    'uv': (
        (_LOCATION, 'flag', '--system --user'),
        (_LOCATION, 'value', '-t/--target --prefix -p/--python --directory '
                             '--project --config-file'),
        (_INTERNAL, 'flag', '--dry-run --check'),
        (_INTERNAL, 'value', '--output-format'),
        (_SOURCE, 'value', '-r/--requirements --group'),
        (_PLATFORM, 'value', '--python-version --python-platform'),
    ),
    'conda': (
        # (shortcuts go into the user's or the system's menu)
        (_LOCATION, 'value', '-n/--name -p/--prefix --revision '
                             '--shortcuts-only'),
        (_INTERNAL, 'flag', '-d/--dry-run --json --download-only'),
        (_INTERNAL, 'value', '--console'),
        (_SOURCE, 'flag', '--update-all/--all --only-deps'),
        (_SOURCE, 'value', '-f/--file'),
    ),
    'mamba': (
        (_LOCATION, 'value', '-n/--name -p/--prefix -r/--root-prefix '
                             '--relocate-prefix --revision'),
        (_LOCATION, 'flag', '--shortcuts'),
        (_INTERNAL, 'flag', '--dry-run --json --download-only'),
        (_SOURCE, 'flag', '--only-deps'),
        (_SOURCE, 'value', '-f/--file'),
        (_PLATFORM, 'value', '--platform'),
    ),
}

# per-option argparse keywords where the real tool validates the value
_VALUE_TYPES = {'--retries': int, '--timeout': float,
                '--resume-retries': int}
_VALUE_CHOICES = {
    '--root-user-action': ('warn', 'ignore'),
    '--exists-action': ('s', 'switch', 'i', 'ignore', 'w', 'wipe', 'b',
                        'backup', 'a', 'abort'),
}

# options whose values are filesystem paths: resolved for the cache key
_PATH_OPTIONS = {
    'pip': ('--constraint --build-constraint --log --cert --client-cert '
            '--cache-dir'),
    'uv': ('--cert --cache-dir --constraints --overrides --excludes '
           '--build-constraints'),
    'conda': '',
    'mamba': '--cacert-path --rc-file',
}

RESERVED_OPTIONS = {
    installer: {
        opt: reason
        for reason, _arity, opts in rows
        for opt in re.split(r'[/\s]+', opts)
    }
    for installer, rows in _RESERVED.items()
}


# `-y/--yes` is accepted but never forwarded (davos always passes it)
_DROPPED_OPTIONS = {'conda': ('--yes',), 'mamba': ('--yes',)}


def _build_parser(installer):
    """Build the `OnionParser` for `installer` from the option tables."""
    parser = OnionParser(
        prog=f'{installer} install',
        usage=f'{installer} install [options] <requirement specifier> ...',
        add_help=False,
        argument_default=SUPPRESS,
        allow_abbrev=False
    )
    parser.path_options = frozenset(_PATH_OPTIONS[installer].split())
    parser.dropped = frozenset(_DROPPED_OPTIONS.get(installer, ()))
    install_opts = parser.add_argument_group(title='Install Options')
    spec_or_editable = install_opts.add_mutually_exclusive_group(required=True)
    spec_or_editable.add_argument('spec', nargs='?', help=SUPPRESS)
    if installer in ('pip', 'uv'):
        spec_or_editable.add_argument(
            '-e',
            '--editable',
            action=EditableAction,
            default=False,
            metavar='<path/url>',
            help='Install a project in editable mode from a local project '
                 'path or a VCS url.'
        )
    for kind, entries in _OPTIONS[installer].items():
        for entry in entries.split():
            names = entry.split('/')
            kwargs = {}
            if kind == 'flag':
                kwargs['action'] = 'store_true'
            elif kind == 'value':
                kwargs['action'] = 'store'
                if names[-1] in _VALUE_TYPES:
                    kwargs['type'] = _VALUE_TYPES[names[-1]]
                if names[-1] in _VALUE_CHOICES:
                    kwargs['choices'] = _VALUE_CHOICES[names[-1]]
            elif kind == 'multi':
                kwargs['action'] = 'append'
            elif kind == 'count':
                kwargs['action'] = 'count'
            else:
                kwargs['action'] = SubtractAction
            if installer == 'pip' and kind in ('count', 'subtract'):
                kwargs['dest'] = 'verbosity'
            parser.add_argument(*names, **kwargs)
            parser.kinds[names[0]] = kind
    for reason, arity, entries in _RESERVED[installer]:
        for entry in entries.split():
            install_opts.add_argument(
                *entry.split('/'),
                action=ReservedAction,
                nargs=0 if arity == 'flag' else None,
                reason=reason
            )
    return parser


pip_parser = _build_parser('pip')
uv_parser = _build_parser('uv')
conda_parser = _build_parser('conda')
mamba_parser = _build_parser('mamba')

_PARSERS = {
    'pip': pip_parser,
    'uv': uv_parser,
    'conda': conda_parser,
    'mamba': mamba_parser
}


def get_parser(installer):
    """Return the `OnionParser` for `installer` ('pip', 'uv', 'conda', 'mamba')."""
    try:
        return _PARSERS[installer]
    except KeyError:
        raise OnionParserError(
            f"Unsupported installer: {installer!r}. Supported installers "
            f"are: {', '.join(map(repr, _PARSERS))}"
        ) from None
