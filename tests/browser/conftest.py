"""Real Jupyter front-ends in a real browser: fixtures and helpers for tests/browser.

Each test gets its own Jupyter server (`start_jupyter_server`: isolated
Jupyter dirs, `sys.executable -m <app>`) with `DAVOS_HOME` in the test's
tmp dir, and its own Playwright Chromium page. `notebook_page(app, cells)`
writes `nb.ipynb` (with a python3 `kernelspec`: without one JupyterLab
opens a blocking "Select Kernel" dialog), signs it with `jupyter trust`
using the server's isolated dirs (`trusted=True`), opens it in JupyterLab
("lab"), Notebook 7 ("notebook") or the classic Notebook ("nbclassic"),
and waits until its kernel is idle; with `name=None`, JupyterLab opens on
its Launcher instead (a test then makes its notebook as a user does).

Helpers take the page (and, in JupyterLab, `notebook=<file name>` to pick
one of several open notebooks); cell texts are read with `textContent`, so
a notebook in a hidden tab can be read too.

Chromium comes from `python -m playwright install chromium` (set
`PLAYWRIGHT_BROWSERS_PATH` to where it was installed); without it the
tests skip, or fail when `DAVOS_REQUIRE_TOOLS` names `chromium`.
"""
from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
import uuid
import weakref
from urllib.parse import urlsplit
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from jupyter_client import BlockingKernelClient

from engine.helpers import ServerHandle, _api, make_notebook, require_or_skip, start_jupyter_server

APPS = ("lab", "notebook", "nbclassic")
# the dialog JupyterLab / Notebook 7 show (Restart Kernel?), and a classic Notebook modal
DIALOG = ".jp-Dialog, .modal.in"


@dataclass
class PageInfo:
    app: str
    server: ServerHandle
    root: Path
    console: list[str] = field(default_factory=list)
    # "<METHOD> <path> <status>" of every request to a kernel's restart endpoint
    restarts: list[str] = field(default_factory=list)
    # the parent msg_id of every IOPub status message the page's kernel websockets received
    iopub_status_parents: set[str] = field(default_factory=set)
    # every message frame the page's kernel websockets sent or received, in order, as
    # ("sent" or "received", channel, msg_type, header session, time.monotonic() when recorded)
    frames: list[tuple[str, str, str, str, float]] = field(default_factory=list)
    # (method, body) of every request the page makes to create or change a session (`POST /api/sessions`,
    # `PATCH /api/sessions/<id>`), the body as JSON
    session_requests: list[tuple[str, Any]] = field(default_factory=list)


_PAGES: weakref.WeakKeyDictionary[Any, PageInfo] = weakref.WeakKeyDictionary()


def info(page: Any) -> PageInfo:
    return _PAGES[page]


def restart_requests(page: Any) -> list[str]:
    """The page's requests to a kernel's restart endpoint so far, as "<METHOD> <path> <status>".

    Playwright delivers page events only during a Playwright call, so this makes one first.
    """
    page.wait_for_timeout(1)
    return list(info(page).restarts)


def session_requests(page: Any) -> list[tuple[str, Any]]:
    """The page's requests that create or change a session so far, as (method, JSON body).

    Playwright delivers page events only during a Playwright call, so this makes one first.
    """
    page.wait_for_timeout(1)
    return list(info(page).session_requests)


def _record_session_request(page_info: PageInfo, request: Any) -> None:
    if request.method in ("POST", "PATCH") and re.search(r"/api/sessions(/[^/?]+)?(\?|$)", request.url):
        try:
            body = json.loads(request.post_data or "null")
        except ValueError:
            body = request.post_data
        page_info.session_requests.append((request.method, body))


def console_lines(page: Any) -> list[str]:
    """The page's console messages so far, as "<type>: <text>" (kept across reloads)."""
    page.wait_for_timeout(1)
    return list(info(page).console)


def _parse_frame(payload: str | bytes) -> tuple[str, dict[str, Any], Any] | None:
    """(channel, header, parent header) of a kernel websocket frame, or `None` if it is no message.

    A frame is JSON text (the default protocol) or, with the `v1.kernel.websocket.jupyter.org`
    protocol (JupyterLab 4 / Notebook 7 with jupyter_server 2), binary: an 8-byte little-endian
    count n, n 8-byte offsets, then the channel, header, parent header, metadata, content and
    buffers (jupyter_server's `serialize_msg_to_ws_v1`).
    """
    try:
        if isinstance(payload, bytes):
            n = int.from_bytes(payload[:8], "little")
            if not 4 <= n <= 64:
                return None
            offsets = [int.from_bytes(payload[8 * (k + 1):8 * (k + 2)], "little") for k in range(n)]
            channel = payload[offsets[0]:offsets[1]].decode()
            header = json.loads(payload[offsets[1]:offsets[2]])
            parent = json.loads(payload[offsets[2]:offsets[3]])
        else:
            msg = json.loads(payload)
            channel, header, parent = msg.get("channel"), msg.get("header"), msg.get("parent_header")
    except (ValueError, AttributeError, UnicodeDecodeError):
        return None
    if not isinstance(channel, str) or not isinstance(header, dict):
        return None
    return channel, header, parent


def _iopub_status_parent(payload: str | bytes) -> str | None:
    """The parent msg_id of a kernel websocket frame that is an IOPub status message, else `None`."""
    frame = _parse_frame(payload)
    if frame is None:
        return None
    channel, header, parent = frame
    if channel != "iopub" or header.get("msg_type") != "status":
        return None
    return str(parent["msg_id"]) if isinstance(parent, dict) and parent.get("msg_id") else None


def _watch_kernel_websocket(page_info: PageInfo, ws: Any) -> None:
    """Record the messages a kernel websocket (`.../api/kernels/<id>/channels`) carries: the IOPub status
    messages it delivers to the page (`iopub_status_parents`), and every message frame in order (`frames`)."""
    if not re.search(r"/api/kernels/[^/?]+/channels", ws.url):
        return

    def record(direction: str, payload: str | bytes) -> None:
        frame = _parse_frame(payload)
        if frame is not None:
            channel, header, _ = frame
            page_info.frames.append(
                (direction, channel, str(header.get("msg_type")), str(header.get("session")), time.monotonic())
            )

    def received(payload: str | bytes) -> None:
        parent = _iopub_status_parent(payload)
        if parent is not None:
            page_info.iopub_status_parents.add(parent)
        record("received", payload)

    ws.on("framereceived", received)
    ws.on("framesent", lambda payload: record("sent", payload))


def ws_frames(page: Any) -> list[tuple[str, str, str, str, float]]:
    """The page's kernel websocket message frames so far (`PageInfo.frames`).

    Playwright delivers page events only during a Playwright call, so this makes one first.
    """
    page.wait_for_timeout(1)
    return list(info(page).frames)


def page_log(page: Any) -> str:
    """The page's console messages and restart requests (for assertion messages)."""
    i = info(page)
    return "restart requests: {}\nconsole:\n{}".format(i.restarts, "\n".join(i.console[-60:]))


@pytest.fixture(scope="session")
def browser() -> Iterator[Any]:
    """A Playwright Chromium browser for the whole session."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        require_or_skip("chromium", "Playwright is not installed (pip install '.[notebook-tests]')")
    manager = sync_playwright().start()
    try:
        try:
            chromium = manager.chromium.launch()
        except Exception as e:  # pylint: disable=broad-exception-caught
            require_or_skip("chromium", f"Playwright's Chromium could not be launched ({str(e).splitlines()[0]})")
        try:
            yield chromium
        finally:
            chromium.close()
    finally:
        manager.stop()


def _write_notebook(path: Path, cells: Sequence[str]) -> None:
    make_notebook(path, cells)
    nb = json.loads(path.read_text())
    nb["metadata"]["kernelspec"] = {"name": "python3", "display_name": "Python 3 (ipykernel)", "language": "python"}
    path.write_text(json.dumps(nb, indent=1))


def _jupyter_dirs_env(root: Path) -> dict[str, str]:
    """The isolated Jupyter dirs `start_jupyter_server` gives the server serving `root`."""
    base = root.parent
    return {
        "JUPYTER_CONFIG_DIR": str(base / "jupyter-config"),
        "JUPYTER_DATA_DIR": str(base / "jupyter-data"),
        "JUPYTER_RUNTIME_DIR": str(base / "runtime"),
    }


def _sign(path: Path, root: Path) -> None:
    env = {k: v for k, v in os.environ.items() if k not in ("JUPYTER_PATH", "JUPYTER_CONFIG_PATH")}
    env |= _jupyter_dirs_env(root)
    proc = subprocess.run(
        [sys.executable, "-m", "jupyter", "trust", str(path)], env=env, capture_output=True, text=True, timeout=120
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def _quiet_lab_settings(root: Path) -> None:
    """Turn off JupyterLab's news notification (a toast that can cover cells) in the server's isolated settings."""
    path = root.parent / "lab-settings" / "@jupyterlab" / "apputils-extension" / "notification.jupyterlab-settings"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"fetchNews": "false", "checkForUpdates": False}))


def _windowing_mode(root: Path, mode: str) -> None:
    """Set JupyterLab's / Notebook 7's `windowingMode` (Settings > Notebook > Windowing mode) in the server's isolated
    settings. "full" takes the cells that are scrolled out of view out of the page."""
    path = root.parent / "lab-settings" / "@jupyterlab" / "notebook-extension" / "tracker.jupyterlab-settings"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"windowingMode": mode}))


def _disable_lab_plugins(root: Path, plugins: Sequence[str]) -> None:
    """Disable JupyterLab plugins in the server's isolated config dir (`labconfig/page_config.json`).

    The same setting `jupyter labextension disable --level=user <plugin>` writes,
    but in the test server's own JUPYTER_CONFIG_DIR (never the user's).
    """
    path = root.parent / "jupyter-config" / "labconfig" / "page_config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"disabledExtensions": {plugin: True for plugin in plugins}}))


def wait_for(predicate: Callable[[], object], timeout: float, interval: float = 0.25, message: Callable[[], str] | str = "") -> Any:
    """Poll `predicate` until it returns something truthy (returned); fail after `timeout` seconds."""
    deadline = time.monotonic() + timeout
    while True:
        value = predicate()
        if value:
            return value
        if time.monotonic() > deadline:
            pytest.fail(f"timed out after {timeout} s waiting for {getattr(predicate, '__name__', predicate)}: "
                        f"{message() if callable(message) else message}")
        time.sleep(interval)


def kernel_state(server: ServerHandle, name: str) -> str | None:
    """The server's `execution_state` of `name`'s kernel, or `None` without a session."""
    for session in _api(server, "GET", "api/sessions"):
        if session.get("path") == name or session.get("notebook", {}).get("path") == name:
            return str(session["kernel"]["execution_state"])
    return None


def kernel_id(page: Any, notebook: str = "nb.ipynb") -> str:
    for session in _api(info(page).server, "GET", "api/sessions"):
        if session.get("path") == notebook:
            return str(session["kernel"]["id"])
    raise AssertionError(f"no session for {notebook}")


def _wait_ready(page: Any, name: str) -> None:
    i = info(page)
    cells = ".jp-Notebook .jp-Cell" if i.app != "nbclassic" else "#notebook .cell"
    page.wait_for_selector(cells, state="attached", timeout=120_000)
    wait_for(lambda: kernel_state(i.server, name) == "idle", 120, message=lambda: page_log(page))
    # the page connects to the kernel after the server reports it idle: wait for the page's own
    # kernel status (JupyterLab / Notebook 7: the notebook's toolbar indicator; classic: the kernel
    # connection and its indicator)
    wait_for(lambda: _page_kernel_idle(page, name), 120, message=lambda: page_log(page))


def _page_kernel_idle(page: Any, name: str) -> bool:
    """Whether the page shows `name`'s kernel as connected and idle."""
    if info(page).app == "nbclassic":
        return bool(page.evaluate(
            """() => typeof Jupyter !== 'undefined' && !!Jupyter.notebook && !!Jupyter.notebook.kernel
                && Jupyter.notebook.kernel.is_connected()
                && !!document.querySelector('#kernel_indicator_icon.kernel_idle_icon')"""
        ))
    return bool(page.evaluate(
        """(id) => {
            const panel = id ? document.getElementById(id) : document.querySelector('.jp-NotebookPanel');
            return !!panel && !!panel.querySelector('.jp-Notebook-ExecutionIndicator[data-status="idle"]');
        }""",
        _panel_id(page, name),
    ))


def open_notebook(page: Any, name: str, cells: Sequence[str]) -> None:
    """Write `name` next to the page's notebook and open it too (JupyterLab: from the file browser)."""
    i = info(page)
    assert i.app == "lab", "only JupyterLab shows several notebooks in one page"
    _write_notebook(i.root / name, cells)
    _sign(i.root / name, i.root)
    page.locator("[title='Refresh the file browser'], [data-command='filebrowser:refresh']").first.click()
    page.locator(".jp-DirListing-itemText", has_text=name).first.dblclick()
    wait_for(lambda: _panel_id(page, name), 60)
    _wait_ready(page, name)


@pytest.fixture
def notebook_page(browser: Any, tmp_path: Path) -> Iterator[Callable[..., Any]]:
    """`notebook_page(app, cells, *, name="nb.ipynb", trusted=True, base_url="/", env=None, test_options=None,
    disabled_plugins=(), windowing_mode=None) -> Page`.

    `name=None` (JupyterLab only): no notebook is written or opened; the page shows JupyterLab's Launcher.

    `test_options` (a dict) is set as `window.__davos_test_options__` before
    the page's scripts run: davos's test-only switches (`{"skipRegistry":
    True}`: the restart JS skips JupyterLab's command registry and uses its
    REST fallback). davos never sets it. `disabled_plugins`: JupyterLab
    plugin ids disabled in the server's isolated config (a real user setting).
    `windowing_mode`: JupyterLab's setting of that name (its default if `None`).
    """
    assert importlib.util.find_spec("termcolor") is None, (
        "termcolor must not be installed in the test environment: the tests smuggle it into Projects"
    )
    stack = contextlib.ExitStack()

    def _open(
        app: str,
        cells: Sequence[str],
        *,
        name: str | None = "nb.ipynb",
        trusted: bool = True,
        base_url: str = "/",
        env: Mapping[str, str] | None = None,
        test_options: Mapping[str, object] | None = None,
        disabled_plugins: Sequence[str] = (),
        windowing_mode: str | None = None,
    ) -> Any:
        assert app in APPS, app
        root = tmp_path / "root"
        root.mkdir(parents=True, exist_ok=True)
        assert name is not None or app == "lab", "only JupyterLab opens on its Launcher"
        if name is not None:
            _write_notebook(root / name, cells)
            if trusted:
                _sign(root / name, root)
        _quiet_lab_settings(root)
        if windowing_mode is not None:
            _windowing_mode(root, windowing_mode)
        if disabled_plugins:
            _disable_lab_plugins(root, disabled_plugins)
        server_env = {"DAVOS_HOME": str(tmp_path / "davos-home"), **(env or {})}
        server = stack.enter_context(start_jupyter_server(app, root, server_env, base_url=base_url))
        context = browser.new_context(viewport={"width": 1400, "height": 1000})
        stack.callback(context.close)
        if test_options is not None:
            context.add_init_script(f"window.__davos_test_options__ = {json.dumps(dict(test_options))};")
        page = context.new_page()
        page_info = PageInfo(app=app, server=server, root=root)
        _PAGES[page] = page_info
        page.on("console", lambda m: page_info.console.append(f"{m.type}: {m.text}"[:500]))
        page.on("websocket", lambda ws: _watch_kernel_websocket(page_info, ws))
        page.on("dialog", lambda d: d.accept())  # e.g. "leave page?" on reload
        page.on("request", lambda r: _record_session_request(page_info, r))
        page.on(
            "response",
            lambda r: page_info.restarts.append(f"{r.request.method} {urlsplit(r.url).path} {r.status}")
            if re.search(r"/api/kernels/[^/]+/restart", r.url) else None,
        )
        if name is None:
            page.goto(f"{server.url}lab/workspaces/{uuid.uuid4().hex[:12]}?reset&token={server.token}")
            page.wait_for_selector(".jp-Launcher", timeout=120_000)
            return page
        path = {
            "lab": f"lab/workspaces/{uuid.uuid4().hex[:12]}/tree/{name}?reset&",
            "notebook": f"notebooks/{name}?",
            "nbclassic": f"nbclassic/notebooks/{name}?",
        }[app]
        page.goto(f"{server.url}{path}token={server.token}")
        _wait_ready(page, name)
        return page

    try:
        yield _open
    finally:
        stack.close()


# --- reading and driving a notebook ------------------------------------------------------------


def _panel_id(page: Any, notebook: str) -> str | None:
    """The DOM id of the JupyterLab notebook panel showing `notebook` (from its tab)."""
    return page.evaluate(
        """(name) => {
            for (const tab of document.querySelectorAll('.lm-TabBar-tab')) {
                const label = tab.querySelector('.lm-TabBar-tabLabel');
                const id = tab.getAttribute('data-id');
                if (label && label.textContent.trim() === name && id && document.getElementById(id)
                    && document.getElementById(id).classList.contains('jp-NotebookPanel')) return id;
            }
            return null;
        }""",
        notebook,
    )


def _scope(page: Any, notebook: str | None) -> str:
    """CSS selector of the notebook's cell container."""
    i = info(page)
    if i.app == "nbclassic":
        return "#notebook"
    if notebook is None:
        return ".jp-NotebookPanel"
    panel = _panel_id(page, notebook)
    assert panel, f"{notebook} is not open"
    return f"#{panel}"


def _cells(page: Any, notebook: str | None) -> str:
    return f"{_scope(page, notebook)} " + ("#notebook-container > .cell" if info(page).app == "nbclassic" else ".jp-Notebook .jp-Cell")


def _cell(page: Any, i: int, notebook: str | None) -> Any:
    return page.locator(_cells(page, notebook)).nth(i)


def _prompt_selector(page: Any) -> str:
    return ".input_prompt" if info(page).app == "nbclassic" else ".jp-InputArea-prompt"


def prompts(page: Any, notebook: str | None = None) -> list[str]:
    """Each cell's input prompt, e.g. "[3]:" ("In [3]:" in classic)."""
    return page.evaluate(
        "([cells, sel]) => Array.from(document.querySelectorAll(cells)).map(c => (c.querySelector(sel) || {textContent: ''}).textContent.trim())",
        [_cells(page, notebook), _prompt_selector(page)],
    )


def cell_outputs(page: Any, notebook: str | None = None) -> list[str]:
    """Each cell's output text."""
    out = ".output_wrapper" if info(page).app == "nbclassic" else ".jp-Cell-outputWrapper"
    return page.evaluate(
        "([cells, sel]) => Array.from(document.querySelectorAll(cells)).map(c => (c.querySelector(sel) || {textContent: ''}).textContent.trim())",
        [_cells(page, notebook), out],
    )


def wait_output(page: Any, i: int, contains: str = "", notebook: str | None = None, timeout: float = 30) -> str:
    """Cell `i`'s output once it is rendered (non-empty, containing `contains`); fail after `timeout` s.

    A cell's prompt can show its number before its output is rendered.
    """
    def rendered() -> str:
        text = cell_outputs(page, notebook)[i]
        return text if text and contains in text else ""

    return str(wait_for(rendered, timeout, message=lambda: f"cell {i} output {cell_outputs(page, notebook)[i]!r}\n{page_log(page)}"))


def run_cell(page: Any, i: int, key: str = "Shift+Enter", wait: bool = True, notebook: str | None = None, timeout: float = 180) -> None:
    """Select cell `i` (click its prompt) and press `key`; with `wait`, until it has run."""
    cell = _cell(page, i, notebook)
    prompt = cell.locator(_prompt_selector(page)).first
    # the prompt shows "[*]" while the cell runs: record that it did, even if briefly
    prompt.evaluate(
        """(el) => {
            el.__davosSawBusy = false;
            if (el.__davosObserver) el.__davosObserver.disconnect();
            el.__davosObserver = new MutationObserver(() => { if (el.textContent.includes('*')) el.__davosSawBusy = true; });
            el.__davosObserver.observe(el, {childList: true, characterData: true, subtree: true});
        }"""
    )
    prompt.click()
    page.keyboard.press(key)
    if not wait:
        return

    def ran() -> bool:
        text = prompt.text_content() or ""
        return bool(prompt.evaluate("(el) => el.__davosSawBusy")) and "*" not in text and re.search(r"\[\d+\]", text) is not None

    wait_for(ran, timeout, message=lambda: f"cell {i}: prompts {prompts(page, notebook)}, outputs {cell_outputs(page, notebook)}\n{page_log(page)}")


def select_cell(page: Any, i: int, notebook: str | None = None) -> None:
    """Click cell `i`'s prompt (selects it)."""
    _cell(page, i, notebook).locator(_prompt_selector(page)).first.click()


def edit_cell(page: Any, i: int, source: str, notebook: str | None = None) -> None:
    """Replace cell `i`'s source with `source` (select all in its editor, then insert the text)."""
    cell = _cell(page, i, notebook)
    editor = cell.locator(".CodeMirror" if info(page).app == "nbclassic" else ".cm-content").first
    editor.click()
    page.keyboard.press("ControlOrMeta+a")
    page.keyboard.insert_text(source)
    page.keyboard.press("Escape")


def save(page: Any, name: str = "nb.ipynb", contains: str | None = None) -> dict[str, Any]:
    """Save the notebook with the keyboard shortcut; return the saved file's JSON (once it contains `contains`)."""
    path = info(page).root / name
    before = path.stat().st_mtime_ns
    page.keyboard.press("ControlOrMeta+s")

    def saved() -> dict[str, Any] | None:
        if path.stat().st_mtime_ns == before:
            return None
        text = path.read_text()
        return json.loads(text) if contains is None or contains in text else None

    return wait_for(saved, 30)


def accept_restart_dialog(page: Any, timeout: float) -> str:
    """Wait for JupyterLab's restart dialog, click its accept button; return the dialog's text."""
    dialog = page.locator(".jp-Dialog")
    try:
        dialog.first.wait_for(state="visible", timeout=timeout * 1000)
    except Exception:  # pylint: disable=broad-exception-caught
        pytest.fail(f"no dialog within {timeout} s; outputs {cell_outputs(page)}\n{page_log(page)}")
    text = dialog.first.inner_text()
    dialog.first.locator(".jp-mod-accept").first.click()
    dialog.first.wait_for(state="detached", timeout=10_000)
    return text


def reject_restart_dialog(page: Any, timeout: float) -> str:
    """Wait for JupyterLab's restart dialog, click Cancel; return the dialog's text."""
    dialog = page.locator(".jp-Dialog")
    dialog.first.wait_for(state="visible", timeout=timeout * 1000)
    text = dialog.first.inner_text()
    dialog.first.locator(".jp-mod-reject").first.click()
    dialog.first.wait_for(state="detached", timeout=10_000)
    return text


def assert_no_dialog(page: Any, seconds: float) -> None:
    """Fail if a dialog appears within `seconds`."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        dialogs = page.locator(DIALOG)
        if dialogs.count() and dialogs.first.is_visible():
            pytest.fail(f"unexpected dialog: {dialogs.first.inner_text()!r}\n{page_log(page)}")
        time.sleep(0.25)


def wait_idle(page: Any, notebook: str = "nb.ipynb", timeout: float = 120) -> None:
    """Wait until the notebook's kernel is idle (server's view).

    Not a sign that a restart the page didn't make has finished: through such a restart the server
    reports the old kernel's last status (see `wait_kernel_reaches_page`).
    """
    wait_for(lambda: kernel_state(info(page).server, notebook) == "idle", timeout, message=lambda: page_log(page))


def wait_kernel_reaches_page(page: Any, notebook: str = "nb.ipynb", timeout: float = 120) -> None:
    """After a kernel restart the page didn't make (davos's REST restart), wait until the kernel's IOPub reaches the page.

    Call it once the restart request has its response (the old kernel has stopped by then). The page
    keeps its kernel websocket, and the server reconnects that websocket's ZMQ sockets to the new
    kernel. The new kernel runs a request queued for it as soon as it starts; if that is before the
    server's IOPub subscription to it is made, its IOPub messages are dropped (ZMQ PUB/SUB): the cell
    gets its execute_reply but neither its output nor its idle status, and JupyterLab shows it
    running ("[*]") for good (its future is done only with both). `wait_idle` doesn't wait for this:
    all through the restart the server reports the old kernel's last status, "idle".

    The condition jupyter_server's own `nudge` waits for on a new websocket: send kernel_info_requests
    to the kernel (a `BlockingKernelClient` on its connection file, so the replies don't go to the
    page) until the page receives the IOPub status the kernel publishes for one of them.
    """
    page_info = info(page)
    connection_file = page_info.server.runtime_dir / f"kernel-{kernel_id(page, notebook)}.json"
    client = BlockingKernelClient()
    client.load_connection_file(str(connection_file))
    client.start_channels(shell=True, iopub=False, stdin=False, hb=False, control=False)
    sent: set[str] = set()

    def reached() -> bool:
        page.wait_for_timeout(1)  # Playwright delivers the page's websocket events during a Playwright call
        if sent & page_info.iopub_status_parents:
            return True
        sent.add(client.kernel_info())
        return False

    try:
        wait_for(reached, timeout, message=lambda: f"{len(sent)} kernel_info_requests sent\n{page_log(page)}")
    finally:
        client.stop_channels()
