"""Helper function implementations specific to Jupyter notebooks."""


__all__ = ['JS_SETTLE', 'auto_restart_rerun', 'prompt_restart_rerun_buttons']


import json
import secrets
import sys
import time
from textwrap import dedent

from IPython.display import display, Javascript

from davos.implementations.js_functions import JS_FUNCTIONS


# seconds after which the JavaScript output of `auto_restart_rerun` is
# replaced (it has run by then), so a saved notebook doesn't contain it
JS_SETTLE = 3.0
# how much longer than the kernel's wait the restart request stays valid
# (the JavaScript's replay guard)
_REQUEST_MARGIN = 5.0
# identifies this kernel process in its restart requests (a restarted
# kernel keeps its kernel id): the page restarts each process once
_PROCESS_ID = secrets.token_hex(16)


def _restart_message(pkgs):
    return (
        "davos asked the notebook to restart the kernel and rerun the "
        f"cells up to this one (needed for {', '.join(pkgs)}). If the "
        "kernel restarts but the cells don't run again, run them yourself."
    )


def auto_restart_rerun(pkgs, timeout, on_request):
    """
    Jupyter-specific implementation of `auto_restart_rerun`.

    Asks the notebook front-end to restart the kernel and rerun the
    cells up to and including the running one, then waits until
    `timeout` seconds (counted from the call) have passed. Called by
    `davos.core.restart.handle_conflict` when `davos.auto_rerun` is
    `True` and restarting the kernel can resolve an imported-package
    conflict.

    Prints a note saying what was asked (always, even with
    `davos.suppress_stdout`: it stays in the cell if the cells aren't
    rerun), then displays a JavaScript output
    (`JS_FUNCTIONS.jupyter.requestRestart`): in JupyterLab and Notebook
    7 it runs JupyterLab's "restart kernel" command (JupyterLab asks
    first) and then the ones that run the cells up to this one, or,
    where it can't find those commands, restarts the kernel through the
    Jupyter server's REST API; in the classic Notebook it restarts the
    kernel and reruns the cells. After `JS_SETTLE` seconds the JavaScript
    output is replaced by empty text, so a saved notebook doesn't
    contain it; the JavaScript also refuses to act when it is not run
    for this live request (a saved output in a reopened notebook).

    Parameters
    ----------
    pkgs : sequence of str
        The imported distributions a restart would replace.
    timeout : float
        Seconds to wait for the restart.
    on_request : callable
        Called without arguments just before the request is sent to the
        page. An exception raised before that means the page can't have
        the request; one raised after it, that it can.

    Returns
    -------
    None
        Only if the kernel was not restarted within `timeout` seconds
        (a restart ends this process). The kernel never restarts itself,
        but the request can outlive the wait: JupyterLab's dialog stays
        open until it is answered, and the JavaScript asks the server
        whether the kernel still waits before it restarts anything (not
        after the user clicks Restart in the dialog).

    Notes
    -----
    The wait keeps this cell, and the cells queued after it, from
    running while the restart is on its way. It is bounded, so a
    front-end that can't run the JavaScript, or a restart that is
    cancelled, never hangs the kernel.
    """
    start = time.monotonic()
    # the note first: if the kernel is restarted before JS_SETTLE and the
    # cells aren't rerun, it is what the cell shows (and what is saved)
    print(_restart_message(pkgs), flush=True)
    sys.stderr.flush()
    # pylint: disable-next=import-outside-toplevel
    from davos.core.notebook_path import current_kernel_id
    # the nonce makes the request one-shot in a browser (see the JS)
    call = (
        f"davosRequestRestart(element, {json.dumps(current_kernel_id())}, "
        f"{time.time():.3f}, {float(timeout) + _REQUEST_MARGIN:g}, "
        f"{json.dumps(secrets.token_hex(16))}, {json.dumps(_PROCESS_ID)});"
    )
    js_full = '\n'.join((
        f"{JS_FUNCTIONS.jupyter.restartRunCellsAbove};",
        f"{JS_FUNCTIONS.jupyter.requestRestart};",
        call,
    ))
    on_request()
    # noinspection PyTypeChecker
    handle = display(Javascript(js_full), display_id=True)
    time.sleep(max(0.0, min(JS_SETTLE, timeout - (time.monotonic() - start))))
    handle.update({'text/plain': ''}, raw=True)
    time.sleep(max(0.0, timeout - (time.monotonic() - start)))


def prompt_restart_rerun_buttons(pkgs):
    """
    Jupyter-specific implementation of `prompt_restart_rerun_buttons`.

    In the classic Notebook, displays a "Restart Kernel and Rerun
    Cells" button (via `JS_FUNCTIONS.jupyter.displayButtonPrompt`) that
    restarts the kernel and reruns the cells up to the current one, for
    a restart that can resolve an imported-package conflict with
    `pkgs`. JupyterLab and Notebook 7 show no button (the conflict
    error's note says how to restart). Never blocks: the conflict error
    is raised right after.

    Parameters
    ----------
    pkgs : sequence of str
        The imported distributions a restart would replace.

    See Also
    --------
    JS_FUNCTIONS.jupyter.displayButtonPrompt :
        JavaScript function that displays buttons.
    """
    display_button_prompt_full = dedent(f"""
        if (typeof Jupyter !== 'undefined' && Jupyter.notebook) {{
            {JS_FUNCTIONS.jupyter.restartRunCellsAbove};
            {JS_FUNCTIONS.jupyter.displayButtonPrompt};
            console.warn({json.dumps('davos: restart the kernel to replace ' + ', '.join(pkgs))});
            displayButtonPrompt([
                {{
                    text: 'Restart Kernel and Rerun Cells',
                    onClick: () => {{restartRunCellsAbove();}},
                }},
            ]);
        }}
    """)

    # flush output before creating button display
    sys.stdout.flush()
    sys.stderr.flush()

    display(Javascript(display_button_prompt_full))
