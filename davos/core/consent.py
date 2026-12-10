"""
Consent for installing outside a Project.

With Projects turned off (`davos.project = None`), smuggled packages
would be installed into the Python environment that is running the
code. davos only does that after the user has said so: interactively
(a `[y/N]` prompt, default no), or by opting in ahead of time with
`davos.config.allow_outside_project = True` or the environment
variable `DAVOS_ALLOW_OUTSIDE_PROJECT=1`.
"""


__all__ = [
    'ENV_ALLOW_OUTSIDE_PROJECT',
    'ensure_outside_project_allowed',
    'env_allows_outside_project',
    'request_outside_project_consent',
    'stdin_is_interactive'
]


import os
import sys
import warnings

from davos.core.exceptions import OutsideProjectError, OutsideProjectWarning


ENV_ALLOW_OUTSIDE_PROJECT = 'DAVOS_ALLOW_OUTSIDE_PROJECT'


def env_allows_outside_project():
    """Whether `DAVOS_ALLOW_OUTSIDE_PROJECT` is `1`, `true` or `yes`."""
    value = os.environ.get(ENV_ALLOW_OUTSIDE_PROJECT, '')
    return value.strip().lower() in ('1', 'true', 'yes')


def stdin_is_interactive():
    """Whether there is a person who can answer a prompt."""
    try:
        from davos import config
        if config.noninteractive:
            return False
        ipython_mod = sys.modules.get('IPython')
        if ipython_mod is not None:
            shell = ipython_mod.get_ipython()
            if shell is not None:
                kernel = getattr(shell, 'kernel', None)
                if kernel is not None:
                    return bool(kernel._allow_stdin)
        return sys.stdin is not None and sys.stdin.isatty()
    except Exception:    # pylint: disable=broad-exception-caught
        return False


def _user_stacklevel():
    """The `warnings.warn` stacklevel of the first frame outside davos."""
    davos_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    level = 1
    frame = sys._getframe(1)    # pylint: disable=protected-access
    while frame is not None:
        level += 1
        filename = os.path.abspath(frame.f_code.co_filename)
        if not filename.startswith(davos_dir + os.sep):
            return level - 1
        frame = frame.f_back
    return level


def request_outside_project_consent():
    """
    Ask for permission to install into the running environment.

    Called when Projects are turned off. Returns `True` silently if the
    user opted in ahead of time. Otherwise warns, then asks `[y/N]`
    (default no) if someone can answer, and answers "no" if not. The
    answer is stored in `config._outside_project_consent`.
    """
    from davos import config
    from davos.core import core
    if config.allow_outside_project or env_allows_outside_project():
        consent = True
    else:
        warnings.warn(
            OutsideProjectWarning(
                "davos Projects are turned off: smuggled packages will be "
                "installed into the Python environment running this code "
                f"({sys.prefix}), which may change the local environment."
            ),
            stacklevel=_user_stacklevel()
        )
        consent = bool(
            stdin_is_interactive() and core.prompt_input("Continue?", default="n")
        )
    config._outside_project_consent = consent
    return consent


def ensure_outside_project_allowed():
    """Raise `OutsideProjectError` unless installing outside a Project is allowed."""
    from davos import config
    if (
            config.allow_outside_project or
            env_allows_outside_project() or
            config._outside_project_consent
    ):
        return
    raise OutsideProjectError(
        "davos will not install packages outside a Project without your "
        "consent. Turn Projects back on with davos.use_default_project(), or "
        "opt in with davos.config.allow_outside_project = True or the "
        "environment variable DAVOS_ALLOW_OUTSIDE_PROJECT=1."
    )
