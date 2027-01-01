"""davos-specific exception and warning classes, and `warn_safely`."""


from __future__ import annotations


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


import contextlib
import sys
import warnings
from argparse import ArgumentError
from subprocess import CalledProcessError
from textwrap import indent
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    # (only for annotations: `installers.base` imports this module)
    from davos.core.installers.base import PlannedChange


class DavosError(Exception):
    """
    Base class for all `davos` library exceptions.

    davos explains some errors with exception notes (PEP 678), which
    IPython < 8.14 (e.g. Colab's 7.34) leaves out of its tracebacks.
    Where such an IPython runs, the message (`str()`) ends with the
    notes, one per line, so the user sees them; elsewhere the traceback
    shows them after the message, and the message doesn't repeat them.
    The notes stay in `__notes__` either way.
    """

    def __str__(self):
        return _with_hidden_notes(self, super().__str__())


class DavosConfigError(DavosError):
    """Class for errors related to the `davos.config` object."""

    def __init__(self, field, msg):
        """
        Parameters
        ----------
        field : str
            The config field about which the exception should be raised
        msg : str
            The specific error message
        """
        self.field = field
        self.msg = msg
        super().__init__(f"'davos.config.{field}': {msg}")


class DavosParserError(SyntaxError, DavosError):
    """
    Base class for errors raised during the pre-execution parsing phase.

    Any `davos` exception classes related to user input-parsing step
    must inherit from this class in order to work in IPython
    environments.

    Notes
    -----
    Since the raw cell contents haven't been passed to the Python
    compiler yet, IPython doesn't allow input transformers to raise any
    exceptions other than `SyntaxError` during the input transformation
    phase.  All others will cause the cell to hang indefinitely, meaning
    all `davos` library exception classes related to the parsing phrase
    must inherit from `SyntaxError` in order to work.
    """

    def __init__(
            self,
            msg=None,
            target_text=None,    # pylint: disable=unused-argument
            target_offset=1    # pylint: disable=unused-argument
    ):
        """
        Parameters
        ----------
        msg : str, optional
            The error message to be displayed.
        target_text : str, optional
            The text of the code responsible for the error, to be
            displayed in Python's `SyntaxError`-specific traceback
            format. Typically, this is the full text of the line on
            which the error occurred, with whitespace stripped. If
            `None` (default), no text is shown and `target_offset` has
            no effect.
        target_offset : int, optional
            The (*1-indexed*) column offset from the beginning of
            `target_text` where the error occurred. Defaults to `1` (the
            first character in `target_text`).
        """
        # IPython >= 7 (the supported floor) fills in the location
        # itself, so `target_text` and `target_offset` are accepted for
        # API compatibility but unused. `flot` is a 4-tuple of
        # (filename, lineno, offset, text) passed to the SyntaxError
        # constructor.
        flot = (None, None, None, None)
        super().__init__(msg, flot)


class OnionParserError(DavosParserError):
    """Class for errors related to parsing the onion comment syntax."""


class OnionArgumentError(ArgumentError, OnionParserError):
    """
    Class for errors related to arguments provided via an onion comment.

    This exception class inherits from both `OnionParserError` and
    `argparse.ArgumentError`. It functions as an onion comment-specific
    analog of `argparse.ArgumentError`, whose key distinction is that
    it can be raised during IPython's pre-execution phase (due to
    inheriting from `DavosParserError`). Instances of this exception can
    be expected to support attributes defined on both parents.
    """

    def __init__(self, msg, argument=None, onion_txt=None):
        """
        Parameters
        ----------
        msg : str or None
            The error message to be displayed.
        argument : str, optional
            The argument responsible for the error. if `None` (default),
            determines the argument name from `msg`, which will be the
            error message from an `argparse.ArgumentError` instance.
        onion_txt : str, optional
            The text of the installer arguments from onion comment in
            which the error occurred (i.e., the full onion comment with
            `# <installer>:` removed). If `None` (default), the error
            will not be displayed in Python's `SyntaxError`-specific
            traceback format.
        """
        if (
                msg is not None and
                argument is None and
                msg.startswith('argument ')
        ):
            split_msg = msg.split()
            argument = split_msg[1].rstrip(':')
            msg = ' '.join(split_msg[2:])
        if (onion_txt is not None) and (argument is not None):
            # default sorting is alphabetical where '--a' comes before
            # '-a', so long option name will always be checked first,
            # which is what we want
            for aname in sorted(argument.split('/')):
                if aname in onion_txt:
                    target_offset = onion_txt.index(aname)
                    break
            else:
                target_offset = 0
        else:
            target_offset = 0
        # both `argparse.ArgumentError` and `SyntaxError` are
        # non-cooperative, so need to initialize them separately rather
        # than just running through the MRO via a call to super()
        ArgumentError.__init__(self, argument=None, message=msg)
        OnionParserError.__init__(self, msg=msg, target_text=onion_txt,
                                  target_offset=target_offset)
        self.argument_name = argument


class DavosProjectError(DavosError):
    """Base class for errors related to `davos.Project` objects."""


class ProjectNotebookNotFoundError(DavosProjectError, FileNotFoundError):
    """Class for errors related to projects missing associated notebooks."""


class ProjectEnvironmentError(DavosProjectError):
    """
    A Project's environment can't be created or used.

    Raised, e.g., when `DAVOS_HOME` is not a writable directory, when
    creating the environment fails, or when the environment was created
    by a different Python minor version than the running interpreter.
    """


class SmugglerError(DavosError):
    """Base class for errors raised during the smuggle phase."""


class TheNightIsDarkAndFullOfErrors(SmugglerError):
    """A little Easter egg for anyone who tries to `smuggle davos`."""


class UnsafeTargetError(SmugglerError):
    """
    An install target davos refuses to touch, or can't write to.

    E.g. a conda base environment, a site-packages directory the user has
    no permission to write to, or a package in the per-user site. Also
    raised if an installer reports success but the package is not there.
    """


class OutsideProjectError(SmugglerError):
    """Packages may not be installed outside a Project without the user's consent."""


class OutsideProjectWarning(UserWarning):
    """davos Projects are turned off: installs would change the running environment."""


class InstallerUnavailableError(SmugglerError):
    """
    No installer that can install a smuggled package is usable here.

    Attributes
    ----------
    installer : str
        The installer the onion comment asked for.
    reason : str
        Why it is not usable here (the message also covers any
        fallback installers that were tried).
    """

    def __init__(self, installer, reason, msg=None):
        self.installer = installer
        self.reason = reason
        super().__init__(reason if msg is None else msg)


class ImportedPackageConflictError(SmugglerError):
    """
    Smuggling would change a package that is already imported.

    An imported package can't be replaced in a running interpreter, so
    nothing is installed.

    Attributes
    ----------
    conflicts : tuple of davos.core.installers.base.PlannedChange
        Each imported distribution, with the version that is loaded
        (`old_version`) and the version smuggling would give it
        (`new_version`). If only the commit, URL or directory differs,
        both have it after the version, in parentheses.
    """

    def __init__(self, msg, conflicts):
        self.conflicts: tuple[PlannedChange, ...] = tuple(conflicts)
        super().__init__(msg)


class InstallerFallbackWarning(UserWarning):
    """The requested installer is not usable, so another one installs the package."""


class InstallerError(SmugglerError, CalledProcessError):
    """
    Class for errors related to the installer program.

    This exception is raised when the installer program itself (rather
    than `davos`) encounters an error (e.g., failure to connect to
    upstream package repository, find package with a given name, resolve
    local environment, etc.).
    """

    @classmethod
    def from_error(cls, cpe, show_output=None):
        """
        Create a class instance from a `subprocess.CalledProcessError`.

        Parameters
        ----------
        cpe : subprocess.CalledProcessError
            The exception from which to create the `InstallerError`
        show_output : bool, optional
            Whether or not to include the failed command's stdout and/or
            stderr in the error message. If `None` (default),
            stdout/stderr will be displayed if the `suppress_stdout`
            field of `davos.config` is currently set to `True` (i.e.,
            stdout would have been suppressed during execution).

        Returns
        -------
        InstallerError
            The exception instance.
        """
        if not isinstance(cpe, CalledProcessError):
            raise TypeError(
                "InstallerError.from_error() requires a "
                f"'subprocess.CalledProcessError' instance, not a {type(cpe)}"
            )
        return cls(returncode=cpe.returncode,
                   cmd=cpe.cmd,
                   output=cpe.output,
                   stderr=cpe.stderr,
                   show_output=show_output)

    def __init__(
            self,
            returncode,
            cmd,
            output=None,
            stderr=None,
            show_output=None
    ):
        """
        Parameters
        ----------
        returncode : int
            Return code for the failed command.
        cmd : str
            Text of the failed command.
        output : str, optional
            stdout generated from executing `cmd`.
        stderr : str, optional
            stderr generated from executing `cmd`.
        show_output : bool, optional
            Whether or not to include the failed command's stdout and/or
            stderr in the error message. If `None` (default),
            stdout/stderr will be displayed if the `suppress_stdout`
            field of `davos.config` is currently set to `True` (i.e.,
            stdout would have been suppressed during execution).
        """
        super().__init__(returncode=returncode, cmd=cmd, output=output,
                         stderr=stderr)
        if show_output is None:
            from davos import config
            # if stdout from installer command that raised error was
            # suppressed, include it in the error message
            self.show_output = config.suppress_stdout
        else:
            self.show_output = show_output

    def __str__(self):
        # the command's message without notes: they go last (`DavosError`)
        msg = CalledProcessError.__str__(self)
        if self.show_output and (self.output or self.stderr):
            msg = f"{msg} See below for details."
            if self.output:
                msg = f"{msg}\n\nstdout:\n{indent(_tail(self.output), '    ')}"
            if self.stderr:
                msg = f"{msg}\n\nstderr:\n{indent(_tail(self.stderr), '    ')}"
        return _with_hidden_notes(self, msg)


# the first IPython whose tracebacks show exception notes (PEP 678);
# checked: 7.34.0 and 8.13.2 show none in any `%xmode`, 8.14.0 shows them
_NOTES_SHOWN_SINCE_IPYTHON = (8, 14)


def _notes_hidden():
    """
    Whether tracebacks here leave out exception notes: davos runs in an
    IPython shell older than 8.14. Python itself (3.11+) and newer
    IPython shells show them.
    """
    ipython = sys.modules.get('IPython')
    if ipython is None:
        return False
    try:
        from davos import config
        shell = config.ipython_shell
    except Exception:    # pylint: disable=broad-exception-caught
        # davos (or its config) isn't set up yet
        return False
    return shell is not None and tuple(ipython.version_info[:2]) < _NOTES_SHOWN_SINCE_IPYTHON


def _with_hidden_notes(error, message):
    """`message`, then `error`'s notes, one per line, where tracebacks leave them out."""
    try:
        notes = getattr(error, '__notes__', None)
        if not isinstance(notes, (list, tuple)) or not notes or not _notes_hidden():
            return message
        return '\n'.join([message, *map(str, notes)])
    except Exception:    # pylint: disable=broad-exception-caught
        # str() of the error must work
        return message


#: lines of a failed command's stdout/stderr shown in an `InstallerError`
OUTPUT_TAIL_LINES = 30


def _tail(text):
    """The last `OUTPUT_TAIL_LINES` lines of `text`, unwrapped (the reason is usually last)."""
    lines = text.rstrip().splitlines()
    if len(lines) <= OUTPUT_TAIL_LINES:
        return '\n'.join(lines)
    skipped = len(lines) - OUTPUT_TAIL_LINES
    return '\n'.join([f'[... {skipped} earlier lines ...]', *lines[-OUTPUT_TAIL_LINES:]])


def warn_safely(message, category=UserWarning, stacklevel=1, *, origin=None):
    """
    Like `warnings.warn`, but it never raises.

    When warnings are errors (`-W error`, `PYTHONWARNINGS=error`) or
    showing the warning fails, the message goes to stderr instead, as
    "<category name>: <message>" (or nowhere, if that fails too). davos
    uses it wherever raising would be worse than the problem it warns
    about: in `import davos` (which never raises) and where a warning
    would replace the error the user needs to see.

    Parameters
    ----------
    message : str or Warning
        The warning text, or a Warning instance (its class is then the
        category).
    category : type of Warning, optional
        The warning category (default: `UserWarning`).
    stacklevel : int, optional
        As for `warnings.warn`, counted from the caller of this function.
    origin : tuple of (str, int), optional
        The (filename, line number) to attribute the warning to, instead
        of a frame of the stack: to show again a warning recorded with
        `warnings.catch_warnings(record=True)`, where it was first given
        (its module and that module's "once" registry included).
    """
    if isinstance(message, Warning):
        category = type(message)
    try:
        if origin is None:
            warnings.warn(message, category=category, stacklevel=stacklevel + 1)
        else:
            filename, lineno = origin
            module, module_globals = _module_of(filename)
            registry = (None if module_globals is None
                        else module_globals.setdefault('__warningregistry__', {}))
            warnings.warn_explicit(message, category, filename, lineno, module=module,
                                   registry=registry, module_globals=module_globals)
    except Exception:    # pylint: disable=broad-exception-caught
        with contextlib.suppress(Exception):
            print(f"{category.__name__}: {message}", file=sys.stderr)


def _module_of(filename):
    """Name and globals of the loaded module whose file is `filename` (else `None, None`)."""
    for name, module in list(sys.modules.items()):
        if getattr(module, '__file__', None) == filename:
            return name, vars(module)
    return None, None
