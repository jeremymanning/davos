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
    and Notebook 7, runs JupyterLab's "restart kernel and run up to
    selected cell" command on the running cell's notebook (found through
    the React props of toolbar buttons; before JupyterLab 4.6.6 /
    Notebook 7.6.5, the commands it consists of, with a wait for the
    page's IOPub connection to the restarted kernel before the cells are
    run), or restarts the kernel through the Jupyter server's REST API
    where that command can't be found or this notebook can't be made the
    current one; in the classic Notebook, calls `restartRunCellsAbove`.
    It acts only on a live request (checked first, and again just before
    the restart), never when a saved notebook replays the output or the
    kernel has stopped waiting, and at most once per request in a
    browser (however many views of the notebook run the output). If the
    running cell can't be selected in the notebook (e.g. it is out of
    the page), the kernel is restarted and the cells are not rerun. It
    reads one test-only switch, `window.__davos_test_options__ =
    {skipRegistry: true}`, which only davos's browser tests set (to run
    the REST fallback); davos never sets it.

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
             *   the React props of toolbar buttons, select the running cell, and run
             *   `notebook:restart-and-run-to-selected` on its notebook (JupyterLab
             *   asks "Restart Kernel?"). Cancel restarts nothing.
             *   Before JupyterLab 4.6.6 / Notebook 7.6.5 that command can send the
             *   cells before the page's IOPub connection to the new kernel is up (see
             *   `restartWaitAndRun`), which can lose the first output of the first
             *   cell; there, make this cell's notebook the current one
             *   (`tabsmenu:activate-by-id`: JupyterLab < 4.1 runs the commands on the
             *   current notebook, whatever their `widgetId`), run the three commands it
             *   consists of, and wait for that connection after the first one (the
             *   restart). The cell is selected just before the last two.
             *   The focus is given back at once (see `keepFocus`), so that the keys the
             *   user is typing elsewhere still go there.
             *   If the running cell can't be selected, run `notebook:restart-kernel`
             *   instead: JupyterLab asks too, and the cells are not rerun (the note the
             *   kernel wrote before this output says to run them). That is so if the cell
             *   is scrolled out of view (JupyterLab takes it out of the page if its
             *   `windowingMode` setting is "full"), was deleted or moved, or had its
             *   output collapsed before this ran, and for a conflict in a code console
             *   attached to a notebook's kernel.
             * - No registry found, no way to make this notebook the current one
             *   (no `tabsmenu:activate-by-id` and more than one notebook in the
             *   page), no such command, or no notebook in the page that uses this
             *   kernel (e.g. a code console with its own kernel): restart the kernel `kernelId` through the
             *   server's REST API. Only then is it restarted without a dialog (on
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
             * Test-only: `window.__davos_test_options__ = {skipRegistry: true}`, set
             * by davos's browser tests before the page loads, skips the registry
             * lookup so the REST fallback runs. davos never sets it.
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
                // the page's connection to the kernel `kernelId` (the kernel name button has it)
                const findKernel = (root) => findInProps(root, (props) => {
                    const session = props.sessionContext && props.sessionContext.session;
                    const kernel = session && session.kernel;
                    return kernel && kernel.id === kernelId && typeof kernel.requestKernelInfo === 'function'
                        ? kernel : null;
                });

                // the running cell's prompt; null if the cell can't be selected (not known, or not in the page)
                // (collapsed code has a placeholder with its own prompt)
                const findPrompt = () => cell && cell.isConnected ?
                    cell.querySelector('.jp-InputArea-prompt, .jp-InputPlaceholder .jp-InputPrompt') : null;

                // select the running cell; false if it can't be. This moves the keyboard focus to it (see
                // `keepFocus`)
                const selectCell = function() {
                    const prompt = findPrompt();
                    if (!prompt) {
                        return false;
                    }
                    if (!panel.contains(document.activeElement)) {
                        // a mousedown in a notebook without the focus makes it take the focus again a moment later
                        cell.focus({preventScroll: true});
                    }
                    // (a 'click' would expand collapsed code)
                    const rect = prompt.getBoundingClientRect();
                    const init = {
                        bubbles: true, cancelable: true, view: window, button: 0,
                        clientX: rect.left + rect.width / 2, clientY: rect.top + rect.height / 2,
                    };
                    for (const type of ['mousedown', 'mouseup']) {
                        prompt.dispatchEvent(new MouseEvent(type, init));
                    }
                    return true;
                };

                const ACTIVATE = 'tabsmenu:activate-by-id';
                // is the tab `id` the current one?
                const isCurrent = (commands, id) => commands.hasCommand(ACTIVATE) && commands.isToggled(ACTIVATE, {id: id});

                // make the running cell's notebook the current one, if it isn't
                const makeCurrent = async function(commands) {
                    if (!commands.hasCommand(ACTIVATE) || isCurrent(commands, panel.id)) {
                        return;
                    }
                    await commands.execute(ACTIVATE, {id: panel.id});
                    // JupyterLab makes it current a moment later. The keys typed until then go to it, so look
                    // often (and by the clock: a background tab's timers can take a second or more)
                    const deadline = Date.now() + 1000;
                    while (!isCurrent(commands, panel.id) && Date.now() < deadline) {
                        await sleep(0);
                    }
                };

                /*
                 * The user may be typing in another cell, notebook or tab. Selecting the running
                 * cell moves the focus to it, in command mode, where the keys typed next would be
                 * notebook shortcuts on it (insert, cut or delete a cell). So: call `keepFocus`
                 * first, then select the cell and start the commands (they read the selection as
                 * they start), and call the function `keepFocus` returned before anything is
                 * awaited: no key can come in between, and the user's cell is the active one again.
                 * (Only if `makeCurrent` has to change the tab, before JupyterLab 4.6.6, can a
                 * key come in between, during the few ms that takes.)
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
                            // (nothing in a hidden tab can take the focus)
                            commands.execute(ACTIVATE, {id: tab.id});
                            focus();
                        }
                    };
                };

                /*
                 * What `notebook:restart-and-run-to-selected` does before JupyterLab
                 * 4.6.6 (restart, run the cells above, run the cell), with a wait for
                 * the new kernel's IOPub after the restart. Those releases hold the
                 * cells during a restart only until any message reaches the page, and
                 * the old kernel's last messages do; Jupyter Server doesn't check IOPub
                 * either if it still thinks the kernel is busy (davos always restarts a
                 * busy kernel). `requestKernelInfo()` resolves once the reply and the
                 * IOPub "idle" of its request have reached the page; an "idle" can be
                 * lost, so send one every 500 ms until one resolves (at most 120 s).
                 */
                const restartWaitAndRun = async function(commands, kernel, args, giveFocusBack) {
                    const restarting = commands.execute('notebook:restart-kernel', args);
                    giveFocusBack();
                    if (!(await restarting)) {
                        return false;  // cancelled
                    }
                    try {
                        let ready = false;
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
                        const giveFocusBackAgain = keepFocus(commands);
                        let runs = [];
                        try {
                            await makeCurrent(commands);
                            if (!selectCell()) {
                                throw new Error('the cell can\\'t be selected');
                            }
                            // (a notebook that has the focus when its cells are run takes it again a moment later)
                            document.activeElement.blur();
                            // "run all above" is disabled on the first cell. Both are queued at once, as "Run
                            // All" does: if a cell above fails, the kernel skips the cells queued after it
                            const first = commands.isEnabled('notebook:run-cell', args) &&
                                !commands.isEnabled('notebook:run-all-above', args);
                            runs = (first ? [] : ['notebook:run-all-above']).concat('notebook:run-cell')
                                .map((command) => commands.execute(command, args));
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
                        if (!commands.hasCommand('notebook:restart-and-run-to-selected') ||
                                !commands.hasCommand('notebook:restart-kernel')) {
                            throw new Error('JupyterLab has no such command');
                        }
                        // the kernel may have stopped waiting since the first check
                        if (!(await isLive())) {
                            return;
                        }
                        if (!panel.isConnected) {
                            // the commands could act on another notebook
                            console.log('davos: not restarting the kernel (its notebook was closed)');
                            return;
                        }
                        if (!commands.hasCommand(ACTIVATE) && document.querySelectorAll('.jp-NotebookPanel').length !== 1) {
                            // JupyterLab < 4.1 would restart the current notebook's kernel
                            throw new Error('this notebook can\\'t be made the current one');
                        }
                        const kernel = findKernel(panel) || findKernel(document);
                        const args = {widgetId: panel.id, activate: false};
                        // JupyterLab >= 4.6.6 (`_isRestartRequestPending`) holds the cells itself until its
                        // kernel_info request is done, or for 3 s (4.6.5 has `_isRestarting` too, but can stop
                        // holding them when the page reconnects before the restart is done). It also acts on `widgetId`, whichever notebook is the
                        // current one, and lists the cells to run before it asks
                        const holdsCells = !!kernel && '_isRestartRequestPending' in kernel;
                        const waits = !!kernel && !holdsCells && commands.hasCommand('notebook:run-all-above') &&
                            commands.hasCommand('notebook:run-cell');
                        const giveFocusBack = keepFocus(commands);
                        if (!holdsCells) {
                            await makeCurrent(commands);
                        }
                        const canSelect = !!findPrompt();
                        commandRun = true;
                        restarted[processId] = Infinity;
                        // each command resolves when done, to a boolean if the kernel was restarted; a
                        // cancelled dialog restarts nothing
                        let result = null;
                        if (!canSelect) {
                            console.warn('davos: the running cell can\\'t be selected in the notebook, so the cells ' +
                                'will not be run again after the restart; run them yourself');
                            const restarting = commands.execute('notebook:restart-kernel', args);
                            giveFocusBack();
                            result = await restarting || undefined;
                        } else if (waits) {
                            result = await restartWaitAndRun(commands, kernel, args, giveFocusBack) || undefined;
                        } else {
                            selectCell();
                            const restarting = commands.execute('notebook:restart-and-run-to-selected', {widgetId: panel.id});
                            if (holdsCells) {
                                giveFocusBack();
                            }  // (else it may be a release that reads the selection only after the restart)
                            result = await restarting;
                        }
                        restartEnded();
                        if (result === undefined) {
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
