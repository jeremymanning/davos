"""Helper function implementations specific to Google Colab notebooks."""


__all__ = ['auto_restart_rerun', 'prompt_restart_rerun_buttons']


import uuid

from IPython.core.display import _display_mimetype


def auto_restart_rerun(pkgs, timeout, on_request):    # pylint: disable=unused-argument
    """
    Colab-specific implementation of `auto_restart_rerun`.

    Raises `NotImplementedError` whenever called, though this should
    never happen except when done intentionally as trying to set
    `davos.auto_rerun = True` should raise an error. This feature is not
    available in Colab notebooks because it requires accessing the
    notebook frontend through the `colab.global.notebook` JavaScript
    object, which Colab blocks you from doing from the kernel.

    Parameters
    ----------
    pkgs : sequence of str
        The imported distributions a restart would replace.
    timeout : float
        Seconds to wait for the restart.
    on_request : callable
        Not called (no restart is asked for).

    Raises
    -------
    NotImplementedError
        In all cases.
    """
    raise NotImplementedError(
        "automatic rerunning of cells not available in Colaboratory (this "
        "function should not be reachable through normal use)."
    )


def prompt_restart_rerun_buttons(pkgs):
    """
    Colab-specific implementation of `prompt_restart_rerun_buttons`.

    Displays Colab's own warning that the runtime must be restarted to
    use the new versions of `pkgs`, with its restart button. The output
    is exactly what Colab publishes after a `!pip install` that changed
    an imported package (`google.colab._pip.print_previous_import_warning`):
    the `application/vnd.colab-display-data+json` MIME type with
    `{"pip_warning": {"packages": [<name>, ...]}, "id": <hex uuid>}`.
    Colab's own code has published only that shape (a list since 2018,
    with an `id` since 2024); in hosted Colab (2026-12), davos's earlier
    `packages` string without an `id` showed no button.

    Parameters
    ----------
    pkgs : sequence of str
        The imported distributions a restart would replace.
    """
    _display_mimetype(
        "application/vnd.colab-display-data+json",
        (
            {
                'pip_warning': {'packages': sorted(pkgs)},
                'id': uuid.uuid4().hex,
            },
        ),
        raw=True
    )
