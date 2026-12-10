"""
Helper function implementations specific to "plain" Python environments.

NOTE: `davos` imports cleanly in "plain" (i.e., non-interactive) Python
environments (scripts, the IDLE, etc.), but `smuggle` statements are not
yet transformed there; that arrives in a later version.
"""

__all__ = [
    'auto_restart_rerun',
    'generate_parser_func',
    'prompt_restart_rerun_buttons'
]


import locale
import shlex
import signal
import sys
from subprocess import CalledProcessError, PIPE, Popen


# noinspection PyUnusedLocal
def _activate_helper(smuggle_func, parser_func):    # pylint: disable=unused-argument
    """
    Pure Python implementation of `_activate_helper`.

    A no-op: there is no input transformer to install outside IPython.
    Activation only records `config.active`; plain Python gets its
    `smuggle` handling from the import hook added in a later release.

    Parameters
    ----------
    smuggle_func : callable
        Function to be injected into the module namespace under the
        name "`smuggle`" (typically, `davos.core.core.smuggle`).
    parser_func : callable
        Function called to parse the Python module as plain text and
        replace `smuggle` statements with the `smuggle()` function.
    """


# noinspection PyUnusedLocal
def _deactivate_helper(smuggle_func, parser_func):    # pylint: disable=unused-argument
    """
    Pure Python implementation of `_deactivate_helper`.

    A no-op, for the same reason as `_activate_helper`.

    Parameters
    ----------
    smuggle_func : callable
    parser_func : callable
    """


def _run_shell_command_helper(command):
    """
    Run a shell command in a subprocess, piping stdout & stderr.

    Pure Python implementation of helper function for
    `davos.core.core.run_shell_command`. stdout & stderr streams are
    captured or suppressed by the outer function. If the command runs
    successfully, return its exit status (`0`). Otherwise, raise an
    error.

    Parameters
    ----------
    command : str
        The command to execute.

    Returns
    -------
    int
        The exit code of the command. This will always be `0` if the
        function returns. Otherwise, an error is raised.

    Raises
    ------
    subprocess.CalledProcessError :
        If the command returned a non-zero exit status.
    """
    cmd = shlex.split(command)
    process = Popen(cmd,    # pylint: disable=consider-using-with
                    stdout=PIPE,
                    stderr=PIPE,
                    encoding=locale.getpreferredencoding())
    try:
        while True:
            retcode = process.poll()
            if retcode is None:
                output = process.stdout.readline()
                if output:
                    sys.stdout.write(output)
            elif retcode != 0:
                # processed returned with non-zero exit status
                raise CalledProcessError(returncode=retcode, cmd=cmd)
    except KeyboardInterrupt:
        # forward CTRL + C to process before raising
        process.send_signal(signal.SIGINT)
        raise


# noinspection PyUnusedLocal
def auto_restart_rerun(pkgs):
    """
    Pure Python implementation of `auto_restart_rerun`.

    Raises `NotImplementedError` whenever called, as `davos` does not
    yet support non-interactive Python environments.

    Parameters
    ----------
    pkgs : list of str
        Packages that could not be reloaded without restarting the
        runtime.

    Raises
    -------
    NotImplementedError
        In all cases.
    """
    raise NotImplementedError(
        "automatic rerunning not available in non-interactive Python (this "
        "function should not be reachable through normal use)."
    )


def generate_parser_func(line_parser):
    """
    Pure Python implementation of `generate_parser_func`.

    There is no IPython input-transformer wrapper to build outside
    IPython, so the line parser is returned unchanged.

    Parameters
    ----------
    line_parser : callable
        Function that parses a single line of user code (typically,
        `davos.core.core.parse_line`).

    Returns
    -------
    callable
        `line_parser`, unchanged.
    """
    return line_parser


# noinspection PyUnusedLocal
def prompt_restart_rerun_buttons(pkgs):
    """
    Pure Python implementation of `prompt_restart_rerun_buttons`.

    Raises `NotImplementedError` whenever called, as button-based input
    prompts are not available outside notebook environments.

    Parameters
    ----------
    pkgs : list of str
        Packages that could not be reloaded without restarting the
        runtime.

    Raises
    -------
    NotImplementedError
        In all cases.
    """
    raise NotImplementedError(
        "button-based user input prompts are not available in non-interactive "
        "Python (this function should not be reachable through normal use)."
    )
