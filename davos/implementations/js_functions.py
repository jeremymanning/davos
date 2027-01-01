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
    warning). When using `davos`, this is useful when a different
    version of a smuggled package was previously imported during the
    current interpreter session and cannot be replaced in it.

- `JS_FUNCTIONS.jupyter.requestRestart`
    Defines `davosRequestRestart(element, kernelId, createdAt, maxAge,
    nonce, processId)` (used by
    `davos.implementations.jupyter.auto_restart_rerun`): in JupyterLab
    and Notebook 7, runs JupyterLab's "restart kernel" command on the
    running cell's notebook (the command registry is found through the
    React props of toolbar buttons), waits for the page's IOPub
    connection to the restarted kernel, and runs the cells up to the
    running one with JupyterLab's commands for that. It restarts the
    kernel through the Jupyter server's REST API
    where those commands can't be found or this notebook can't be made
    the current one; in the classic Notebook, calls `restartRunCellsAbove`.
    It acts only on a live request (checked first, and again just before
    the restart), never when a saved notebook replays the output or the
    kernel has stopped waiting, and at most once per request in a
    browser (however many views of the notebook run the output). If the
    running cell can't be selected in the notebook (e.g. it is out of
    the page), the kernel is restarted and the cells are not rerun. It
    reads two test-only switches in `window.__davos_test_options__`,
    which only davos's browser tests set: `{skipRegistry: true}` runs
    the REST fallback, and `{dialogWait: <ms>}` replaces the 10 minutes
    it waits for an open dialog to close. davos never sets them.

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
            // `onFailed` (optional) is called if the server could not restart the kernel
            const restartRunCellsAbove = function(onFailed) {
                const outputArea = this,
                    notebook = Jupyter.notebook,
                    runningCell = outputArea.element.parents('.cell');

                const queueCellsAndResetSelection = function() {
                    // read when the cells are queued, not before the restart (which can
                    // take a while): cells can be added, moved or selected meanwhile
                    // first cell currently selected, if multiple
                    const anchorCellIndex = notebook.get_anchor_index(),
                        // most recently selected cell, if multiple
                        selectedCellIndex = notebook.get_selected_index(),
                        allCells = notebook.get_cell_elements(),
                        // -1 (no cell is run) if the cell was deleted
                        runningCellIndex = allCells.index(runningCell),
                        // where the user is typing, if anywhere
                        focused = document.activeElement;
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
                    // Queueing cells also puts the notebook in command mode, where the
                    // keys the user goes on typing would run as shortcuts. Focusing the
                    // editor again puts it back in edit mode
                    if (focused && focused !== document.activeElement && focused.isConnected) {
                        focused.focus({preventScroll: true});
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
                }, onFailed);
            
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
             * - JupyterLab / Notebook 7: find JupyterLab's command registry through
             *   the React props of toolbar buttons, and do what its
             *   `notebook:restart-and-run-to-selected` does with the three commands
             *   that one consists of (see `restartWaitAndRun`):
             *   `notebook:restart-kernel` (JupyterLab asks "Restart Kernel?"; Cancel
             *   restarts nothing), then `notebook:run-all-above` and
             *   `notebook:run-cell`. In between, davos waits for the page's IOPub
             *   connection to the new kernel and selects the running cell; afterwards it
             *   gives the user's selection and focus back at once, so that the keys the
             *   user is typing still go where they went. (The single
             *   command puts the notebook in command mode when it runs the cells, where
             *   those keys are shortcuts that insert, cut or change cells.)
             *   JupyterLab < 4.4 runs the commands on the current notebook, whatever
             *   their `widgetId`: there, make this cell's notebook the current one just
             *   before the commands (without showing its tab), and the user's again just
             *   after them. That can't be done while a JupyterLab dialog is open (it keeps the
             *   focus events from the notebooks), unless this notebook is the current one
             *   already: wait until the dialog is closed. Before the restart, as long as the
             *   request is live (below); after it, for at most 10 minutes (the kernel no
             *   longer waits; while the dialog is open the user can't run cells in this page,
             *   so a late rerun repeats nothing, but after that long they have probably left,
             *   or use the kernel from elsewhere). If the notebook can't be made the current
             *   one all the same, no command is run: the kernel is restarted through the REST
             *   API (below), or, if that happens after the restart, the cells are not rerun.
             *   If the running cell can't be selected, run only
             *   `notebook:restart-kernel`: the cells are not rerun (the note the
             *   kernel wrote before this output says to run them). That is so if the cell
             *   is scrolled out of view (JupyterLab takes it out of the page if its
             *   `windowingMode` setting is "full"), was deleted or moved, or had its
             *   output collapsed before this ran, and for a conflict in a code console
             *   attached to a notebook's kernel.
             * - No registry found, no way to make this notebook the current one
             *   (e.g. no `tabsmenu:activate-by-id` and more than one notebook in the
             *   page), one of the commands missing (no JupyterLab 4 release so far), or no
             *   notebook in the page that is known to use this kernel (e.g. a code console
             *   with its own kernel): restart the kernel `kernelId` through the server's
             *   REST API. Only then is it restarted without a dialog (on
             *   purpose: `davos.auto_rerun` asked for it), and the cells are not rerun.
             *   Never once a restart command was run: it asked the user, and the kernel
             *   may have been restarted even if it failed.
             *
             * The kernel replaces this output about 3 s after displaying it (`JS_SETTLE`),
             * which takes `element` out of the page, and the user can go on using the page.
             * A slow server, or a browser that slows the timers of a background tab, can
             * take longer than that: so the running cell and its notebook are looked up
             * before the first request to the server and kept, and the cell is selected
             * only after the last one.
             *
             * Each request acts at most once in a browser. The first view of the
             * output to get here records `nonce` in localStorage (in a page
             * global where localStorage can't be used); any other view of it (a
             * second tab, JupyterLab's "New View for Notebook") and any later run
             * of it (reloading a saved notebook) does nothing. A view that isn't in a
             * notebook cell waits a moment first, so that the cell's own output, which
             * can rerun the cells, is the one that acts.
             *
             * The kernel waits for `maxAge` seconds minus a margin and then raises its
             * error, so the same check (below) is repeated just before anything is
             * restarted (in JupyterLab, before its dialog is shown): a request the
             * kernel has given up on restarts nothing. Restart clicked in a dialog
             * that is still open then restarts the kernel and reruns the cells.
             *
             * One restart per kernel process: Jupyter interrupts the kernel before it
             * restarts it, so a cell that catches the error can go on to another
             * conflict and make a second request. It can reach the page only after the
             * restart (Jupyter Server replays such messages), when the new kernel is
             * busy with the rerun: a request made by a process that this page has
             * already asked to restart does nothing, unless that restart was cancelled
             * or the process made the request more than 10 s after the restart ended or
             * failed (so it was not restarted).
             *
             * Replay guard: a saved notebook keeps this output, and a trusted one
             * runs it again when it is opened (also in another browser). Before
             * doing anything, the kernel's state is read from the server: the
             * request is acted on only if the kernel exists, is busy (waiting for
             * this restart) and the request is younger than `maxAge` seconds by the
             * server's clock. If the state can't be read, nothing is done.
             *
             * Test-only: `window.__davos_test_options__`, set by davos's browser tests
             * before the page loads. `{skipRegistry: true}` skips the registry lookup so the
             * REST fallback runs; `{dialogWait: <ms>}` replaces the 10 minutes above. davos
             * never sets it.
             *
             * @param {Object} element - the output element (jQuery object in classic).
             * @param {String} kernelId - the kernel to restart.
             * @param {Number} createdAt - when the kernel made the request (epoch s).
             * @param {Number} maxAge - seconds after which the request is stale.
             * @param {String} nonce - this request's id, made by the kernel.
             * @param {String} processId - the id of the kernel process that made the
             *   request (a restarted kernel keeps `kernelId`, but is a new process).
             */
            const davosRequestRestart = async function(element, kernelId, createdAt, maxAge, nonce, processId) {
                const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
                const testOptions = window.__davos_test_options__ || {};
                const classic = typeof Jupyter !== 'undefined' && !!Jupyter.notebook;
                const configData = document.getElementById('jupyter-config-data');
                let config = {};
                try {
                    config = JSON.parse(configData.textContent) || {};
                } catch (e) {
                    config = {};  // (the classic Notebook has none)
                }
                const baseUrl = config.baseUrl || document.body.dataset.baseUrl || '/';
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
                            ', not waiting for it (a saved output, or davos stopped waiting)';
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

                // JupyterLab / Notebook 7: the running cell and its notebook
                let cell = null;
                let panel = null;
                // (what was found is kept: `element` is taken out of the page after `JS_SETTLE`)
                const lookUpCell = function() {
                    if (!classic && element.closest) {
                        // (a code console's cells are `.jp-Cell`s too)
                        cell = cell || element.closest('.jp-NotebookPanel .jp-Cell');
                        panel = panel || element.closest('.jp-NotebookPanel');
                    }
                };

                // the first result of `pick(props)` that isn't null, over the React props of the
                // toolbar buttons in `root` and of the components they are in
                const findInProps = function(root, pick) {
                    for (const node of root.querySelectorAll('[data-command], .jp-ToolbarButtonComponent')) {
                        const fiberKey = Object.keys(node).find((k) => k.startsWith('__reactFiber$'));
                        let fiber = fiberKey ? node[fiberKey] : null;
                        for (let depth = 0; fiber && depth < 15; depth++, fiber = fiber.return) {
                            const found = fiber.memoizedProps ? pick(fiber.memoizedProps) : null;
                            if (found) {
                                return found;
                            }
                        }
                    }
                    return null;
                };
                const findCommands = (root) => findInProps(root, (props) =>
                    props.commands && typeof props.commands.execute === 'function' ? props.commands : null);
                // a notebook's connection to the kernel `kernelId`. The kernel name button has it, but in a
                // narrow panel JupyterLab moves that button to a popup outside the panel; the save button,
                // the first in the toolbar, has the notebook's context (which sends its signal). (A code
                // console attached to the kernel has its own connection: not that one)
                const findKernel = (root) => findInProps(root, (props) => {
                    const context = props.sessionContext ||
                        (props.signal && props.signal.sender && props.signal.sender.sessionContext);
                    const session = context && context.session;
                    const kernel = session && session.type === 'notebook' && session.kernel;
                    return kernel && kernel.id === kernelId && typeof kernel.requestKernelInfo === 'function'
                        ? kernel : null;
                });

                const ACTIVATE = 'tabsmenu:activate-by-id';
                // is the tab `id` the current one?
                const isCurrent = (commands, id) => commands.hasCommand(ACTIVATE) && commands.isToggled(ACTIVATE, {id: id});
                // Make the tab whose content is `node` the current one. JupyterLab learns which one that is from the
                // focus events it gets; this one makes the change at once, moves neither the focus nor the shown tab,
                // and also arrives while the browser window doesn't have the focus (`focus()` then sends no events)
                const makeCurrent = (node) => node.dispatchEvent(new FocusEvent('focus'));

                // JupyterLab < 4.4 runs the commands on the current notebook, whatever their `widgetId` (a page of
                // Notebook 7, whose version is 7.x, has one notebook)
                const [major, minor] = String(config.appVersion).split('.').map(Number);
                const usesWidgetId = major > 4 || (major === 4 && minor >= 4);

                // (a dialog is taken out of the page when it is closed)
                const dialogIsOpen = () => document.querySelector('.jp-Dialog') !== null;
                // resolves when no JupyterLab dialog is open, at the latest after `atMost` ms
                const dialogClosed = async function(atMost) {
                    const deadline = Date.now() + atMost;
                    while (dialogIsOpen() && Date.now() < deadline) {
                        await sleep(50);
                    }
                };

                /*
                 * Do the notebook commands act on the running cell's notebook? Make it the
                 * current one if they need that and it isn't. Never run a command if this is
                 * false, and never await anything between this and a command: it would act on
                 * another notebook.
                 */
                const actsOnPanel = function(commands) {
                    if (usesWidgetId) {
                        return true;
                    }
                    const panels = Array.from(document.querySelectorAll('.jp-NotebookPanel'));
                    if (!commands.hasCommand(ACTIVATE)) {
                        return panels.length === 1 && panels[0] === panel;
                    }
                    // The commands act on the last notebook that was current or, if none had the focus then, was
                    // opened since. They are enabled only if it is the page's current tab too
                    const acts = () => isCurrent(commands, panel.id) && commands.isEnabled('notebook:run-cell');
                    // (an open dialog would stop the events, and move the focus to its default button)
                    if (!acts() && !dialogIsOpen()) {
                        // (if another notebook was opened since, only a change of the current one counts)
                        panels.filter((other) => other !== panel).slice(0, 1).concat(panel).forEach(makeCurrent);
                    }
                    return acts();
                };

                /*
                 * The user may be typing in another cell, notebook or tab. Running the cells
                 * makes the smuggle's cell the active one and puts the notebook in command mode,
                 * where the keys typed next would be notebook shortcuts on it (insert, cut or
                 * delete a cell). So: call `keepFocus` first, then change the selection and start
                 * the commands (they read it as they start), and call the function `keepFocus`
                 * returned before anything is awaited: no key can come in between. It also makes
                 * the tab that was the current one that again (see `actsOnPanel`).
                 */
                const keepFocus = function(commands) {
                    const focused = document.activeElement;
                    const tab = Array.from(document.querySelectorAll('.lm-DockPanel-widget'))
                        .find((widget) => widget.id && isCurrent(commands, widget.id));
                    const focus = function() {
                        if (document.activeElement === focused) {
                            return;
                        }
                        if (focused && focused !== document.body && focused.isConnected) {
                            focused.focus({preventScroll: true});
                        } else if (document.activeElement) {
                            document.activeElement.blur();
                        }
                    };
                    return function() {
                        focus();
                        if (tab && !isCurrent(commands, tab.id)) {
                            makeCurrent(tab);
                            if (!tab.contains(document.activeElement)) {
                                tab.dispatchEvent(new FocusEvent('blur'));  // (current, but without the focus)
                            }
                        }
                    };
                };

                // can the running cell be selected? Not if it isn't known, was deleted, or is scrolled out of view
                // and JupyterLab has taken it out of the page (code cells are only hidden): running it would
                // scroll to it, and JupyterLab 4.0 then takes the cell the user is typing in out of the page
                const canSelect = () => !!cell && cell.isConnected && cell.style.display !== 'none';

                /*
                 * Select the cells in `cells` (in order, without gaps) in the running cell's
                 * notebook, and make `active` (one of them) the active one: the one the commands
                 * and command-mode keys act on. JupyterLab makes a cell active when it gets the
                 * focus; the event does it without moving the focus, which a click would do (also
                 * a moment later, and out of an open dialog).
                 */
                const select = function(run, cells, active) {
                    const activate = (target) => target.dispatchEvent(new FocusEvent('focusin', {bubbles: true}));
                    // (JupyterLab can take cells out of the page, but numbers them)
                    const index = (target) => Number(target.dataset.windowedListIndex);
                    activate(cells[0]);
                    run('notebook:deselect-all');
                    for (let i = index(cells[0]); i < index(cells[cells.length - 1]); i++) {
                        run('notebook:extend-marked-cells-below');
                    }
                    activate(active);
                };

                /*
                 * What `notebook:restart-and-run-to-selected` does (restart, run the
                 * cells above, run the cell), with a wait for the new kernel's IOPub
                 * after the restart. Before JupyterLab 4.6.6, the page holds the cells
                 * during a restart only until any message reaches it, and the old
                 * kernel's last messages do; Jupyter Server doesn't check IOPub either
                 * if it still thinks the kernel is busy (davos always restarts a busy
                 * kernel). Later releases hold them until a kernel_info request of
                 * their own is done, or for 3 s. `requestKernelInfo()` resolves once the
                 * reply and the IOPub "idle" of its request have reached the page; an
                 * "idle" can be lost, so send one every 500 ms until one resolves (at
                 * most 120 s). If `kernel` (the page's connection) wasn't found, don't
                 * wait. False if the user cancelled the restart.
                 */
                const restartWaitAndRun = async function(commands, kernel, giveFocusBack) {
                    // (4.4.0 calls it `semanticWidget`, later releases `widgetId` too)
                    const args = {widgetId: panel.id, semanticWidget: panel.id, activate: false};
                    const rerun = canSelect();
                    if (!rerun) {
                        console.warn('davos: the running cell can\\'t be selected in the notebook, so the cells ' +
                            'will not be run again after the restart; run them yourself');
                    }
                    const run = (command) => commands.execute(command, args);
                    const restarting = run('notebook:restart-kernel');
                    giveFocusBack();
                    if (!(await restarting)) {
                        return false;
                    }
                    if (!rerun) {
                        return true;
                    }
                    try {
                        let ready = !kernel;
                        const deadline = Date.now() + 120000;
                        while (!ready && Date.now() < deadline) {
                            // rejects while the page isn't connected to the kernel
                            kernel.requestKernelInfo().then(() => { ready = true; }, () => {});
                            for (let waited = 0; !ready && waited < 500; waited += 20) {
                                await sleep(20);
                            }
                        }
                        if (!ready) {
                            console.warn('davos: no message of the restarted kernel reached this page within ' +
                                '120 s; running the cells anyway (the first output of the first cell may be missing)');
                        }
                        // the user may have gone to another cell or notebook since the restart
                        let giveFocusBackAgain = keepFocus(commands);
                        const closedBy = Date.now() + (testOptions.dialogWait || 600000);
                        while (canSelect() && !actsOnPanel(commands) && dialogIsOpen() && Date.now() < closedBy) {
                            giveFocusBackAgain();
                            await dialogClosed(closedBy - Date.now());
                            giveFocusBackAgain = keepFocus(commands);
                        }
                        let runs = [];
                        try {
                            if (!canSelect()) {
                                throw new Error('the cell can\\'t be selected');
                            }
                            if (!actsOnPanel(commands)) {
                                throw new Error('its notebook can\\'t be made the current one');
                            }
                            const active = panel.querySelector('.jp-Cell.jp-mod-active');
                            const selected = Array.from(panel.querySelectorAll('.jp-Cell.jp-mod-selected'));
                            select(run, [cell], cell);
                            // (a notebook that has the focus when its cells are run takes it again a moment
                            // later; and an editor that keeps it doesn't put the notebook back in edit mode)
                            // Only there: elsewhere the user may be editing something that is done when it
                            // loses the focus (e.g. a file's new name in the file browser)
                            if (panel.contains(document.activeElement)) {
                                document.activeElement.blur();
                            }
                            // (the first does nothing on the notebook's first cell.) Both are queued at once, as
                            // "Run All" does: if a cell above fails, the kernel skips the cells queued after it
                            runs = [run('notebook:run-all-above'), run('notebook:run-cell')];
                            if (active) {  // (JupyterLab 4.0 can take it out of the page)
                                select(run, selected.length ? selected : [active], active);
                            }
                        } finally {
                            giveFocusBackAgain();
                        }
                        await Promise.all(runs);
                    } catch (e) {
                        // the kernel was restarted: never restart it again from here
                        console.warn('davos: the kernel was restarted, but running the cells failed (' + e +
                            '); run them yourself');
                    }
                    return true;
                };

                // the kernel processes this page has asked to restart (kept in the page): requests that a
                // process made before this time (by the kernel's clock, epoch s) are ignored
                const restarted = window.__davos_restarted__ = window.__davos_restarted__ || {};
                const receivedAt = Date.now();
                // The restart has ended, or its answer was lost. The page can't always tell whether the
                // kernel was restarted (JupyterLab's command hides errors), but a server that got the
                // request has ended the process within about 5 s: one that makes a request after 10 s
                // was not restarted.
                const restartEnded = function() {
                    restarted[processId] = createdAt + (Date.now() - receivedAt) / 1000 + 10;
                };

                const isLive = async function() {
                    let reason = await notLiveReason();
                    if (createdAt < (restarted[processId] || 0)) {
                        reason = 'its restart was already asked for by an earlier request';
                    }
                    if (reason !== null) {
                        console.log('davos: not restarting the kernel (' + reason + ')');
                    }
                    return reason === null;
                };

                await sleep(200);
                lookUpCell();
                if (!(await isLive())) {
                    return;
                }
                if (!classic && !cell) {
                    // a view of only the output (JupyterLab's "Create New View for Cell Output", or a
                    // code console that shows all of the kernel's activity): the cell's own output goes first
                    await sleep(500);
                }
                if (!(await claim())) {
                    console.log('davos: not restarting the kernel (this request was already handled in this browser)');
                    return;
                }
                if (classic) {
                    if (await isLive()) {
                        restarted[processId] = Infinity;
                        restartRunCellsAbove(restartEnded);
                    }
                    return;
                }
                lookUpCell();
                if (!panel) {
                    // `element` was never seen in a notebook (its cell is out of view, the page was too
                    // slow, or it is in a code console): the notebook that uses this kernel
                    panel = Array.from(document.querySelectorAll('.jp-NotebookPanel')).find(findKernel) || null;
                }
                if (panel && !testOptions.skipRegistry) {
                    let commandRun = false;
                    try {
                        const commands = findCommands(panel) || findCommands(document);
                        if (!commands) {
                            throw new Error('JupyterLab\\'s command registry was not found');
                        }
                        if (!['restart-kernel', 'run-all-above', 'run-cell', 'deselect-all', 'extend-marked-cells-below']
                            .every((command) => commands.hasCommand('notebook:' + command))) {
                            throw new Error('JupyterLab has no such command');
                        }
                        let kernel = null;
                        let giveFocusBack = null;
                        for (;;) {
                            // the kernel may have stopped waiting since the last check
                            if (!(await isLive())) {
                                return;
                            }
                            if (!panel.isConnected) {
                                // the commands could act on another notebook
                                console.log('davos: not restarting the kernel (its notebook was closed)');
                                return;
                            }
                            if (!commands.hasCommand(ACTIVATE) &&
                                document.querySelectorAll('.jp-NotebookPanel').length !== 1) {
                                // (also from JupyterLab 4.4 on, where the commands would not need that)
                                throw new Error('this notebook can\\'t be made the current one');
                            }
                            kernel = findKernel(panel) || findKernel(document);
                            giveFocusBack = keepFocus(commands);
                            if (actsOnPanel(commands)) {
                                break;
                            }
                            giveFocusBack();
                            if (!dialogIsOpen()) {
                                // the command would restart another notebook's kernel
                                throw new Error('this notebook can\\'t be made the current one');
                            }
                            // ask the server again every second: the kernel may stop waiting
                            await dialogClosed(1000);
                        }
                        commandRun = true;
                        restarted[processId] = Infinity;
                        const wasRestarted = await restartWaitAndRun(commands, kernel, giveFocusBack);
                        restartEnded();
                        if (!wasRestarted) {
                            delete restarted[processId];  // cancelled: a later request may ask again
                        }
                        return;
                    } catch (e) {
                        if (commandRun) {
                            restartEnded();
                            console.warn('davos: the restart command failed (' + e +
                                '); if the kernel was not restarted, restart it yourself');
                            return;
                        }
                        console.warn('davos: the restart command could not be used (' + e +
                            '); restarting the kernel through the server');
                    }
                }
                if (!(await isLive())) {
                    return;
                }
                restarted[processId] = Infinity;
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
                restartEnded();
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
