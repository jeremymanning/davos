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
    (highlighted) cell for execution once the page's IOPub connection to
    the restarted kernel is up (the IOPub status of a kernel_info request
    has reached the page; after 120 s, queued anyway with a console
    warning). When using `davos`,
    this is useful when a different version of a smuggled package was
    previously imported during the current interpreter session and
    cannot be replaced in it.

- `JS_FUNCTIONS.jupyter.requestRestart`
    Defines `davosRequestRestart(element, kernelId, createdAt, maxAge,
    nonce)`
    (used by `davos.implementations.jupyter.auto_restart_rerun`): in
    JupyterLab and Notebook 7, runs JupyterLab's "restart kernel and run
    up to selected cell" command on the running cell's notebook (found
    through the React props of toolbar buttons), or restarts the kernel
    through the Jupyter server's REST API where that command can't be
    found or this notebook can't be made the current one; in the
    classic Notebook, calls `restartRunCellsAbove`. It acts only on a
    live request, never when a saved notebook replays the output, and
    at most once per request in a browser (however many views of the
    notebook run the output). It reads one test-only switch,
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
                /*
                 * Queue the cells only once this page's IOPub connection to
                 * the new kernel is up, or the first output of the first
                 * cell can be lost. `kernel.restart` calls its callback when
                 * the restart request returns, before the new kernel runs,
                 * and Jupyter Server sends the queued cells on without
                 * checking IOPub if it still thinks the kernel is busy
                 * (davos always restarts a busy kernel, and the old
                 * kernel's last "idle" can be lost in the restart). So, as
                 * the classic Notebook's own Restart & Run All does, wait
                 * until the kernel is ready, then send kernel_info requests
                 * until the IOPub status of one reaches this page. If that
                 * hasn't happened 120 s after the restart, queue the cells
                 * anyway (they run once the kernel is connected), and say
                 * so in the console.
                 */
                let queued = false;
                const queueOnce = function(reason) {
                    if (queued) {
                        return;
                    }
                    queued = true;
                    if (reason) {
                        console.warn('davos: ' + reason + '; running the cells anyway ' +
                                     '(the first output of the first cell may be missing)');
                    }
                    queueCellsAndResetSelection();
                };
                const probeIopub = function() {
                    if (queued) {
                        return;
                    }
                    notebook.kernel.send_shell_message(
                        'kernel_info_request', {}, {iopub: {status: () => queueOnce(null)}}
                    );
                    setTimeout(probeIopub, 500);
                };
                notebook.kernel.restart(function() {
                    notebook.events.one('kernel_ready.Kernel', probeIopub);
                    setTimeout(function() {
                        queueOnce('no message of the restarted kernel reached this page within 120 s');
                    }, 120000);
                });
            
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
             *   command registry through the React props of toolbar buttons, make
             *   this cell's notebook the current one (`tabsmenu:activate-by-id`:
             *   JupyterLab < 4.1 runs the command below on the current notebook,
             *   whatever its `widgetId`), and run `notebook:restart-and-run-to-selected`
             *   on it (JupyterLab asks "Restart Kernel?"). Cancel restarts nothing.
             * - No registry found, no way to make this notebook the current one
             *   (no `tabsmenu:activate-by-id` and more than one notebook in the
             *   page), or a command failed: restart the kernel `kernelId` through
             *   the server's REST API; the cells are not rerun (the note the kernel
             *   wrote before this output says to run them).
             *
             * Each request acts at most once in a browser. The first view of the
             * output to get here records `nonce` in localStorage (in a page
             * global where localStorage can't be used); any other view of it (a
             * second tab, JupyterLab's "New View for Notebook") and any later run
             * of it (reloading a saved notebook) does nothing.
             *
             * Replay guard: a saved notebook keeps this output, and a trusted one
             * runs it again when it is opened (also in another browser). Before
             * doing anything, the kernel's state is read from the server: the
             * request is acted on only if the kernel exists, is busy (waiting for
             * this restart) and the request is younger than `maxAge` seconds by the
             * server's clock. If the state can't be read, nothing is done.
             *
             * Test-only: `window.__davos_test_options__ = {skipRegistry: true}`, set
             * by davos's browser tests before the page loads, skips the registry
             * lookup so the REST fallback runs. davos never sets it.
             *
             * @param {Object} element - the output element (jQuery object in classic).
             * @param {String} kernelId - the kernel to restart.
             * @param {Number} createdAt - when the kernel made the request (epoch s).
             * @param {Number} maxAge - seconds after which the request is stale.
             * @param {String} nonce - this request's id, made by the kernel.
             */
            const davosRequestRestart = async function(element, kernelId, createdAt, maxAge, nonce) {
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

                // why this request must not be acted on, or null if it is live
                const notLiveReason = async function() {
                    let kernel = null;
                    let serverDate = NaN;
                    try {
                        const response = await fetch(kernelUrl, {credentials: 'same-origin', cache: 'no-store'});
                        if (!response.ok) {
                            return 'could not read the kernel\\'s state from the server: HTTP ' + response.status;
                        }
                        kernel = await response.json();
                        serverDate = Date.parse(response.headers.get('Date') || '');
                    } catch (e) {
                        return 'could not read the kernel\\'s state from the server: ' + e;
                    }
                    const now = Number.isNaN(serverDate) ? Date.now() : serverDate;
                    const age = now / 1000 - createdAt;
                    if (!kernel || kernel.execution_state !== 'busy') {
                        return 'this request is not live: the kernel is ' + (kernel && kernel.execution_state) +
                            ', not waiting for it (a saved output)';
                    }
                    if (age > maxAge) {
                        return 'this request is not live: it is ' + Math.round(age) + ' s old (a saved output)';
                    }
                    return null;
                };

                // true for the first view of this request in this browser, false for any other
                const claim = async function() {
                    const key = 'davos-restart-' + nonce;
                    const mine = Math.random().toString(36).slice(2) + '-' + Date.now();
                    let storage = null;
                    try {
                        storage = window.localStorage;
                        storage.setItem('davos-restart-probe', '1');
                        storage.removeItem('davos-restart-probe');
                    } catch (e) {
                        storage = null;
                    }
                    if (storage === null) {
                        const seen = window.__davos_restart_requests__ = window.__davos_restart_requests__ || {};
                        if (seen[nonce]) {
                            return false;
                        }
                        seen[nonce] = true;
                        return true;
                    }
                    if (storage.getItem(key) !== null) {
                        return false;
                    }
                    storage.setItem(key, JSON.stringify({at: Date.now(), by: mine}));
                    // two tabs can both get here: the last one to write wins
                    await sleep(150);
                    let owner = null;
                    try {
                        owner = JSON.parse(storage.getItem(key)).by;
                    } catch (e) {
                        owner = null;
                    }
                    // forget requests older than a day
                    for (let i = storage.length - 1; i >= 0; i--) {
                        const other = storage.key(i);
                        if (other && other.startsWith('davos-restart-') && other !== key) {
                            let at = 0;
                            try {
                                at = JSON.parse(storage.getItem(other)).at;
                            } catch (e) {
                                at = 0;
                            }
                            if (!(Date.now() - at < 86400000)) {
                                storage.removeItem(other);
                            }
                        }
                    }
                    return owner === mine;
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
                const reason = await notLiveReason();
                if (reason !== null) {
                    console.log('davos: not restarting the kernel (' + reason + ')');
                    return;
                }
                if (!(await claim())) {
                    console.log('davos: not restarting the kernel (this request was already handled in this browser)');
                    return;
                }
                if (classic) {
                    restartRunCellsAbove();
                    return;
                }
                const cell = element.closest ? element.closest('.jp-Cell') : null;
                const panel = element.closest ? element.closest('.jp-NotebookPanel') : null;
                if (cell && panel && !testOptions.skipRegistry) {
                    try {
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
                        if (!commands) {
                            throw new Error('JupyterLab\\'s command registry was not found');
                        }
                        if (commands.hasCommand('tabsmenu:activate-by-id')) {
                            await commands.execute('tabsmenu:activate-by-id', {id: panel.id});
                        } else if (document.querySelectorAll('.jp-NotebookPanel').length !== 1) {
                            // JupyterLab < 4.1 would restart the current notebook's kernel
                            throw new Error('this notebook can\\'t be made the current one');
                        }
                        // resolves when done; a cancelled dialog restarts nothing
                        await commands.execute('notebook:restart-and-run-to-selected', {widgetId: panel.id});
                        return;
                    } catch (e) {
                        console.warn('davos: the restart command could not be used (' + e +
                            '); restarting the kernel through the server');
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
