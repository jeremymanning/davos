"""
JavaScript code for interacting with the Jupyter notebook frontend.

This module contains JavaScript code for various `davos` features that
require manipulating with the `Jupyter.notebook` JS object in the
browser. Note that these features are implemented for Jupyter
notebooks only, as Colaboratory heavily restricts communication between
the IPython kernel and notebook frontend. However, they are implemented
for Jupyter notebooks running all `IPython` versions supported by
`davos`.

JavaScript functions in this module are organized in a `DotDict`
instance (see class docstring below) whose keys are function names and
whose values are function definitions:

- `JS_FUNCTIONS.jupyter.restartRunCellsAbove`
    Classic Notebook only (`Jupyter.notebook`): restarts the notebook
    kernel, and queues all cells above and including the current
    (highlighted) cell for execution upon restart. When using `davos`,
    this is useful when a different version of a smuggled package was
    previously imported during the current interpreter session and
    cannot be replaced in it.

- `JS_FUNCTIONS.jupyter.requestRestart`
    Defines `davosRequestRestart(element, kernelId, createdAt, maxAge)`
    (used by `davos.implementations.jupyter.auto_restart_rerun`): in
    JupyterLab and Notebook 7, runs JupyterLab's "restart kernel and run
    up to selected cell" command on the running cell's notebook (found
    through the React props of toolbar buttons), or restarts the kernel
    through the Jupyter server's REST API where that command can't be
    found; in the classic Notebook, calls `restartRunCellsAbove`. It
    acts only on a live request, never when a saved notebook replays
    the output. It reads one test-only switch,
    `window.__davos_test_options__ = {skipRegistry: true}`, which only
    davos's browser tests set (to run the REST fallback); davos never
    sets it.

- `JS_FUNCTIONS.jupyter.displayButtonPrompt`
    Displays any number of buttons in the output area of the current
    cell (classic Notebook; used by
    `davos.implementations.jupyter.prompt_restart_rerun_buttons`, which
    does not wait for a click). Each button can optionally trigger a
    JavaScript callback when clicked. All button elements are removed
    when one is clicked, which prevents multiple selections, removes
    their event listeners, and makes their `id`s available for reuse.
    See function JSDoc for type info and more details.
"""


__all__ = ['DotDict', 'JS_FUNCTIONS']


from collections.abc import MutableMapping
from textwrap import dedent


class DotDict(dict):
    """Simple `dict` subclass that can be accessed like a JS object"""

    __delattr__ = dict.__delitem__
    __getattr__ = dict.__getitem__

    # noinspection PyMissingConstructor
    # pylint: disable=super-init-not-called
    def __init__(self, d):
        """
        Parameters
        ----------
        d : collections.abc.MutableMapping
            A `dict`-like object to be converted to a `DotDict`,
            recursively.
        """
        for k, v in d.items():
            self[k] = v

    def __setitem__(self, key, value):
        if isinstance(value, MutableMapping):
            value = DotDict(value)
        super().__setitem__(key, value)

    def __setattr__(self, name, value):
        self[name] = value


# noinspection ThisExpressionReferencesGlobalObjectJS
# (expressions are passed to
# IPython.display.display(IPython.display.Javascript()), wherein `this`
# refers to the top-level output element for the cell from which it was
# invoked)
# noinspection JSUnusedLocalSymbols
# (accept JS functions defined but not called in language injection)
JS_FUNCTIONS = DotDict({
    'jupyter': {
        'restartRunCellsAbove': dedent("""
            const restartRunCellsAbove = function() {
                const outputArea = this,
                    notebook = Jupyter.notebook,
                    // first cell currently selected, if multiple
                    anchorCellIndex = notebook.get_anchor_index(),
                    // most recently selected cell, if multiple
                    selectedCellIndex = notebook.get_selected_index(),
                    runningCell = outputArea.element.parents('.cell'),
                    allCells = notebook.get_cell_elements(),
                    runningCellIndex = allCells.index(runningCell);

                const queueCellsAndResetSelection = function() {
                    /*
                     * Queue all cells above plus currently running cell. 
                     * Queueing cells unsets currently highlighted selected 
                     * cells, so re-select highlighted cell or group of cells/
                     */
                    // noinspection JSCheckFunctionSignatures
                    notebook.execute_cell_range(0, runningCellIndex + 1);
                    notebook.select(anchorCellIndex);
                    if (selectedCellIndex !== anchorCellIndex) {
                        // select multiple cells without moving anchor
                        notebook.select(selectedCellIndex, false);
                    }
                }
                // pass queueCellsAndResetSelection as callback to run after 
                // notebook kernel restarts and is available
                notebook.kernel.restart(queueCellsAndResetSelection);
            
            // when passed to Ipython.display.display(Ipython.display.Javascript()), 
            // "this" will be the [class=]"output" element of the cell from 
            // which it's displayed
            }.bind(this)
        """),
        'requestRestart': dedent("""
            /**
             * Ask the notebook front-end to restart the kernel `kernelId` and rerun
             * the cells up to the one whose output is `element` (D4).
             *
             * - Classic Notebook (`Jupyter.notebook`): `restartRunCellsAbove()`.
             * - JupyterLab / Notebook 7: select the running cell, find JupyterLab's
             *   command registry through the React props of toolbar buttons, and run
             *   `notebook:restart-and-run-to-selected` on this cell's notebook panel
             *   (JupyterLab asks "Restart Kernel?"). Cancel restarts nothing.
             * - No registry found, or the command failed: restart the kernel through
             *   the server's REST API; the cells are not rerun (the note the kernel
             *   wrote before this output says to run them).
             *
             * Replay guard: a saved notebook keeps this output, and a trusted one
             * runs it again when it is opened. Before doing anything, the kernel's
             * state is read from the server: the request is acted on only if the
             * kernel exists, is busy (waiting for this restart) and the request is
             * younger than `maxAge` seconds by the server's clock.
             *
             * Test-only: `window.__davos_test_options__ = {skipRegistry: true}`, set
             * by davos's browser tests before the page loads, skips the registry
             * lookup so the REST fallback runs. davos never sets it.
             *
             * @param {Object} element - the output element (jQuery object in classic).
             * @param {String} kernelId - the kernel to restart.
             * @param {Number} createdAt - when the kernel made the request (epoch s).
             * @param {Number} maxAge - seconds after which the request is stale.
             */
            const davosRequestRestart = async function(element, kernelId, createdAt, maxAge) {
                const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
                const testOptions = window.__davos_test_options__ || {};
                const classic = typeof Jupyter !== 'undefined' && !!Jupyter.notebook;
                const configData = document.getElementById('jupyter-config-data');
                let baseUrl = null;
                try {
                    baseUrl = configData ? JSON.parse(configData.textContent).baseUrl : null;
                } catch (e) {
                    baseUrl = null;
                }
                baseUrl = baseUrl || document.body.dataset.baseUrl || '/';
                const kernelUrl = baseUrl + 'api/kernels/' + encodeURIComponent(kernelId);

                const isLive = async function() {
                    try {
                        const response = await fetch(kernelUrl, {credentials: 'same-origin', cache: 'no-store'});
                        if (!response.ok) {
                            return false;
                        }
                        const kernel = await response.json();
                        const serverDate = Date.parse(response.headers.get('Date') || '');
                        const now = Number.isNaN(serverDate) ? Date.now() : serverDate;
                        return kernel.execution_state === 'busy' && now / 1000 - createdAt <= maxAge;
                    } catch (e) {
                        return false;
                    }
                };

                const findCommands = function(root) {
                    for (const node of root.querySelectorAll('[data-command], .jp-ToolbarButtonComponent')) {
                        const fiberKey = Object.keys(node).find((k) => k.startsWith('__reactFiber$'));
                        let fiber = fiberKey ? node[fiberKey] : null;
                        for (let depth = 0; fiber && depth < 15; depth++, fiber = fiber.return) {
                            const props = fiber.memoizedProps;
                            if (props && props.commands && typeof props.commands.execute === 'function') {
                                return props.commands;
                            }
                        }
                    }
                    return null;
                };

                await sleep(200);
                if (!(await isLive())) {
                    console.log('davos: not restarting the kernel (this request is not live: a saved output)');
                    return;
                }
                if (classic) {
                    restartRunCellsAbove();
                    return;
                }
                const cell = element.closest ? element.closest('.jp-Cell') : null;
                const panel = element.closest ? element.closest('.jp-NotebookPanel') : null;
                if (cell && panel && !testOptions.skipRegistry) {
                    const prompt = cell.querySelector('.jp-InputArea-prompt');
                    if (prompt) {
                        const rect = prompt.getBoundingClientRect();
                        const init = {
                            bubbles: true, cancelable: true, view: window, button: 0,
                            clientX: rect.left + rect.width / 2, clientY: rect.top + rect.height / 2,
                        };
                        for (const type of ['mousedown', 'mouseup', 'click']) {
                            prompt.dispatchEvent(new MouseEvent(type, init));
                        }
                    }
                    await sleep(1000);
                    const commands = findCommands(panel) || findCommands(document);
                    if (commands) {
                        try {
                            if (commands.hasCommand('tabsmenu:activate-by-id')) {
                                // JupyterLab < 4.1 runs the command below on the current
                                // notebook, whatever its widgetId: make it this one
                                await commands.execute('tabsmenu:activate-by-id', {id: panel.id}).catch(() => {});
                            }
                            // resolves when done; a cancelled dialog restarts nothing
                            await commands.execute('notebook:restart-and-run-to-selected', {widgetId: panel.id});
                            return;
                        } catch (e) {
                            console.warn('davos: the restart command failed (' + e + '); restarting the kernel through the server');
                        }
                    }
                }
                const xsrf = document.cookie.match(/(?:^|;\\s*)_xsrf=([^;]*)/);
                try {
                    const response = await fetch(kernelUrl + '/restart', {
                        method: 'POST',
                        credentials: 'same-origin',
                        headers: {'X-XSRFToken': xsrf ? decodeURIComponent(xsrf[1]) : ''},
                    });
                    if (!response.ok) {
                        console.warn('davos: restarting the kernel failed (HTTP ' + response.status + ')');
                    }
                } catch (e) {
                    console.warn('davos: restarting the kernel failed (' + e + ')');
                }
            }
        """),
        'displayButtonPrompt': dedent("""
            /**
             * Display one or more buttons in the output area of the cell
             * (classic Notebook: `element` is a jQuery object). Nothing is
             * sent to the kernel, and nothing waits for a click.
             *
             * @param {Object[]} buttonArgs - Array of objects containing data
             *     for each button to be displayed.
             * @param {String} [buttonArgs[].text=""] - Text label for the
             *     given button. Defaults to "Button <index>".
             * @param {Function} [buttonArgs[].onClick] - Callback executed
             *     when the given button is clicked. Defaults to a noop.
             * @param {String} [buttonArgs[].id] - Optional id for the given
             *     button element.
             */
            const displayButtonPrompt = function(buttonArgs) {
                const outputDisplayArea = element[0];
                buttonArgs.forEach(function (buttonObj, ix) {
                    const buttonElement = document.createElement('BUTTON');
                    buttonElement.style.marginLeft = '1rem';
                    buttonElement.classList.add('davos', 'prompt-button');
                    if (typeof buttonObj.id !== 'undefined') {
                        buttonElement.id = buttonObj.id;
                    }
                    if (typeof buttonObj.text === 'undefined') {
                        buttonElement.textContent = `Button ${ix}`;
                    } else {
                        buttonElement.textContent = buttonObj.text;
                    }
                    const onClick = buttonObj.onClick || (() => {});
                    buttonElement.addEventListener('click', () => {
                        // remove the buttons, then run the clicked one's callback
                        outputDisplayArea.remove();
                        onClick();
                    });
                    outputDisplayArea.appendChild(buttonElement);
                });
            }
        """)    # noqa: E124
    }
})
