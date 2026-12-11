"""Helper function implementations specific to Jupyter notebooks."""


__all__ = ['auto_restart_rerun', 'prompt_restart_rerun_buttons']


import sys
import time
from textwrap import dedent

from IPython.display import display, Javascript

from davos import config
from davos.implementations.js_functions import JS_FUNCTIONS


def auto_restart_rerun(pkgs, timeout):
    """
    Jupyter-specific implementation of `auto_restart_rerun`.

    Asks the notebook front-end to restart the kernel and rerun the
    cells up to and including the running one (a JavaScript output that
    calls `JS_FUNCTIONS.jupyter.restartRunCellsAbove`, which needs the
    classic Notebook's `Jupyter.notebook` object), then waits up to
    `timeout` seconds for the restart. Called by
    `davos.core.restart.handle_conflict` when `davos.auto_rerun` is
    `True` and restarting the kernel can resolve an imported-package
    conflict.

    Parameters
    ----------
    pkgs : sequence of str
        The imported distributions a restart would replace.
    timeout : float
        Seconds to wait for the restart.

    Returns
    -------
    None
        Only if the kernel was not restarted within `timeout` seconds
        (a restart ends this process). The kernel never restarts itself.

    See Also
    --------
    JS_FUNCTIONS.jupyter.restartRunCellsAbove :
        JavaScript function that restarts kernel and reruns cells above

    Notes
    -----
    1. The message displayed before restarting the kernel can be
       silenced by setting `davos.suppress_stdout` to `True`.
    2. The wait keeps this cell, and the cells queued after it, from
       running while the restart is on its way (a restart is often not
       instantaneous). It is bounded, so a front-end that can't run the
       JavaScript, or a restart that is cancelled, never hangs the
       kernel.
    """
    msg = (
        "Restarting kernel and rerunning cells (required to smuggle "
        f"{', '.join(pkgs)})..."
    )

    js_full = dedent(f"""
        {JS_FUNCTIONS.jupyter.restartRunCellsAbove};
        console.log('restartRunCellsAbove defined');

        console.log(`{msg}`);
        restartRunCellsAbove();
    """)

    if not config.suppress_stdout:
        print(f"\033[0;31;1m{msg}\033[0m")

    # flush output before creating display
    sys.stdout.flush()
    sys.stderr.flush()

    # noinspection PyTypeChecker
    display(Javascript(js_full))
    time.sleep(timeout)


def prompt_restart_rerun_buttons(pkgs):
    """
    Jupyter-specific implementation of `prompt_restart_rerun_buttons`.

    Displays a button (via `JS_FUNCTIONS.jupyter.displayButtonPrompt`)
    that restarts the kernel and reruns the cells up to the current
    one, for a restart that can resolve an imported-package conflict
    with `pkgs`. Never blocks: the conflict error is raised right after
    (its note says how to restart by hand).

    Parameters
    ----------
    pkgs : sequence of str
        The imported distributions a restart would replace.

    See Also
    --------
    JS_FUNCTIONS.jupyter.displayButtonPrompt :
        JavaScript function that displays buttons.
    """
    if getattr(config.ipython_shell, 'kernel', None) is None:
        # an IPython shell without a kernel (terminal, embedded): no
        # front-end could show the button (only its repr would print)
        return
    # noinspection JSUnusedLocalSymbols,JSUnresolvedFunction
    button_args = dedent("""
        const buttonArgs = [
            {
                text: 'Restart Kernel and Rerun Cells',
                onClick: () => {restartRunCellsAbove();},
            },
        ]
    """)
    display_button_prompt_full = dedent(f"""
        {JS_FUNCTIONS.jupyter.restartRunCellsAbove};
        console.log('restartRunCellsAbove defined');

        {JS_FUNCTIONS.jupyter.displayButtonPrompt};
        console.log('displayButtonPrompt defined');

        {button_args};
        console.warn(`davos: restart the kernel to replace {', '.join(pkgs)}`);
        displayButtonPrompt(buttonArgs, false);
    """)

    # flush output before creating button display
    sys.stdout.flush()
    sys.stderr.flush()

    display(Javascript(display_button_prompt_full))
