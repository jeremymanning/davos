"""davos's kernel restart in real front-ends: JupyterLab, Notebook 7, the classic Notebook (D4).

Real Jupyter servers, a real Chromium (Playwright), real kernels, real
installs of termcolor 2.4.0 / 2.3.0 into the notebook's Project. The
conflict: termcolor 2.4.0 is imported, then the cell is edited to smuggle
2.3.0 and run again. With `davos.auto_rerun`, JupyterLab / Notebook 7 show
their "Restart Kernel?" dialog (davos's JavaScript runs JupyterLab's
`notebook:restart-kernel` command); after Restart the cells up to the running
one run again in a new kernel (new PID) and the cell below doesn't.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import time

import pytest

from davos.implementations.jupyter import JS_SETTLE, _REQUEST_MARGIN
from engine.helpers import _api, require_or_skip

from .conftest import (
    _cell,
    _cells,
    _scope,
    accept_restart_dialog,
    assert_no_dialog,
    cell_outputs,
    console_lines,
    edit_cell,
    info,
    kernel_id,
    kernel_state,
    open_notebook,
    page_log,
    prompts,
    reject_restart_dialog,
    restart_requests,
    run_cell,
    wait_output,
    save,
    select_cell,
    wait_for,
    wait_idle,
    wait_kernel_reaches_page,
    ws_frames,
)

c0 = "import os, davos\ndavos.auto_rerun = True\nprint('PID', os.getpid())"
c1 = "smuggle termcolor  # pip: termcolor==2.4.0\nimport importlib.metadata as m\nprint('TC', m.version('termcolor'))"
c2 = "print('C2 RAN')"
c1_new = c1.replace("2.4.0", "2.3.0")
# what auto_restart_rerun writes before its JavaScript (davos/implementations/jupyter.py)
RERUN_YOURSELF = "If the kernel restarts but the cells don't run again, run them yourself."
# what davos's restart JavaScript logs when it does nothing (davos/implementations/js_functions.py)
NOT_LIVE = "log: davos: not restarting the kernel (this request is not live: the kernel is idle"
ALREADY_HANDLED = "log: davos: not restarting the kernel (this request was already handled in this browser)"
# any "not live" reason (idle kernel, or a request older than its maxAge)
NOT_LIVE_ANY = "log: davos: not restarting the kernel (this request is not live"


def logged(page, text: str) -> list[str]:
    return [line for line in console_lines(page) if line.startswith(text)]


def start_conflict(page, key: str = "Shift+Enter", notebook=None) -> str:
    """Run c0 and c1 (termcolor 2.4.0), then edit c1 to 2.3.0 and start it; return c0's output (the PID line)."""
    run_cell(page, 0, key, notebook=notebook)
    run_cell(page, 1, key, notebook=notebook)
    wait_output(page, 1, "TC 2.4.0", notebook=notebook)
    pid = wait_output(page, 0, "PID ", notebook=notebook)
    edit_cell(page, 1, c1_new, notebook=notebook)
    run_cell(page, 1, key, wait=False, notebook=notebook)
    return pid


def assert_restarted_and_reran(page, pid1: str, notebook=None) -> None:
    wait_for(lambda: "TC 2.3.0" in cell_outputs(page, notebook)[1], 180,
             message=lambda: f"{prompts(page, notebook)} {cell_outputs(page, notebook)}\n{page_log(page)}")
    outs = cell_outputs(page, notebook)
    assert outs[0].startswith("PID ") and outs[0] != pid1, (pid1, outs)
    assert "C2 RAN" not in outs[2], outs


def rerun_pid(page, notebook=None, key: str = "Shift+Enter") -> str:
    """Run c0 again; its PID line (the kernel now running)."""
    run_cell(page, 0, key, notebook=notebook)
    return wait_output(page, 0, "PID ", notebook=notebook)


@pytest.mark.parametrize(
    "app,key,base_url",
    [
        ("lab", "Shift+Enter", "/"),
        ("lab", "Control+Enter", "/"),
        ("notebook", "Shift+Enter", "/"),
        ("lab", "Shift+Enter", "/jh/user/"),
        ("notebook", "Shift+Enter", "/jh/user/"),
    ],
)
def test_auto_rerun_restarts_and_reruns_up_to_running_cell(notebook_page, app, key, base_url):
    page = notebook_page(app, [c0, c1, c2], base_url=base_url)
    pid1 = start_conflict(page, key)
    assert "nb.ipynb" in accept_restart_dialog(page, timeout=30)
    assert_restarted_and_reran(page, pid1)
    assert_no_dialog(page, 5)  # the rerun doesn't ask again


@pytest.mark.parametrize("app", ["lab", "notebook"])
def test_auto_rerun_reruns_the_first_cell(notebook_page, app):
    """The conflict is in the notebook's first cell: there are no cells above to run before it.

    The cell imports davos itself, so it calls `davos.smuggle` (davos isn't active yet when IPython reads it)."""
    only = c0 + "\ntermcolor = davos.smuggle('termcolor', 'pip: termcolor==2.4.0')\n" + c1.split("\n", 1)[1]
    page = notebook_page(app, [only, c2])
    run_cell(page, 0)
    pid1 = wait_output(page, 0, "TC 2.4.0").splitlines()[0]
    edit_cell(page, 0, only.replace("2.4.0", "2.3.0"))
    run_cell(page, 0, wait=False)
    assert "nb.ipynb" in accept_restart_dialog(page, timeout=30)
    wait_for(lambda: "TC 2.3.0" in cell_outputs(page)[0], 180,
             message=lambda: f"{prompts(page)} {cell_outputs(page)}\n{page_log(page)}")
    outs = cell_outputs(page)
    assert outs[0].startswith("PID ") and outs[0].splitlines()[0] != pid1, (pid1, outs)
    assert "C2 RAN" not in outs[1], outs
    assert_no_dialog(page, 5)


def test_restart_targets_the_running_notebook_not_the_focused_one(notebook_page):
    page = notebook_page("lab", [c0, c1, c2], name="a.ipynb")
    open_notebook(page, "b.ipynb", ["import os; print('PID', os.getpid())"])
    run_cell(page, 0, notebook="b.ipynb")
    b_pid = wait_output(page, 0, "PID ", notebook="b.ipynb")
    # a.ipynb is in a tab next to b.ipynb: show it again
    page.locator(".lm-TabBar-tab", has_text="a.ipynb").first.click()
    pid1 = start_conflict(page, notebook="a.ipynb")
    # immediately go to b.ipynb and click into its cell
    page.locator(".lm-TabBar-tab", has_text="b.ipynb").first.click()
    select_cell(page, 0, notebook="b.ipynb")
    assert "a.ipynb" in accept_restart_dialog(page, timeout=30)
    assert_restarted_and_reran(page, pid1, notebook="a.ipynb")
    assert cell_outputs(page, "b.ipynb")[0] == b_pid
    page.locator(".lm-TabBar-tab", has_text="b.ipynb").first.click()
    assert rerun_pid(page, "b.ipynb") == b_pid  # b's kernel was not restarted


@pytest.mark.parametrize("app", ["lab", "notebook"])
def test_registry_missing_falls_back_to_rest_restart(notebook_page, app):  # Review Focus 3
    """Without JupyterLab's command registry (test-only switch), davos's JS restarts the kernel through the REST API.

    JupyterHub-style base_url. No dialog, no cell reruns by itself; the
    note to rerun the cells is in the cell and in the saved notebook; after
    a reload the saved output restarts nothing (replay guard).
    """
    page = notebook_page(app, [c0, c1, c2], base_url="/jh/user/", test_options={"skipRegistry": True})
    pid1 = start_conflict(page)
    kid = kernel_id(page)
    wait_for(lambda: restart_requests(page), 30, message=lambda: page_log(page))
    assert restart_requests(page) == [f"POST /jh/user/api/kernels/{kid}/restart 200"], page_log(page)
    assert_no_dialog(page, 5)
    wait_for(lambda: RERUN_YOURSELF in cell_outputs(page)[1], 30, message=lambda: str(cell_outputs(page)))
    wait_kernel_reaches_page(page)
    time.sleep(3)
    # the kernel wrote this note when the restart interrupted it: the kernel has been restarted by now (wave 14)
    text = " ".join(cell_outputs(page)[1].split())
    assert "Unless the kernel has just been restarted, restart it. Then run this smuggle before any code that " \
        "imports termcolor." in text, text
    outs = cell_outputs(page)
    assert outs[0] == pid1 and "C2 RAN" not in outs[2], outs  # nothing reran by itself
    pid2 = rerun_pid(page)
    assert pid2 != pid1  # the kernel was restarted
    saved = save(page, contains=RERUN_YOURSELF)
    assert RERUN_YOURSELF in json.dumps(saved["cells"][1]["outputs"])
    # reload: the saved output must not restart the kernel again
    assert logged(page, NOT_LIVE) == []
    page.reload()
    page.wait_for_selector(".jp-Notebook .jp-Cell", timeout=120_000)
    wait_idle(page)
    # the saved output ran again, and the replay guard stopped it
    wait_for(lambda: logged(page, NOT_LIVE), 30, message=lambda: page_log(page))
    assert_no_dialog(page, 10)
    assert restart_requests(page) == [f"POST /jh/user/api/kernels/{kid}/restart 200"], page_log(page)
    assert rerun_pid(page) == pid2


def test_reload_while_kernel_busy_does_not_restart_again(notebook_page, tmp_path):  # review M1
    """A saved restart request is acted on once: reloaded while the same kernel is busy and the request is
    still young (the replay guard alone would let it through), it does nothing.

    Both conditions are held, not raced: the busy cell runs until the test removes `hold`, and the request's
    maxAge (restart_timeout + `_REQUEST_MARGIN`) is far longer than the test's waits; the age is checked explicitly, so a
    missed precondition fails with its own message."""
    hold = tmp_path / "hold-busy"
    hold.touch()
    busy = f"import os, time\nprint('BUSY')\nwhile os.path.exists({str(hold)!r}):\n    time.sleep(0.2)"
    restart_timeout = 900
    max_age = restart_timeout + _REQUEST_MARGIN  # davos's maxAge for the request
    c0_long = c0.replace("davos.auto_rerun = True",
                         f"davos.auto_rerun = True; davos.restart_timeout = {restart_timeout}")
    page = notebook_page("lab", [c0_long, c1, busy], test_options={"skipRegistry": True})
    try:
        # the request is made after this (its age is at most the time since)
        requested_by = time.time()
        start_conflict(page)
        kid = kernel_id(page)
        wait_for(lambda: restart_requests(page), 30, message=lambda: page_log(page))
        wait_for(lambda: RERUN_YOURSELF in cell_outputs(page)[1], 30, message=lambda: str(cell_outputs(page)))
        wait_kernel_reaches_page(page)
        wait_server_hears_kernel(page, 0)
        pid2 = rerun_pid(page)
        saved = save(page, contains=RERUN_YOURSELF)
        # the kernel was restarted before it could replace the JavaScript: the saved notebook keeps it
        assert "application/javascript" in json.dumps(saved["cells"][1]["outputs"])
        run_cell(page, 2, wait=False)
        wait_for(lambda: _kernel_busy(page), 30, message=lambda: page_log(page))
        page.reload()  # the kernel held busy; the request well within its maxAge
        page.wait_for_selector(".jp-Notebook .jp-Cell", timeout=120_000)
        wait_for(lambda: logged(page, ALREADY_HANDLED) or logged(page, NOT_LIVE_ANY), 60,
                 message=lambda: page_log(page))
        age_bound = time.time() - requested_by
        assert age_bound < max_age, (
            f"precondition missed: the reloaded page checked the request up to {age_bound:.0f} s after it "
            f"was made, past its maxAge of {max_age} s; the test is too slow here, not davos wrong"
        )
        assert _kernel_busy(page), f"precondition missed: the held cell is no longer running\n{page_log(page)}"
        assert logged(page, ALREADY_HANDLED) and not logged(page, NOT_LIVE_ANY), page_log(page)
        assert_no_dialog(page, 5)
    finally:
        hold.unlink(missing_ok=True)  # lets the busy cell finish
    wait_idle(page)
    assert restart_requests(page) == [f"POST /api/kernels/{kid}/restart 200"], page_log(page)
    assert rerun_pid(page) == pid2


def _kernel_busy(page) -> bool:
    return kernel_state(info(page).server, "nb.ipynb") == "busy"


def wait_server_hears_kernel(page, i: int) -> None:
    """After a restart, run cell `i` until the server notices that the new kernel runs cells.

    The server takes a kernel's state (`execution_state`) from a ZMQ subscription of its own, which reconnects to the
    restarted kernel at another moment than the page's (`wait_kernel_reaches_page`). Until then it misses what the
    kernel sends, and a cell started in that time leaves the kernel "idle" for the server for as long as it runs."""
    def last_activity() -> str:
        return _api(info(page).server, "GET", f"api/kernels/{kernel_id(page)}")["last_activity"]

    def heard() -> bool:
        before = last_activity()
        run_cell(page, i)
        return last_activity() != before
    wait_for(heard, 60, message=lambda: page_log(page))


def test_two_views_of_the_notebook_restart_once(notebook_page):  # review M1
    """JupyterLab's "New View for Notebook": both views run the output's JavaScript; one dialog, one restart."""
    page = notebook_page("lab", [c0, c1, c2])
    page.locator(".lm-TabBar-tab", has_text="nb.ipynb").first.click(button="right")
    page.locator(".lm-Menu-itemLabel", has_text="New View for Notebook").first.click()
    wait_for(lambda: page.locator(".jp-NotebookPanel").count() == 2, 30, message=lambda: page_log(page))
    # back to the first view
    page.locator(".lm-TabBar-tab", has_text="nb.ipynb").first.click()
    pid1 = start_conflict(page)
    assert "nb.ipynb" in accept_restart_dialog(page, timeout=30)
    wait_for(lambda: logged(page, ALREADY_HANDLED), 30, message=lambda: page_log(page))
    assert_restarted_and_reran(page, pid1)
    assert_no_dialog(page, 5)
    kid = kernel_id(page)
    assert restart_requests(page) == [f"POST /api/kernels/{kid}/restart 200"], page_log(page)


def test_restart_without_tab_activation_uses_rest_for_this_kernel(notebook_page):  # review M3
    """Without `tabsmenu:activate-by-id` (main menu plugin disabled), with two notebooks open, the running
    notebook can't be made the current one (JupyterLab < 4.4 would restart the current one): the JS restarts
    the running notebook's kernel through the REST API, and the other notebook's kernel is untouched.
    (Shift+Enter is bound through the main menu's Run menu: the cells are run with Ctrl+Enter.)"""
    page = notebook_page("lab", [c0, c1, c2], name="a.ipynb",
                         disabled_plugins=["@jupyterlab/mainmenu-extension:plugin"])
    open_notebook(page, "b.ipynb", ["import os; print('PID', os.getpid())"])
    run_cell(page, 0, "Control+Enter", notebook="b.ipynb")
    b_pid = wait_output(page, 0, "PID ", notebook="b.ipynb")
    page.locator(".lm-TabBar-tab", has_text="a.ipynb").first.click()
    pid1 = start_conflict(page, "Control+Enter", notebook="a.ipynb")
    # immediately go to b.ipynb and click into its cell: b is the current notebook
    page.locator(".lm-TabBar-tab", has_text="b.ipynb").first.click()
    select_cell(page, 0, notebook="b.ipynb")
    kid = kernel_id(page, "a.ipynb")
    wait_for(lambda: restart_requests(page), 30, message=lambda: page_log(page))
    assert restart_requests(page) == [f"POST /api/kernels/{kid}/restart 200"], page_log(page)
    assert_no_dialog(page, 5)
    assert [line for line in console_lines(page) if "this notebook can't be made the current one" in line], \
        page_log(page)
    wait_for(lambda: RERUN_YOURSELF in cell_outputs(page, "a.ipynb")[1], 30,
             message=lambda: str(cell_outputs(page, "a.ipynb")))
    wait_kernel_reaches_page(page, "a.ipynb")
    assert rerun_pid(page, "b.ipynb", "Control+Enter") == b_pid  # b's kernel was not restarted
    page.locator(".lm-TabBar-tab", has_text="a.ipynb").first.click()
    assert rerun_pid(page, "a.ipynb", "Control+Enter") != pid1  # a's kernel was


def test_untrusted_notebook_restart_works(notebook_page):  # E19
    page = notebook_page("lab", [c0, c1, c2], trusted=False)
    pid1 = start_conflict(page)
    assert "nb.ipynb" in accept_restart_dialog(page, timeout=30)
    assert_restarted_and_reran(page, pid1)


@pytest.mark.parametrize("app", ["lab", "notebook"])
def test_saved_notebook_does_not_restart_on_reopen(notebook_page, app):
    page = notebook_page(app, [c0, c1, c2])
    pid1 = start_conflict(page)
    assert "nb.ipynb" in accept_restart_dialog(page, timeout=30)
    assert_restarted_and_reran(page, pid1)
    pid2 = wait_output(page, 0, "PID ")
    saved = save(page, contains="TC 2.3.0")
    assert "application/javascript" not in json.dumps(saved)
    n = len(restart_requests(page))
    page.reload()
    page.wait_for_selector(".jp-Notebook .jp-Cell", timeout=120_000)
    wait_idle(page)
    assert_no_dialog(page, 10)
    assert restart_requests(page)[n:] == [], page_log(page)
    assert rerun_pid(page) == pid2


def test_cancelled_restart_times_out_with_note(notebook_page):
    """Cancel in the dialog: no restart (no REST fallback either); after restart_timeout the error says so.

    Run again at once, the cell asks again. The page ignores what a kernel process asks up to 10 s after its restart
    ended or failed, but a cancelled restart doesn't count: so the second request is made well within 10 s of Cancel
    (review 16, M2: davos's wait is 3 s, and between its note and the second run only the cell's end is waited for)."""
    page = notebook_page("lab", [c0.replace("davos.auto_rerun = True", "davos.auto_rerun = True; davos.restart_timeout = 3"), c1, c2])
    pid1 = start_conflict(page)

    def cancel_and_wait_for_the_note() -> None:
        reject_restart_dialog(page, timeout=30)
        wait_for(lambda: "was not restarted within 3 s" in cell_outputs(page)[1], 60,
                 message=lambda: f"{cell_outputs(page)}\n{page_log(page)}")
        assert "ImportedPackageConflictError" in cell_outputs(page)[1]
        assert restart_requests(page) == [], page_log(page)
        # the error is shown a moment before the cell ends, and ipykernel aborts a cell that reaches it in between
        # (the cells queued after a failed one don't run): that one would never ask (wave 24)
        wait_idle(page)

    cancel_and_wait_for_the_note()
    run_cell(page, 1, wait=False)
    wait_for(lambda: page.locator(".jp-Dialog").count(), 30, message=lambda: page_log(page))
    cancel_and_wait_for_the_note()
    assert_no_dialog(page, 3)
    assert rerun_pid(page) == pid1
    # the same kernel process asks again when the cell is run again (wave 14: a cancelled restart doesn't count)
    run_cell(page, 1, wait=False)
    assert "nb.ipynb" in accept_restart_dialog(page, timeout=30)
    assert_restarted_and_reran(page, pid1)


def test_classic_auto_rerun_restarts_and_reruns(notebook_page):  # E8
    page = notebook_page("nbclassic", [c0, c1, c2])
    pid1 = start_conflict(page)
    assert_no_dialog(page, 3)
    assert_restarted_and_reran(page, pid1)


def test_classic_button_restarts_and_reruns(notebook_page):
    """Without auto_rerun the classic Notebook shows a restart button; the cell doesn't wait for it; a click restarts and reruns."""
    page = notebook_page("nbclassic", [c0.replace("davos.auto_rerun = True", "davos.auto_rerun = False"), c1, c2])
    pid1 = start_conflict(page)
    button = page.locator("#notebook-container > .cell").nth(1).locator("button.davos.prompt-button")
    # shown once the dry run for termcolor 2.3.0 is done (a cold download on CI) and the conflict is found
    button.wait_for(state="visible", timeout=180_000)
    t = time.monotonic()
    wait_for(lambda: re.search(r"\[\d+\]", prompts(page)[1]), 30, message=lambda: str(prompts(page)))
    # the cell ended right after showing the button: nothing waited for a click (a wait would
    # last restart_timeout, 30 s)
    assert time.monotonic() - t < 10
    wait_for(lambda: "Restart the kernel, then run this smuggle before any code that imports termcolor." in cell_outputs(page)[1], 30,
             message=lambda: str(cell_outputs(page)))
    assert button.inner_text() == "Restart Kernel and Rerun Cells"
    button.click()
    assert_no_dialog(page, 3)
    assert_restarted_and_reran(page, pid1)


def test_classic_button_rerun_that_recreates_conflict_does_not_loop(notebook_page, tmp_path):  # 10c
    """Without auto_rerun, a cell above imports the old termcolor: a click on the classic Notebook's button restarts
    the kernel and reruns the cells, which recreates the conflict; davos then gives the loop note and shows no
    second button."""
    uv = shutil.which("uv")
    if uv is None:
        require_or_skip("uv", "the parent copy of termcolor is installed with `uv pip install --target`")
    parent = tmp_path / "parent"
    # F8: the "parent" termcolor is outside the dev environment (pip-freeze gate)
    subprocess.run([uv, "pip", "install", "--quiet", "--target", str(parent), "termcolor==2.4.0"],
                   check=True, capture_output=True, text=True)
    pythonpath = os.pathsep.join(p for p in (str(parent), os.environ.get("PYTHONPATH", "")) if p)
    cells = [c0.replace("davos.auto_rerun = True", "davos.auto_rerun = False"),
             "import termcolor\nprint('IMPORTED', termcolor.__file__)", c1_new, c2]
    page = notebook_page("nbclassic", cells, env={"PYTHONPATH": pythonpath})
    run_cell(page, 0)
    pid1 = wait_output(page, 0, "PID ")
    run_cell(page, 1)
    wait_output(page, 1, str(parent))
    run_cell(page, 2, wait=False)
    button = page.locator("#notebook-container > .cell").nth(2).locator("button.davos.prompt-button")
    button.wait_for(state="visible", timeout=180_000)
    wait_for(lambda: "Restart the kernel, then run this smuggle before any code that imports termcolor."
             in cell_outputs(page)[2], 30, message=lambda: str(cell_outputs(page)))
    button.click()
    assert_no_dialog(page, 3)
    wait_for(lambda: "did not resolve" in cell_outputs(page)[2], 180,
             message=lambda: f"{prompts(page)} {cell_outputs(page)}\n{page_log(page)}")
    assert cell_outputs(page)[0] != pid1
    # review 11, M1: the loop note names code that runs before the smuggle (here, a cell above)
    assert "code that runs before this smuggle (in a cell above, or earlier in this cell)" in cell_outputs(page)[2], \
        cell_outputs(page)
    # the rerun cell's conflict: no second button
    wait_for(lambda: re.search(r"\[\d+\]", prompts(page)[2]), 30, message=lambda: str(prompts(page)))
    assert page.locator("#notebook-container > .cell").nth(2).locator("button.davos.prompt-button").count() == 0
    assert "Restart the kernel, then run this smuggle" not in cell_outputs(page)[2], cell_outputs(page)
    assert "C2 RAN" not in cell_outputs(page)[3]


def test_rerun_that_recreates_conflict_does_not_loop(notebook_page, tmp_path):  # Review Focus 4
    """A cell above imports the old termcolor again: one restart, then the note that it didn't help, and no second dialog."""
    uv = shutil.which("uv")
    if uv is None:
        require_or_skip("uv", "the parent copy of termcolor is installed with `uv pip install --target`")
    parent = tmp_path / "parent"
    # F8: the "parent" termcolor is outside the dev environment (pip-freeze gate)
    subprocess.run([uv, "pip", "install", "--quiet", "--target", str(parent), "termcolor==2.4.0"],
                   check=True, capture_output=True, text=True)
    pythonpath = os.pathsep.join(p for p in (str(parent), os.environ.get("PYTHONPATH", "")) if p)
    cells = [c0, "import termcolor\nprint('IMPORTED', termcolor.__file__)", c1_new, c2]
    page = notebook_page("lab", cells, env={"PYTHONPATH": pythonpath})
    run_cell(page, 0)
    pid1 = wait_output(page, 0, "PID ")
    run_cell(page, 1)
    wait_output(page, 1, str(parent))
    run_cell(page, 2, wait=False)
    assert "nb.ipynb" in accept_restart_dialog(page, timeout=30)
    wait_for(lambda: "did not resolve" in cell_outputs(page)[2], 180,
             message=lambda: f"{prompts(page)} {cell_outputs(page)}\n{page_log(page)}")
    assert cell_outputs(page)[0] != pid1
    assert_no_dialog(page, 15)
    assert "C2 RAN" not in cell_outputs(page)[3]


CATCH_BOTH = (
    "try:\n"
    "    smuggle termcolor  # pip: termcolor==2.3.0\n"
    "except Exception as e:\n"
    "    print('TERMCOLOR:', (getattr(e, '__notes__', None) or [str(e)])[-1])\n"
    "try:\n"
    "    smuggle tabulate  # pip: tabulate==0.8.10\n"
    "except Exception as e:\n"
    "    print('TABULATE:', (getattr(e, '__notes__', None) or [str(e)])[-1])"
)
LOOP_START = "Restarting the kernel did not resolve this conflict"


def asked_restart_for(tmp_path) -> set[str]:
    """The distributions in the kernel's restart marker: the conflicts davos asked for a restart for, in this kernel
    process (it writes them just before each request)."""
    names: set[str] = set()
    for marker in (tmp_path / "davos-home").rglob(".davos-restart*.json"):
        with contextlib.suppress(ValueError, OSError):  # (being written, or just read by a new kernel)
            names.update(dist for dist, _ in json.loads(marker.read_text(encoding="utf-8"))["conflicts"])
    return names


@pytest.mark.parametrize("app", ["nbclassic", "lab", "notebook"])
def test_caught_conflicts_restart_once_and_the_rerun_keeps_its_output(notebook_page, tmp_path, app):
    """Review 12, I1, and flake investigation F2, with `auto_rerun` and a real restart of a busy kernel.

    A cell above imports termcolor and tabulate (both shipped on PYTHONPATH); the next cell catches the error
    around `smuggle termcolor` (2.3.0) and around `smuggle tabulate` (0.8.10). davos asks for a restart at the
    first conflict; the cell is interrupted, catches the error and goes on to the second conflict, which waits too:
    the kernel is shut down while busy, as a real auto_rerun restart always finds it.

    The restart interrupts the cell itself, but then gives it only about 2.5 s before it ends the process (Jupyter's
    `shutdown_wait_time`), and davos looks up what `smuggle tabulate` would install first: whether the cell gets to the
    second conflict in time depends on the machine. So the restart request is held until it has. (If it doesn't:
    `test_conflict_the_restarted_kernel_did_not_reach_asks_once_more`.)

    I1: one restart, then the rerun gives the loop note for both conflicts, and no second restart or dialog
    follows (before the fix the classic Notebook restarted the kernel every few seconds, without end).

    F2: the page queues the rerun cells only once its IOPub connection to the new kernel is up. Jupyter Server
    skips its own IOPub check when it still thinks the kernel is busy, and the classic Notebook's restart
    callback (which davos's restart JavaScript used to run the cells from) is called before the new kernel runs,
    so the first rerun cell's early output could be lost. Checked from the page's websocket frames: after the
    restart, no execute_request is sent before the page has received an IOPub message of the new kernel (a
    session other than the old kernel's). JupyterLab and Notebook 7 hold execute requests during a restart
    themselves, but before JupyterLab 4.6.6 / Notebook 7.6.5 only until any message reaches the page, which the
    old kernel's last messages (here: the second conflict's) do, and later for at most 3 s: davos's JavaScript
    waits for IOPub itself in every release, and the check is the classic Notebook's."""
    uv = shutil.which("uv")
    if uv is None:
        require_or_skip("uv", "the parent copies are installed with `uv pip install --target`")
    parent = tmp_path / "parent"
    subprocess.run([uv, "pip", "install", "--quiet", "--target", str(parent), "termcolor==2.4.0", "tabulate==0.9.0"],
                   check=True, capture_output=True, text=True)
    pythonpath = os.pathsep.join(p for p in (str(parent), os.environ.get("PYTHONPATH", "")) if p)
    cells = [c0, "import termcolor, tabulate\nprint('IMPORTED', termcolor.__file__)", CATCH_BOTH, c2]
    page = notebook_page(app, cells, env={"PYTHONPATH": pythonpath})
    run_cell(page, 0)
    pid1 = wait_output(page, 0, "PID ")
    run_cell(page, 1)
    wait_output(page, 1, str(parent))
    old_sessions = {f[3] for f in ws_frames(page) if f[0] == "received" and f[1] == "iopub"}
    assert old_sessions, ws_frames(page)
    start = len(ws_frames(page))
    held = hold_requests(page, KERNEL_RESTART)
    run_cell(page, 2, wait=False)
    if app != "nbclassic":
        assert "nb.ipynb" in accept_restart_dialog(page, timeout=60)
    wait_held(page, held, 1)
    assert asked_restart_for(tmp_path) == {"termcolor"}, page_log(page)
    _api(info(page).server, "POST", f"api/kernels/{kernel_id(page)}/interrupt")  # (as the restart does first)
    wait_for(lambda: asked_restart_for(tmp_path) == {"termcolor", "tabulate"}, 60, message=lambda: page_log(page))
    held[0].continue_()

    def both_loop_notes() -> bool:
        out = cell_outputs(page)[2]
        return f"TERMCOLOR: {LOOP_START}" in out and f"TABULATE: {LOOP_START}" in out

    wait_for(both_loop_notes, 180, message=lambda: f"{prompts(page)} {cell_outputs(page)}\n{page_log(page)}")
    outs = cell_outputs(page)
    # F2: the first rerun cell's output (printed as soon as the new kernel runs it) reached the page
    assert outs[0].startswith("PID ") and outs[0] != pid1, (pid1, outs)
    assert "C2 RAN" not in outs[3], outs
    # I1: no second restart, no second dialog
    assert_no_dialog(page, 15)
    kid = kernel_id(page)
    assert restart_requests(page) == [f"POST /api/kernels/{kid}/restart 200"], page_log(page)
    assert cell_outputs(page)[0] == outs[0], cell_outputs(page)
    # F2, from the frames: the rerun's first execute_request is the second one sent since the smuggles' cell was
    # started (the first ran that cell)
    frames = ws_frames(page)[start:]
    sent = [i for i, f in enumerate(frames) if f[0] == "sent" and f[2] == "execute_request"]
    assert len(sent) >= 2, frames
    new_kernel = [i for i, f in enumerate(frames) if f[0] == "received" and f[3] not in old_sessions]
    # davos's JavaScript runs the cells once the IOPub status of a kernel_info request of the reconnected page
    # has arrived (IOPub messages before that request came over the connection to the old kernel's ports)
    info_requests = [i for i in range(sent[0], sent[1]) if frames[i][:3] == ("sent", "shell", "kernel_info_request")]
    new_kernel_iopub = [i for i in new_kernel if frames[i][1] == "iopub" and i > min(info_requests, default=sent[1])]
    assert new_kernel_iopub and new_kernel_iopub[0] < sent[1], (
        f"the rerun's first execute_request (frame {sent[1]}) was sent before any IOPub message of the new "
        f"kernel reached the reconnected page (kernel_info requests at {info_requests}, first IOPub message at "
        f"{new_kernel_iopub[:1]}): {frames}"
    )
    # and once its reply has
    info_reply = [i for i in new_kernel if frames[i][1] == "shell" and frames[i][2] == "kernel_info_reply"]
    assert info_reply and info_reply[0] < sent[1], (
        f"the rerun's first execute_request (frame {sent[1]}) was sent before the new kernel's "
        f"kernel_info_reply (first at {info_reply[:1]}): {frames}"
    )


@pytest.mark.parametrize("app", ["nbclassic", "lab", "notebook"])
def test_conflict_the_restarted_kernel_did_not_reach_asks_once_more(notebook_page, tmp_path, app):  # wave 18
    """The same cell, but the restart ends the old kernel before the cell gets to its second conflict. That conflict
    is new to davos in the rerun, so davos asks for a restart once more (in JupyterLab and Notebook 7 with the dialog),
    and then both have their loop note: two restarts for two conflicts, and no third."""
    uv = shutil.which("uv")
    if uv is None:
        require_or_skip("uv", "the parent copies are installed with `uv pip install --target`")
    parent = tmp_path / "parent"
    subprocess.run([uv, "pip", "install", "--quiet", "--target", str(parent), "termcolor==2.4.0", "tabulate==0.9.0"],
                   check=True, capture_output=True, text=True)
    pythonpath = os.pathsep.join(p for p in (str(parent), os.environ.get("PYTHONPATH", "")) if p)
    # longer than Jupyter waits for a kernel to end (5 s), then it kills it
    slow_second = CATCH_BOTH.replace("\ntry:\n    smuggle tab", "\nimport time; time.sleep(8)\ntry:\n    smuggle tab")
    assert slow_second != CATCH_BOTH
    page = notebook_page(app, [c0, "import termcolor, tabulate\nprint('IMPORTED')", slow_second, c2],
                         env={"PYTHONPATH": pythonpath})
    run_cell(page, 0)
    run_cell(page, 1)
    wait_output(page, 1, "IMPORTED")
    run_cell(page, 2, wait=False)

    def shows(*texts: str):
        return lambda: all(text in cell_outputs(page)[2] for text in texts)

    def log() -> str:
        return f"{prompts(page)} {cell_outputs(page)}\n{page_log(page)}"

    if app != "nbclassic":
        accept_restart_dialog(page, timeout=60)
        wait_for(shows(f"TERMCOLOR: {LOOP_START}"), 120, message=log)
        assert len(restart_requests(page)) == 1, page_log(page)
        accept_restart_dialog(page, timeout=60)
    wait_for(shows(f"TERMCOLOR: {LOOP_START}", f"TABULATE: {LOOP_START}"), 180, message=log)
    assert_no_dialog(page, 15)
    assert restart_requests(page) == [f"POST /api/kernels/{kernel_id(page)}/restart 200"] * 2, page_log(page)
    assert "C2 RAN" not in cell_outputs(page)[3], cell_outputs(page)


def parent_termcolor(tmp_path) -> str:
    """termcolor 2.4.0 in a folder outside the dev environment (F8), as shipped with the notebook's environment; the
    PYTHONPATH that has it."""
    uv = shutil.which("uv")
    if uv is None:
        require_or_skip("uv", "the parent copy of termcolor is installed with `uv pip install --target`")
    parent = tmp_path / "parent"
    subprocess.run([uv, "pip", "install", "--quiet", "--target", str(parent), "termcolor==2.4.0"],
                   check=True, capture_output=True, text=True)
    return os.pathsep.join(p for p in (str(parent), os.environ.get("PYTHONPATH", "")) if p)


IMPORT_TERMCOLOR = "import termcolor\nprint('IMPORTED', termcolor.__file__)"


@pytest.mark.parametrize("app", ["lab", "notebook"])
def test_restart_clicked_after_the_wait_has_the_loop_guard(notebook_page, tmp_path, app):  # review 13, I1
    """The user answers "Restart Kernel?" only after davos's wait has run out (e.g. they were away). The timeout note,
    shown while the dialog is still open, says it can be answered. Restart then restarts the kernel and reruns the
    cells; a cell above imports the old termcolor, so the conflict comes back: the loop note, and no second dialog
    (before the fix the timeout had deleted the loop guard, and the rerun asked again)."""
    cells = [c0 + "\ndavos.restart_timeout = 8", IMPORT_TERMCOLOR, c1_new, c2]
    page = notebook_page(app, cells, env={"PYTHONPATH": parent_termcolor(tmp_path)})
    run_cell(page, 0)
    pid1 = wait_output(page, 0, "PID ")
    run_cell(page, 1)
    wait_output(page, 1, str(tmp_path / "parent"))
    run_cell(page, 2, wait=False)
    dialog = page.locator(".jp-Dialog").first
    dialog.wait_for(state="visible", timeout=30_000)
    wait_for(lambda: "was not restarted within 8 s" in cell_outputs(page)[2], 60,
             message=lambda: f"{prompts(page)} {cell_outputs(page)}\n{page_log(page)}")
    assert dialog.is_visible(), page_log(page)
    note = " ".join(cell_outputs(page)[2].split())
    assert "If the notebook is still asking whether to restart the kernel, you can answer it now." in note, note
    assert "cancelled" not in note and "JavaScript" not in note, note
    assert restart_requests(page) == [], page_log(page)
    accept_restart_dialog(page, timeout=5)
    wait_for(lambda: LOOP_START in cell_outputs(page)[2], 120,
             message=lambda: f"{prompts(page)} {cell_outputs(page)}\n{page_log(page)}")
    outs = cell_outputs(page)
    assert outs[0].startswith("PID ") and outs[0] != pid1, (pid1, outs)
    assert "C2 RAN" not in outs[3], outs
    assert_no_dialog(page, 10)
    kid = kernel_id(page)
    assert restart_requests(page) == [f"POST /api/kernels/{kid}/restart 200"], page_log(page)


def tick_do_not_ask_again(page) -> None:
    """Restart the kernel from JupyterLab's toolbar, with "Do not ask me again." ticked in the dialog (JupyterLab
    releases without that checkbox always ask)."""
    page.locator('[data-command="notebook:restart-kernel"]').first.click()
    dialog = page.locator(".jp-Dialog").first
    dialog.wait_for(state="visible", timeout=30_000)
    checkbox = dialog.locator("input[type=checkbox]")
    if checkbox.count():
        checkbox.first.check()
    dialog.locator(".jp-mod-accept").first.click()
    wait_for(lambda: len(restart_requests(page)) == 1, 60, message=lambda: page_log(page))


@pytest.mark.parametrize(("app", "timeout"), [("lab", 1.0), ("lab", 0.4), ("nbclassic", 0.35)])
def test_short_restart_timeout_does_not_loop(notebook_page, tmp_path, app, timeout):  # review 13, I1
    """davos's wait ends about when its JavaScript would restart the kernel, nothing asks the user (the classic
    Notebook never does; JupyterLab after "Do not ask me again."), and a cell above imports the old termcolor. The
    kernel is restarted at most once: not at all if the page sees that davos stopped waiting (the timeout note stays),
    or once, and then the loop note. Before the fix each rerun's restart came just after the timeout, so the kernel
    was restarted every few seconds, without end."""
    cells = [c0 + f"\ndavos.restart_timeout = {timeout}", IMPORT_TERMCOLOR, c1_new, c2]
    page = notebook_page(app, cells, env={"PYTHONPATH": parent_termcolor(tmp_path)})
    if app == "lab":
        tick_do_not_ask_again(page)
        wait_kernel_reaches_page(page)
    before = len(restart_requests(page))
    run_cell(page, 0)
    wait_output(page, 0, "PID ")
    run_cell(page, 1)
    wait_output(page, 1, str(tmp_path / "parent"))
    run_cell(page, 2, wait=False)
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        dialog = page.locator(".jp-Dialog")
        if dialog.count() and dialog.first.is_visible():  # a JupyterLab that always asks
            dialog.first.locator(".jp-mod-accept").first.click()
        time.sleep(0.25)
        assert len(restart_requests(page)) - before <= 1, page_log(page)
    note = f"was not restarted within {timeout:g} s" if len(restart_requests(page)) == before else LOOP_START
    wait_for(lambda: note in cell_outputs(page)[2], 30,
             message=lambda: f"{prompts(page)} {cell_outputs(page)}\n{page_log(page)}")
    assert "C2 RAN" not in cell_outputs(page)[3]


@pytest.mark.parametrize("app", ["lab", "notebook"])
def test_request_the_kernel_gave_up_on_restarts_nothing(notebook_page, app):  # review 13, I1
    """davos's wait ends after its JavaScript first checked that the kernel waits, and before it would restart the
    kernel: the check is repeated just before the restart, so no dialog opens and nothing restarts. (The second check
    is held on its way until the wait has ended.)"""
    page = notebook_page(app, [c0 + "\ndavos.restart_timeout = 3", c1, c2])
    held = hold_requests(page, KERNEL_STATE)
    pid1 = start_conflict(page)
    wait_held(page, held, 1)
    held[0].continue_()
    wait_held(page, held, 2)
    wait_for(lambda: "was not restarted within 3 s" in cell_outputs(page)[1], 60,
             message=lambda: f"{cell_outputs(page)}\n{page_log(page)}")
    assert not logged(page, NOT_LIVE), page_log(page)  # the first check found the kernel waiting
    wait_idle(page)  # the note reaches the page a moment before the server hears that the cell has ended
    held[1].continue_()
    wait_for(lambda: logged(page, NOT_LIVE), 30, message=lambda: page_log(page))
    assert_no_dialog(page, 5)
    assert restart_requests(page) == [], page_log(page)
    assert rerun_pid(page) == pid1


# davos's own requests for the kernel's state (JupyterLab's have a "?<time>" query)
KERNEL_STATE = re.compile(r"/api/kernels/[0-9a-f-]{36}$")
KERNEL_RESTART = re.compile(r"/api/kernels/[0-9a-f-]{36}/restart(\?.*)?$")
# longer than JS_SETTLE (3 s), after which the kernel replaces the output with davos's JavaScript
SLOW = JS_SETTLE + 1


def hold_requests(page, url: re.Pattern[str]) -> list:
    """Hold the page's requests to `url` on their way (a slow connection or server) until the test lets each one go
    on, unchanged, to the real server (`route.continue_()`); the held requests, in order."""
    held: list = []
    page.route(url, held.append)
    return held


def wait_held(page, held: list, n: int, timeout: float = 60) -> None:
    def arrived() -> bool:
        page.wait_for_timeout(1)  # Playwright delivers routes during a Playwright call
        return len(held) >= n
    wait_for(arrived, timeout, message=lambda: f"{len(held)} of {n} requests held; {cell_outputs(page)}\n{page_log(page)}")


@pytest.mark.parametrize("app", ["lab", "notebook", "nbclassic"])
def test_slow_server_still_restarts_and_reruns(notebook_page, app):  # review 14, M1
    """The server takes longer to answer each of davos's requests for the kernel's state than the kernel leaves
    davos's JavaScript in the page: the restart is the usual one (JupyterLab / Notebook 7: with their dialog), and the
    cells are rerun. Before the fix the running cell was looked up after the first answer, when the output was no
    longer in the page, and the kernel was restarted through the REST API: no dialog and no rerun."""
    page = notebook_page(app, [c0, c1, c2])
    held = hold_requests(page, KERNEL_STATE)
    pid1 = start_conflict(page)
    for n in (1, 2):
        wait_held(page, held, n)
        page.wait_for_timeout(SLOW * 1000)
        held[n - 1].continue_()
    if app != "nbclassic":
        page.locator(".jp-Dialog").first.wait_for(state="visible", timeout=30_000)
        assert restart_requests(page) == [], page_log(page)
        assert "nb.ipynb" in accept_restart_dialog(page, timeout=5)
    assert_restarted_and_reran(page, pid1)
    assert_no_dialog(page, 3)
    kid = kernel_id(page)
    assert restart_requests(page) == [f"POST /api/kernels/{kid}/restart 200"], page_log(page)


@pytest.mark.parametrize("app", ["lab", "notebook"])
def test_selecting_a_cell_while_the_server_is_slow_does_not_change_the_rerun(notebook_page, app):  # wave 14
    """The user clicks another cell, below the running one, while davos's last request before the restart is on its
    way: the cells up to the running one are rerun, not up to the clicked one."""
    page = notebook_page(app, [c0, c1, c2])
    held = hold_requests(page, KERNEL_STATE)
    pid1 = start_conflict(page)
    wait_held(page, held, 1)
    held[0].continue_()
    wait_held(page, held, 2)
    select_cell(page, 2)
    held[1].continue_()
    assert "nb.ipynb" in accept_restart_dialog(page, timeout=30)
    assert_restarted_and_reran(page, pid1)
    assert_no_dialog(page, 3)
    assert "C2 RAN" not in cell_outputs(page)[2], cell_outputs(page)


# The keys typed in the page while no dialog was open (a dialog takes the keyboard), in order.
RECORD_KEYS = """() => {
    window.__typed = [];
    window.addEventListener('keydown', (e) => {
        if (!document.querySelector('.jp-Dialog')) window.__typed.push(e.key);
    }, true);
}"""
# letters only: Enter or Space would answer a dialog. Most are command-mode shortcuts of a cell (a, b: insert a cell;
# x: cut; d d: delete; m, r, y: change the type; c, v: copy and paste)
KEYS = "abxddmrycvz"


def sources(page, notebook=None) -> list[tuple[str, str]]:
    """Each cell's type and source, as shown in its editor."""
    if info(page).app == "nbclassic":
        return [tuple(c) for c in page.evaluate(
            "() => Jupyter.notebook.get_cells().map(c => [c.cell_type, c.get_text()])")]
    return [tuple(c) for c in page.evaluate(
        """(cells) => Array.from(document.querySelectorAll(cells)).map(c => [
            ['code', 'markdown', 'raw'].find(t => c.classList.contains('jp-' + t[0].toUpperCase() + t.slice(1) + 'Cell')),
            Array.from(c.querySelectorAll('.cm-line')).map(l => l.textContent).join('\\n')])""",
        _cells(page, notebook))]


def type_until(page, i: int, done, notebook=None, timeout: float = 180) -> None:
    """Go on typing (about 15 keys a second) until `done()`."""
    deadline = time.monotonic() + timeout
    while not done():
        assert time.monotonic() < deadline, f"{sources(page, notebook)}\n{cell_outputs(page, notebook)}\n{page_log(page)}"
        page.keyboard.press(KEYS[i % len(KEYS)])
        i += 1
        page.wait_for_timeout(60)


def start_typing(page, i: int, notebook=None) -> None:
    """Click into cell `i`'s editor, go to its end, and record the keys typed from now on."""
    _cell(page, i, notebook).locator(".CodeMirror" if info(page).app == "nbclassic" else ".cm-content").first.click()
    page.keyboard.press("ControlOrMeta+End")
    page.keyboard.press("End")
    page.evaluate(RECORD_KEYS)


def go_to_cell(page, i: int, notebook: str) -> None:
    """Click the notebook's tab and cell `i`'s editor, and make sure that the focus stays in that notebook.

    JupyterLab 4.3 and 4.4.0 give the notebook whose cell was just run with Shift+Enter the focus once more when it
    has scrolled to its next cell (`_ensureFocus`, about 0.1 s after the key, without davos too), also if the user has
    clicked in another notebook in between. Then click again, as a user would. Only for a moment in which davos's
    JavaScript can't act yet (its first request to the server is held): it must never take the focus."""
    panel = _scope(page, notebook)
    for _ in range(3):
        page.locator(".lm-TabBar-tab", has_text=notebook).first.click()
        _cell(page, i, notebook).locator(".cm-content").first.click()
        stays_until = time.monotonic() + 0.6
        while page.evaluate("(panel) => document.querySelector(panel).contains(document.activeElement)", panel):
            if time.monotonic() > stays_until:
                return
            page.wait_for_timeout(20)
    pytest.fail(f"the focus doesn't stay in {notebook}")


def typed(page) -> str:
    return "".join(page.evaluate("() => window.__typed"))


NOTES = "y = 0  # "


@pytest.mark.parametrize(("app", "asks"), [("lab", True), ("notebook", True), ("lab", False), ("nbclassic", False)])
def test_typing_in_another_cell_is_not_disturbed(notebook_page, app, asks):  # review 16, M1
    """The user starts the smuggle's cell and goes on typing in a cell below: before davos's request, until the dialog
    opens, and from Restart on. Every key lands in that cell, and no cell is added, removed or changed. (Before the
    fix, davos's JavaScript selected the smuggle's cell about a second before the dialog, and the keys ran as notebook
    shortcuts on it.) `asks` false: nothing takes the keyboard in between (the classic Notebook; JupyterLab after "Do
    not ask me again.").

    The typing goes on until the cells have run, in every release (review 17, F1: running them puts the notebook in
    command mode, and davos's JavaScript puts it back in edit mode at once)."""
    page = notebook_page(app, [c0, c1, c2, NOTES])
    if app != "nbclassic" and not asks:
        tick_do_not_ask_again(page)
        wait_kernel_reaches_page(page)
    before = len(restart_requests(page))
    pid1 = start_conflict(page)
    expected = [("code", c0), ("code", c1_new), ("code", c2)]
    held = hold_requests(page, KERNEL_RESTART)
    start_typing(page, 3)
    dialog = page.locator(".jp-Dialog").first
    type_until(page, 0, lambda: dialog.is_visible() or held)
    first = typed(page)
    assert first and sources(page) == [*expected, ("code", NOTES + first)], page_log(page)
    if dialog.is_visible():  # (some JupyterLab releases always ask)
        assert not held
        accept_restart_dialog(page, timeout=5)
        type_until(page, len(first), lambda: held)
    else:
        assert not asks, page_log(page)
    held[0].continue_()
    type_until(page, len(typed(page)), lambda: "TC 2.3.0" in cell_outputs(page)[1])
    ends = time.monotonic() + 2
    type_until(page, len(typed(page)), lambda: time.monotonic() > ends)
    assert_restarted_and_reran(page, pid1)
    assert sources(page) == [*expected, ("code", NOTES + typed(page))], page_log(page)
    assert len(held) == 1, page_log(page)
    kid = kernel_id(page)
    assert restart_requests(page)[before:] == [f"POST /api/kernels/{kid}/restart 200"], page_log(page)


def move_tab_to_the_right(page, name: str) -> None:
    """Drag a notebook's tab to the right edge: it is shown side by side with the other one."""
    area = page.locator(".jp-NotebookPanel:visible").first.bounding_box()
    middle = area["y"] + area["height"] / 2
    page.locator(".lm-TabBar-tab", has_text=name).first.hover()
    page.mouse.down()
    page.mouse.move(area["x"] + area["width"] / 2, middle, steps=5)
    page.mouse.move(area["x"] + area["width"] - 15, middle, steps=5)
    page.mouse.up()
    wait_for(lambda: page.locator(".jp-NotebookPanel:visible").count() == 2, 10, message=lambda: page_log(page))


@pytest.mark.parametrize("side_by_side", [False, True])
def test_typing_in_another_notebook_is_not_disturbed(notebook_page, side_by_side):  # wave 16
    """The same, typing in another notebook, in another tab or side by side with the smuggle's: the keys land there,
    before the dialog and after it, and that notebook is still shown."""
    page = notebook_page("lab", [c0, c1, c2], name="a.ipynb")
    open_notebook(page, "b.ipynb", ["x = 0", NOTES])
    if side_by_side:
        move_tab_to_the_right(page, "b.ipynb")
    page.locator(".lm-TabBar-tab", has_text="a.ipynb").first.click()
    states = hold_requests(page, KERNEL_STATE)
    pid1 = start_conflict(page, notebook="a.ipynb")
    go_to_cell(page, 1, "b.ipynb")
    start_typing(page, 1, "b.ipynb")
    type_until(page, 0, lambda: states, "b.ipynb")
    page.unroute(KERNEL_STATE)  # (lets the held request go on too)
    dialog = page.locator(".jp-Dialog").first
    type_until(page, len(typed(page)), dialog.is_visible, "b.ipynb")
    first = typed(page)
    assert first and sources(page, "b.ipynb") == [("code", "x = 0"), ("code", NOTES + first)], page_log(page)
    assert "a.ipynb" in accept_restart_dialog(page, timeout=5)
    type_until(page, len(first), lambda: "TC 2.3.0" in cell_outputs(page, "a.ipynb")[1], "b.ipynb")
    ends = time.monotonic() + 2
    type_until(page, len(typed(page)), lambda: time.monotonic() > ends, "b.ipynb")
    assert_restarted_and_reran(page, pid1, "a.ipynb")
    assert sources(page, "b.ipynb") == [("code", "x = 0"), ("code", NOTES + typed(page))], page_log(page)
    assert sources(page, "a.ipynb") == [("code", c0), ("code", c1_new), ("code", c2)], page_log(page)
    assert _cell(page, 1, "b.ipynb").is_visible()


def selection(page, notebook=None) -> tuple[list[int], list[int]]:
    """The active cell (the one a command-mode key acts on) and the selected cells."""
    if info(page).app == "nbclassic":
        active, selected = page.evaluate(
            "() => [[Jupyter.notebook.get_selected_index()], Jupyter.notebook.get_selected_cells_indices()]")
        return active, selected
    active, selected = page.evaluate(
        """(cells) => ['jp-mod-active', 'jp-mod-selected'].map((name) => Array.from(document.querySelectorAll(cells))
            .flatMap((cell, i) => cell.classList.contains(name) ? [i] : []))""", _cells(page, notebook))
    return active, selected


# keys pressed after a click on cell 3's prompt, and the active and selected cells then
SELECTIONS = {
    "one": ([], ([3], [3])),
    "down": (["Shift+ArrowDown"], ([4], [3, 4])),
    "up": (["Shift+ArrowUp"] * 3, ([0], [0, 1, 2, 3])),
    "all": (["ControlOrMeta+a"], ([3], [0, 1, 2, 3, 4])),
}


@pytest.mark.parametrize(("app", "keys", "elsewhere"), [
    *((app, keys, elsewhere) for elsewhere in (False, True)
      for app, keys in (("lab", "one"), ("lab", "down"), ("lab", "up"), ("lab", "all"), ("notebook", "one"), ("notebook", "down"))),
    ("nbclassic", "one", False), ("nbclassic", "down", False),  # (its shortcuts also take the keys typed in such a field)
])
def test_selected_cells_stay_selected(notebook_page, app, keys, elsewhere):  # review 17, F2
    """The user starts the smuggle's cell and then selects other cells, in command mode: the active cell and the selected
    ones are the same when the dialog is open, after Restart, and after the rerun, and the next key acts on them.
    `elsewhere`: the user then goes on in a text field of the page, outside the notebook."""
    page = notebook_page(app, [c0, c1, c2, "z = 0", "w = 0"])
    states = hold_requests(page, KERNEL_STATE)
    pid1 = start_conflict(page)
    wait_held(page, states, 1)
    pressed, expected = SELECTIONS[keys]
    select_cell(page, 3)
    for key in pressed:
        page.keyboard.press(key)
    wait_for(lambda: selection(page) == expected, 5, message=lambda: str(selection(page)))
    if elsewhere:
        page.wait_for_timeout(500)  # JupyterLab gives the notebook the focus again a moment after Shift+Arrow
        page.evaluate("""() => {
            const field = document.createElement('input');
            field.id = 'field';
            document.body.append(field);
            field.focus();
        }""")
        page.keyboard.press("p")
    restarts = hold_requests(page, KERNEL_RESTART)
    states[0].continue_()
    wait_held(page, states, 2)
    states[1].continue_()
    if app != "nbclassic":
        page.locator(".jp-Dialog").first.wait_for(state="visible", timeout=30_000)
        assert selection(page) == expected, page_log(page)
        accept_restart_dialog(page, timeout=5)
    wait_held(page, restarts, 1)
    page.wait_for_timeout(500)
    assert selection(page) == expected, page_log(page)
    restarts[0].continue_()
    assert_restarted_and_reran(page, pid1)
    page.wait_for_timeout(1000)
    assert selection(page) == expected, page_log(page)
    assert [source for _, source in sources(page)] == [c0, c1_new, c2, "z = 0", "w = 0"]
    if elsewhere:
        page.keyboard.press("q")
        assert page.evaluate("() => document.getElementById('field').value") == "pq"
        assert selection(page) == expected
    else:
        page.keyboard.press("ArrowUp" if expected[0][0] else "ArrowDown")
        now = expected[0][0] - 1 if expected[0][0] else 1
        wait_for(lambda: selection(page) == ([now], [now]), 5, message=lambda: str(selection(page)))


def test_selected_cells_of_a_notebook_in_the_background_stay_selected(notebook_page):  # review 17, F2
    """The user selects two cells in the smuggle's notebook and goes to another notebook, where two are selected too:
    both notebooks' selections are the same after the rerun, and the other notebook is still shown."""
    page = notebook_page("lab", [c0, c1, c2, "z = 0"], name="a.ipynb")
    open_notebook(page, "b.ipynb", ["x = 0", "y = 0", "v = 0"])
    page.locator(".lm-TabBar-tab", has_text="a.ipynb").first.click()
    states = hold_requests(page, KERNEL_STATE)
    pid1 = start_conflict(page, notebook="a.ipynb")
    wait_held(page, states, 1)
    select_cell(page, 2, "a.ipynb")
    page.keyboard.press("Shift+ArrowDown")
    page.locator(".lm-TabBar-tab", has_text="b.ipynb").first.click()
    select_cell(page, 2, "b.ipynb")
    page.keyboard.press("Shift+ArrowUp")

    def both() -> list:
        return [selection(page, "a.ipynb"), selection(page, "b.ipynb")]

    expected = [([3], [2, 3]), ([1], [1, 2])]
    wait_for(lambda: both() == expected, 5, message=lambda: str(both()))
    states[0].continue_()
    wait_held(page, states, 2)
    states[1].continue_()
    page.locator(".jp-Dialog").first.wait_for(state="visible", timeout=30_000)
    assert both() == expected, page_log(page)
    assert "a.ipynb" in accept_restart_dialog(page, timeout=5)
    assert_restarted_and_reran(page, pid1, "a.ipynb")
    page.wait_for_timeout(1000)
    assert both() == expected, page_log(page)
    assert _cell(page, 1, "b.ipynb").is_visible()
    page.keyboard.press("ArrowUp")
    wait_for(lambda: selection(page, "b.ipynb") == ([0], [0]), 5, message=lambda: str(both()))


# What the browser does to a page whose window (or tab) the user has left: no focus event reaches the page, although
# `element.focus()` still changes `document.activeElement` (seen in a headed Chromium with another tab in front).
# Playwright's headless Chromium keeps every page focused, whatever is in front and with its focus emulation off, so a
# test can't take the focus away for real: it drops the browser's own focus events before the page's listeners get
# them. Events made by JavaScript arrive in a real unfocused window too: "scripted" drops JavaScript's `focus` events
# as well, for a notebook that can't be made the current one at all.
LEAVE_WINDOW = """(scripted) => {
    window.__left = {scripted: scripted, dropped: 0};
    if (window.__leave_installed) return;
    window.__leave_installed = true;
    for (const type of ['focus', 'blur', 'focusin', 'focusout']) {
        window.addEventListener(type, (e) => {
            if (window.__left && (e.isTrusted || (window.__left.scripted && type === 'focus'))) {
                window.__left.dropped++;
                e.stopImmediatePropagation();
            }
        }, true);
    }
}"""

def leave_window(page, scripted: bool = False) -> None:
    """The user goes to another application."""
    page.evaluate(LEAVE_WINDOW, scripted)

def return_to_window(page) -> None:
    page.evaluate("() => { window.__left = null; }")

def acts_on_current_notebook(page) -> bool:
    """Do JupyterLab's notebook commands act on the current notebook, whichever one they are given (before 4.4)?"""
    version = page.evaluate("() => JSON.parse(document.getElementById('jupyter-config-data').textContent).appVersion")
    return tuple(int(n) for n in version.split(".")[:2]) < (4, 4)

def user_state(page, notebook: str) -> dict[str, object]:
    """What must not change in the notebook the user is in."""
    return {
        "outputs": cell_outputs(page, notebook),
        "prompts": prompts(page, notebook),
        "sources": sources(page, notebook),
        "selection": selection(page, notebook),
        "shown": _cell(page, 0, notebook).is_visible(),
        "focus": page.evaluate(
            "(cells) => Array.from(document.querySelectorAll(cells)).map(c => c.contains(document.activeElement))",
            _cells(page, notebook)),
    }

def wait_restart_log(page, text: str) -> None:
    wait_for(lambda: [line for line in console_lines(page) if text in line], 60, message=lambda: page_log(page))

@pytest.mark.parametrize("scripted", [False, True], ids=["left", "never-current"])
@pytest.mark.parametrize("when", ["before the dialog", "during the restart"])
def test_unfocused_window_restarts_and_reruns_only_its_own_notebook(notebook_page, when, scripted):  # review 18, F1
    """The user starts the smuggle's cell in a.ipynb, goes to b.ipynb and then to another application: before davos's
    request, or while the kernel restarts. Only a's kernel is restarted, only a's cells are run again, and b.ipynb is
    as the user left it. (Before the fix, JupyterLab before 4.4 restarted b's kernel, or ran b's cells.)

    "never-current": a.ipynb can't be made the current notebook at all. JupyterLab before 4.4 then restarts a's kernel
    through the REST API (before the dialog), or doesn't run the cells again (after it)."""
    page = notebook_page("lab", [c0, c1, c2], name="a.ipynb")
    open_notebook(page, "b.ipynb", ["import os; print('PID', os.getpid())", "print('B1 RAN')"])
    run_cell(page, 0, notebook="b.ipynb")
    b_pid = wait_output(page, 0, "PID ", notebook="b.ipynb")
    refused = scripted and acts_on_current_notebook(page)
    a_kernel = kernel_id(page, "a.ipynb")
    page.locator(".lm-TabBar-tab", has_text="a.ipynb").first.click()
    url = KERNEL_STATE if when == "before the dialog" else KERNEL_RESTART
    held = hold_requests(page, url)
    pid1 = start_conflict(page, notebook="a.ipynb")
    if when == "during the restart":
        assert "a.ipynb" in accept_restart_dialog(page, timeout=60)
    wait_held(page, held, 1)
    go_to_cell(page, 1, "b.ipynb")
    select_cell(page, 1, notebook="b.ipynb")
    wait_for(lambda: selection(page, "b.ipynb") == ([1], [1]), 5, message=lambda: str(selection(page, "b.ipynb")))
    before = user_state(page, "b.ipynb")
    assert before["selection"] == ([1], [1]) and before["shown"], before
    leave_window(page, scripted)
    page.unroute(url)  # (lets the held request go on too)
    if when == "before the dialog" and not refused:
        dialog = page.locator(".jp-Dialog").first
        wait_for(lambda: dialog.is_visible() or restart_requests(page), 60, message=lambda: page_log(page))
        assert dialog.is_visible(), page_log(page)
        assert "kernel of a.ipynb" in dialog.inner_text()
        return_to_window(page)
        accept_restart_dialog(page, timeout=5)
    if refused:
        if when == "before the dialog":
            wait_restart_log(page, "this notebook can't be made the current one); restarting the kernel through the server")
        else:
            wait_restart_log(page, "its notebook can't be made the current one); run them yourself")
        wait_kernel_reaches_page(page, "a.ipynb")
        assert_no_dialog(page, 3)
        assert RERUN_YOURSELF in cell_outputs(page, "a.ipynb")[1], page_log(page)
    else:
        wait_for(lambda: "TC 2.3.0" in cell_outputs(page, "a.ipynb")[1] or "B1 RAN" in cell_outputs(page, "b.ipynb")[1],
                 180, message=lambda: f"{cell_outputs(page, 'a.ipynb')}\n{page_log(page)}")
        assert "B1 RAN" not in cell_outputs(page, "b.ipynb")[1], page_log(page)
        assert_restarted_and_reran(page, pid1, notebook="a.ipynb")
    page.wait_for_timeout(1000)
    assert restart_requests(page) == [f"POST /api/kernels/{a_kernel}/restart 200"], page_log(page)
    assert user_state(page, "b.ipynb") == before, page_log(page)
    return_to_window(page)
    assert rerun_pid(page, "b.ipynb") == b_pid  # b's kernel was not restarted
    page.locator(".lm-TabBar-tab", has_text="a.ipynb").first.click()
    assert rerun_pid(page, "a.ipynb") != pid1  # a's kernel was

def test_notebook_opened_in_an_unfocused_window_is_not_restarted(notebook_page):  # wave 18
    """The user opens b.ipynb while a.ipynb installs, and goes to another application before it is there. JupyterLab's
    notebook commands before 4.4 then act on b.ipynb, although a.ipynb is still the page's current tab: the dialog is
    for a.ipynb all the same, and only a's cells run again."""
    page = notebook_page("lab", [c0, c1, c2], name="a.ipynb")
    a_kernel = kernel_id(page, "a.ipynb")
    held = hold_requests(page, KERNEL_STATE)
    pid1 = start_conflict(page, notebook="a.ipynb")
    wait_held(page, held, 1)
    # (the file browser has the focus: no notebook is active when b.ipynb arrives)
    page.locator(".jp-DirListing-content").first.click(position={"x": 5, "y": 200})
    page.evaluate("() => document.activeElement.blur()")
    leave_window(page)
    open_notebook(page, "b.ipynb", ["print('B0 RAN')", "print('B1 RAN')"])
    page.unroute(KERNEL_STATE)  # (lets the held request go on too)
    dialog = page.locator(".jp-Dialog").first
    wait_for(lambda: dialog.is_visible() or restart_requests(page), 60, message=lambda: page_log(page))
    assert dialog.is_visible(), page_log(page)
    assert "kernel of a.ipynb" in dialog.inner_text()
    accept_restart_dialog(page, timeout=5)
    assert_restarted_and_reran(page, pid1, notebook="a.ipynb")
    page.wait_for_timeout(1000)
    assert restart_requests(page) == [f"POST /api/kernels/{a_kernel}/restart 200"], page_log(page)
    assert "RAN" not in "".join(cell_outputs(page, "b.ipynb")), page_log(page)

def rename_in_file_browser(page, name: str) -> None:
    """Start renaming the file `name` in the file browser (its inline editor; the old name's stem is selected)."""
    page.locator(".jp-DirListing-itemText", has_text=name).first.click()
    page.keyboard.press("F2")
    page.locator(".jp-DirListing-editor").wait_for(state="visible", timeout=10_000)


def files(page) -> list[str]:
    return sorted(p.name for p in info(page).root.iterdir() if p.suffix == ".txt")


@pytest.mark.parametrize("asks", [True, False])
def test_renaming_a_file_during_the_rerun_is_not_disturbed(notebook_page, asks):  # review 19, F1
    """The user is typing a file's new name in the file browser when davos runs the cells again: the editor stays open
    with the text, the file isn't renamed yet, and the next keys go there. (Before the fix, davos took the focus away
    from it, which renames the file to what was typed so far, and the next keys went to the list of files.) `asks`
    false: JupyterLab restarts the kernel without its dialog ("Do not ask me again."), so davos's JavaScript acts
    twice while the editor is open, before the restart too."""
    page = notebook_page("lab", [c0, c1, c2], name="a.ipynb")
    (info(page).root / "keep.txt").write_text("x\n")
    page.locator("[data-command='filebrowser:refresh'], [title='Refresh the file browser']").first.click()
    page.locator(".jp-DirListing-itemText", has_text="keep.txt").first.wait_for(timeout=20_000)
    if not asks:
        tick_do_not_ask_again(page)
        wait_kernel_reaches_page(page, "a.ipynb")
    before = len(restart_requests(page))
    states = [] if asks else hold_requests(page, KERNEL_STATE)
    restarts = hold_requests(page, KERNEL_RESTART)
    pid1 = start_conflict(page, notebook="a.ipynb")
    editor = page.locator(".jp-DirListing-editor")
    if asks:
        assert "a.ipynb" in accept_restart_dialog(page, timeout=60)
        wait_held(page, restarts, 1)
        rename_in_file_browser(page, "keep.txt")
        page.keyboard.type("zz")
    else:
        wait_held(page, states, 1)
        rename_in_file_browser(page, "keep.txt")
        page.keyboard.type("z")
        for n in (1, 2):
            wait_held(page, states, n)
            states[n - 1].continue_()
        dialog = page.locator(".jp-Dialog").first
        wait_for(lambda: page.wait_for_timeout(1) or restarts or dialog.is_visible(), 60, message=lambda: page_log(page))
        if dialog.is_visible():  # (JupyterLab before 4.3 always asks, and the dialog takes the focus)
            assert acts_on_current_notebook(page), page_log(page)
            accept_restart_dialog(page, timeout=5)
            wait_held(page, restarts, 1)
            (info(page).root / "z.txt").rename(info(page).root / "keep.txt")
            page.locator("[data-command='filebrowser:refresh'], [title='Refresh the file browser']").first.click()
            page.locator(".jp-DirListing-itemText", has_text="keep.txt").first.wait_for(timeout=20_000)
            rename_in_file_browser(page, "keep.txt")
            page.keyboard.type("z")
        assert editor.is_visible() and files(page) == ["keep.txt"], (files(page), page_log(page))
        page.keyboard.type("z")
    assert editor.input_value() == "zz.txt" and files(page) == ["keep.txt"], page_log(page)
    restarts[0].continue_()
    assert_restarted_and_reran(page, pid1, "a.ipynb")
    page.wait_for_timeout(1000)
    assert editor.is_visible() and files(page) == ["keep.txt"], (files(page), page_log(page))
    page.keyboard.type("final")
    assert editor.input_value() == "zzfinal.txt", page_log(page)
    page.keyboard.press("Enter")
    wait_for(lambda: files(page) == ["zzfinal.txt"], 10, message=lambda: f"{files(page)}\n{page_log(page)}")
    assert page.locator(".lm-DockPanel-tabBar .lm-TabBar-tab").count() == 1  # (Enter didn't open a file)
    assert len(restart_requests(page)) == before + 1, page_log(page)


def open_dialog(page, menu: str, item: str) -> None:
    page.locator(".lm-MenuBar-item", has_text=menu).first.click()
    page.locator(".lm-Menu-itemLabel", has_text=item).first.click()
    page.locator(".jp-Dialog").first.wait_for(state="visible", timeout=10_000)


def restart_log(page) -> list[str]:
    """What davos's restart JavaScript wrote to the console about a restart or rerun it did not do as usual."""
    return [line for line in console_lines(page) if "davos: " in line and "restart" in line]


B_CELLS = ["import os; print('PID', os.getpid())", "print('B1 RAN')"]


@pytest.mark.parametrize("dialog", ["about", "rename"])
@pytest.mark.parametrize("when", ["before the dialog", "during the restart"])
def test_open_dialog_delays_the_restart_and_the_rerun(notebook_page, when, dialog):  # review 19, F2
    """The user is in b.ipynb with a JupyterLab dialog open when davos's JavaScript acts for a.ipynb. JupyterLab before
    4.4 can't act on a.ipynb then: davos waits until the dialog is closed, and goes on as usual (later releases show
    the restart dialog after it, or run the cells at once). Keys typed in the dialog go there. (Before the fix, a's
    kernel was restarted without a question, or its cells were not run again.)"""
    page = notebook_page("lab", [c0, c1, c2], name="a.ipynb")
    open_notebook(page, "b.ipynb", B_CELLS)
    run_cell(page, 0, notebook="b.ipynb")
    b_pid = wait_output(page, 0, "PID ", notebook="b.ipynb")
    waits = acts_on_current_notebook(page)
    a_kernel = kernel_id(page, "a.ipynb")
    page.locator(".lm-TabBar-tab", has_text="a.ipynb").first.click()
    url = KERNEL_STATE if when == "before the dialog" else KERNEL_RESTART
    held = hold_requests(page, url)
    pid1 = start_conflict(page, notebook="a.ipynb")
    if when == "during the restart":
        assert "a.ipynb" in accept_restart_dialog(page, timeout=60)
    wait_held(page, held, 1)
    go_to_cell(page, 1, "b.ipynb")
    before = user_state(page, "b.ipynb")
    del before["focus"]  # (choosing from the menu takes it out of the cell)
    if dialog == "about":
        open_dialog(page, "Help", "About JupyterLab")
    else:
        open_dialog(page, "File", "Rename Notebook")
        page.locator(".jp-Dialog input").first.fill("")
    page.unroute(url)  # (lets the held request go on too)
    typed_name = ""
    ends = time.monotonic() + 6
    while time.monotonic() < ends:  # davos's JavaScript has long asked the server, or the new kernel is there
        if dialog == "rename" and len(typed_name) < 40:
            page.keyboard.press("c")
            typed_name += "c"
        page.wait_for_timeout(100)
    assert page.locator(".jp-Dialog").count() == 1 and restart_log(page) == [], page_log(page)
    if when == "before the dialog":
        assert restart_requests(page) == [], page_log(page)
    elif waits:
        wait_kernel_reaches_page(page, "a.ipynb")
        assert "TC 2.3.0" not in cell_outputs(page, "a.ipynb")[1], page_log(page)
    else:
        wait_for(lambda: "TC 2.3.0" in cell_outputs(page, "a.ipynb")[1], 180, message=lambda: page_log(page))
    if dialog == "about":
        page.keyboard.press("Escape")
        b_name = "b.ipynb"
    else:
        assert page.locator(".jp-Dialog input").first.input_value() == typed_name, page_log(page)
        page.keyboard.type(".ipynb")
        page.keyboard.press("Enter")
        b_name = f"{typed_name}.ipynb"
        wait_for(lambda: (info(page).root / b_name).exists(), 10, message=lambda: page_log(page))
    if when == "before the dialog":
        wait_for(lambda: "Restart" in "".join(page.locator(".jp-Dialog").all_inner_texts()), 20,
                 message=lambda: page_log(page))
        assert restart_requests(page) == [], page_log(page)
        assert "kernel of a.ipynb" in accept_restart_dialog(page, timeout=5)
    assert_restarted_and_reran(page, pid1, notebook="a.ipynb")
    page.wait_for_timeout(1000)
    assert restart_requests(page) == [f"POST /api/kernels/{a_kernel}/restart 200"], page_log(page)
    assert restart_log(page) == [], page_log(page)
    after = user_state(page, b_name)
    del after["focus"]
    assert after == before, page_log(page)
    assert rerun_pid(page, b_name) == b_pid  # b's kernel was not restarted


@pytest.mark.parametrize("when", ["before the dialog", "during the restart"])
def test_two_notebooks_with_a_conflict_each_ask_and_rerun(notebook_page, when):  # review 19, F2
    """Two notebooks hit a conflict. b's restart confirmation is open when a's request arrives, or when a's kernel has
    restarted. Each kernel is restarted once, after its own confirmation, and each notebook's cells run again."""
    page = notebook_page("lab", [c0, c1, c2], name="a.ipynb")
    open_notebook(page, "b.ipynb", [c0, c1, c2])
    waits = acts_on_current_notebook(page)
    kernels = {name: kernel_id(page, name) for name in ("a.ipynb", "b.ipynb")}
    # b is ready for its conflict
    for i in (0, 1):
        run_cell(page, i, notebook="b.ipynb")
    wait_output(page, 1, "TC 2.4.0", notebook="b.ipynb")
    b_pid = wait_output(page, 0, "PID ", notebook="b.ipynb")
    edit_cell(page, 1, c1_new, notebook="b.ipynb")
    page.locator(".lm-TabBar-tab", has_text="a.ipynb").first.click()
    url = re.compile(rf"/api/kernels/{kernels['a.ipynb']}" + ("$" if when == "before the dialog" else r"/restart(\?.*)?$"))
    held = hold_requests(page, url)
    a_pid = start_conflict(page, notebook="a.ipynb")
    if when == "during the restart":
        assert "kernel of a.ipynb" in accept_restart_dialog(page, timeout=60)
    wait_held(page, held, 1)
    go_to_cell(page, 1, "b.ipynb")
    run_cell(page, 1, wait=False, notebook="b.ipynb")
    dialog = page.locator(".jp-Dialog").first
    dialog.wait_for(state="visible", timeout=60_000)
    assert "kernel of b.ipynb" in dialog.inner_text()
    page.unroute(url)  # (lets the held request go on too)
    page.wait_for_timeout(5000)
    assert page.locator(".jp-Dialog").count() == 1 and "kernel of b.ipynb" in dialog.inner_text(), page_log(page)
    assert restart_log(page) == [], page_log(page)
    a_restart, b_restart = (f"POST /api/kernels/{kernels[name]}/restart 200" for name in ("a.ipynb", "b.ipynb"))
    assert restart_requests(page) == ([] if when == "before the dialog" else [a_restart]), page_log(page)
    if when == "during the restart" and waits:
        assert "TC 2.3.0" not in cell_outputs(page, "a.ipynb")[1], page_log(page)
    # (not `accept_restart_dialog()`: a's dialog can take the place of b's at once)
    dialog.locator("button.jp-mod-accept").click()
    if when == "before the dialog":
        wait_for(lambda: "kernel of a.ipynb" in "".join(page.locator(".jp-Dialog").all_inner_texts()), 20,
                 message=lambda: page_log(page))
        assert a_restart not in restart_requests(page), page_log(page)
        accept_restart_dialog(page, timeout=5)
    assert_restarted_and_reran(page, a_pid, notebook="a.ipynb")
    assert_restarted_and_reran(page, b_pid, notebook="b.ipynb")
    assert_no_dialog(page, 3)
    assert sorted(restart_requests(page)) == sorted([a_restart, b_restart]), page_log(page)
    assert restart_log(page) == [], page_log(page)


def test_request_that_ends_behind_an_open_dialog_restarts_nothing(notebook_page):  # review 19, F2
    """The kernel stops waiting while another dialog is open: no kernel is restarted, then or when the dialog is
    closed. (JupyterLab from 4.4 on has queued its restart dialog by then: it is shown, and cancelled here.)"""
    page = notebook_page("lab", [c0 + "\ndavos.config.restart_timeout = 12", c1, c2], name="a.ipynb")
    open_notebook(page, "b.ipynb", B_CELLS)
    waits = acts_on_current_notebook(page)
    page.locator(".lm-TabBar-tab", has_text="a.ipynb").first.click()
    held = hold_requests(page, KERNEL_STATE)
    start_conflict(page, notebook="a.ipynb")
    wait_held(page, held, 1)
    go_to_cell(page, 1, "b.ipynb")
    open_dialog(page, "Help", "About JupyterLab")
    page.unroute(KERNEL_STATE)  # (lets the held request go on too)
    wait_for(lambda: "not restarted" in cell_outputs(page, "a.ipynb")[1], 60,
             message=lambda: f"{cell_outputs(page, 'a.ipynb')}\n{page_log(page)}")
    if waits:
        wait_restart_log(page, "davos: not restarting the kernel (this request is not live")
    page.keyboard.press("Escape")
    if not waits:
        assert "a.ipynb" in reject_restart_dialog(page, timeout=20)
    assert_no_dialog(page, 3)
    assert restart_requests(page) == [], page_log(page)


def test_dialog_left_open_after_the_restart_gives_up_the_rerun(notebook_page):  # review 19, F2
    """A dialog that stays open longer than davos waits after the restart (10 minutes; 3 s here): JupyterLab before 4.4
    doesn't run the cells again, also not when the dialog is closed later, and davos says so."""
    page = notebook_page("lab", [c0, c1, c2], name="a.ipynb", test_options={"dialogWait": 3000})
    open_notebook(page, "b.ipynb", B_CELLS)
    page.locator(".lm-TabBar-tab", has_text="a.ipynb").first.click()
    held = hold_requests(page, KERNEL_RESTART)
    pid1 = start_conflict(page, notebook="a.ipynb")
    accept_restart_dialog(page, timeout=60)
    wait_held(page, held, 1)
    go_to_cell(page, 1, "b.ipynb")
    open_dialog(page, "Help", "About JupyterLab")
    page.unroute(KERNEL_RESTART)  # (lets the held request go on too)
    if acts_on_current_notebook(page):
        wait_restart_log(page, "its notebook can't be made the current one); run them yourself")
        page.keyboard.press("Escape")
        page.wait_for_timeout(3000)
        assert "TC 2.3.0" not in cell_outputs(page, "a.ipynb")[1], page_log(page)
        assert RERUN_YOURSELF in cell_outputs(page, "a.ipynb")[1], page_log(page)
    else:
        assert_restarted_and_reran(page, pid1, notebook="a.ipynb")
    assert len(restart_requests(page)) == 1 and "RAN" not in "".join(cell_outputs(page, "b.ipynb")), page_log(page)


@pytest.mark.parametrize("app", ["lab", "notebook"])
@pytest.mark.parametrize("change", ["added", "deleted"])
def test_rerun_follows_cells_changed_during_the_restart(notebook_page, app, change):  # wave 17
    """While the restart request is on its way, the user adds a cell above the running one (the cells up to the running
    one are rerun), or deletes the running one (no cell is run, and the page's console says so)."""
    page = notebook_page(app, [c0, c1, c2])
    pid1 = start_conflict(page)
    held = hold_requests(page, KERNEL_RESTART)
    assert "nb.ipynb" in accept_restart_dialog(page, timeout=30)
    wait_held(page, held, 1)
    if change == "added":
        select_cell(page, 0)
        page.keyboard.press("a")
        wait_for(lambda: len(prompts(page)) == 4, 10, message=lambda: str(prompts(page)))
        held[0].continue_()
        wait_for(lambda: "TC 2.3.0" in cell_outputs(page)[2], 180,
                 message=lambda: f"{prompts(page)} {cell_outputs(page)}\n{page_log(page)}")
        outs = cell_outputs(page)
        assert outs[1].startswith("PID ") and outs[1] != pid1, (pid1, outs)
        assert "C2 RAN" not in outs[3], outs
    else:
        select_cell(page, 1)
        page.keyboard.press("d")
        page.keyboard.press("d")
        wait_for(lambda: len(prompts(page)) == 2, 10, message=lambda: str(prompts(page)))
        held[0].continue_()
        wait_for(lambda: logged(page, "warning: davos: the kernel was restarted, but running the cells failed ("), 60,
                 message=lambda: page_log(page))
        assert_no_dialog(page, 3)
        assert cell_outputs(page) == [pid1, ""], page_log(page)
        assert rerun_pid(page) != pid1
    assert len(held) == 1, page_log(page)


@pytest.mark.parametrize("app", ["lab", "notebook"])
def test_running_cell_out_of_the_page_still_gets_the_dialog(notebook_page, app):  # wave 14
    """With JupyterLab's "full" windowing mode, a cell scrolled out of view is taken out of the page, so davos's
    JavaScript can't select it. The kernel is still restarted through JupyterLab's dialog, never without one, and no
    other cell is run in its place; the note davos printed says what to do."""
    page = notebook_page(app, [c0, c1, *(f"print('BELOW {i}')\n" + "#\n" * 20 for i in range(40))],
                         windowing_mode="full")
    held = hold_requests(page, KERNEL_STATE)
    run_cell(page, 0)
    pid1 = wait_output(page, 0, "PID ")
    run_cell(page, 1)
    wait_output(page, 1, "TC 2.4.0")
    edit_cell(page, 1, c1_new)
    run_cell(page, 1, wait=False)
    wait_held(page, held, 1)
    # scroll to the end of the notebook
    cell = page.locator(".jp-Notebook .jp-Cell", has_text="2.3.0")
    page.locator(".jp-Notebook .jp-Cell").first.hover()

    def scrolled_out() -> bool:
        page.mouse.wheel(0, 3000)
        return cell.count() == 0

    wait_for(scrolled_out, 30, message=lambda: page_log(page))
    held[0].continue_()
    wait_held(page, held, 2)
    held[1].continue_()
    assert "nb.ipynb" in accept_restart_dialog(page, timeout=30)
    wait_for(lambda: restart_requests(page), 30, message=lambda: page_log(page))
    kid = kernel_id(page)
    wait_kernel_reaches_page(page)
    page.wait_for_timeout(3000)
    assert restart_requests(page) == [f"POST /api/kernels/{kid}/restart 200"], page_log(page)

    def scrolled_back() -> bool:
        page.mouse.wheel(0, -3000)
        # all of the first cell: JupyterLab can show its output before its input (which `rerun_pid` needs)
        return (cell.count() == 1 and pid1 in cell_outputs(page)[0]  # the first cell didn't run again
                and prompts(page)[0] != "")

    wait_for(scrolled_back, 30, message=lambda: f"{cell_outputs(page)}\n{page_log(page)}")
    text = " ".join(cell_outputs(page)[1].split())
    assert RERUN_YOURSELF in text, text
    assert not any("BELOW" in out for out in cell_outputs(page)), cell_outputs(page)
    assert rerun_pid(page) != pid1


def test_notebook_closed_while_the_server_is_slow_restarts_nothing(notebook_page):  # wave 14
    """The user closes the running notebook's tab before davos's last check is answered: no dialog, and neither its
    kernel nor the kernel of the notebook that is then the current one is restarted."""
    page = notebook_page("lab", [c0, c1, c2], name="a.ipynb")
    open_notebook(page, "b.ipynb", ["import os; print('PID', os.getpid())"])
    run_cell(page, 0, notebook="b.ipynb")
    b_pid = wait_output(page, 0, "PID ", notebook="b.ipynb")
    tab = page.locator(".lm-TabBar-tab", has_text="a.ipynb").first
    tab.click()
    held = hold_requests(page, KERNEL_STATE)
    start_conflict(page, notebook="a.ipynb")
    wait_held(page, held, 1)
    held[0].continue_()
    wait_held(page, held, 2)
    tab.locator(".lm-TabBar-tabCloseIcon").click()
    dialog = page.locator(".jp-Dialog").first  # "Save your work": discard the changes
    dialog.wait_for(state="visible", timeout=10_000)
    dialog.locator("button", has_text="Discard").first.click()
    wait_for(lambda: page.locator(".jp-NotebookPanel").count() == 1, 30, message=lambda: page_log(page))
    held[1].continue_()
    wait_for(lambda: logged(page, "log: davos: not restarting the kernel (its notebook was closed)"), 30,
             message=lambda: page_log(page))
    assert_no_dialog(page, 5)
    assert restart_requests(page) == [], page_log(page)
    assert rerun_pid(page, "b.ipynb") == b_pid


@pytest.mark.parametrize("app", ["lab", "notebook"])
def test_lost_restart_answer_does_not_restart_again_without_a_dialog(notebook_page, app):  # wave 14
    """The user accepts the dialog and the server restarts the kernel, but the connection drops before its answer
    reaches the page. The kernel is not restarted a second time, through the REST API and without asking. (JupyterLab
    logs the error itself and its command doesn't fail; if it did, davos's JavaScript wouldn't use the REST API.)"""
    page = notebook_page(app, [c0, c1, c2])
    start_conflict(page)
    held = hold_requests(page, KERNEL_RESTART)
    accept_restart_dialog(page, timeout=30)
    wait_held(page, held, 1)
    assert held[0].fetch().status == 200  # the real server restarted the kernel ...
    held[0].abort("connectionreset")  # ... and the page never hears of it
    page.wait_for_timeout(8000)
    assert len(held) == 1, page_log(page)
    assert_no_dialog(page, 1)


def test_classic_rerun_follows_cells_added_during_the_restart(notebook_page):  # wave 14
    """A cell is added above the running one while the classic Notebook's restart request is on its way: the cells up
    to the running one are rerun (before, as many cells as were there when the restart was asked for)."""
    page = notebook_page("nbclassic", [c0, c1, c2])
    pid1 = start_conflict(page)
    held = hold_requests(page, KERNEL_RESTART)
    wait_held(page, held, 1)
    page.locator("#notebook-container > .cell").nth(0).locator(".input_prompt").click()
    page.keyboard.press("a")  # "insert cell above"
    wait_for(lambda: len(prompts(page)) == 4, 10, message=lambda: str(prompts(page)))
    held[0].continue_()
    wait_for(lambda: "TC 2.3.0" in cell_outputs(page)[2], 180,
             message=lambda: f"{prompts(page)} {cell_outputs(page)}\n{page_log(page)}")
    outs = cell_outputs(page)
    assert outs[1].startswith("PID ") and outs[1] != pid1, (pid1, outs)
    assert "C2 RAN" not in outs[3], outs


@pytest.mark.parametrize("app", ["nbclassic", "lab", "notebook"])
def test_second_request_of_a_restarted_kernel_does_nothing(notebook_page, tmp_path, app):  # wave 14
    """A cell catches the error around two conflicts. The first request is on its way (slow server) when the wait is
    interrupted; the cell goes on to the second conflict, which makes a second request. The first one restarts the
    kernel; the second is acted on only when the restarted kernel is busy with the rerun. It was made by the process
    that has been restarted, so it does nothing: one restart, and no second dialog. (Without a slow server, Jupyter
    Server can also replay the second request after the restart: seen under load in the classic Notebook, where it
    restarted the kernel again.)"""
    uv = shutil.which("uv")
    if uv is None:
        require_or_skip("uv", "the parent copies are installed with `uv pip install --target`")
    parent = tmp_path / "parent"
    subprocess.run([uv, "pip", "install", "--quiet", "--target", str(parent), "termcolor==2.4.0", "tabulate==0.9.0"],
                   check=True, capture_output=True, text=True)
    pythonpath = os.pathsep.join(p for p in (str(parent), os.environ.get("PYTHONPATH", "")) if p)
    hold = tmp_path / "hold-busy"  # the rerun's second cell runs until the test removes it
    slow_import = ("import os, time, termcolor, tabulate\nprint('IMPORTED', termcolor.__file__)\n"
                   f"while os.path.exists({str(hold)!r}):\n    time.sleep(0.2)")
    page = notebook_page(app, [c0, slow_import, CATCH_BOTH, c2], env={"PYTHONPATH": pythonpath})
    run_cell(page, 0)
    pid1 = wait_output(page, 0, "PID ")
    run_cell(page, 1)
    wait_output(page, 1, str(parent))
    held = hold_requests(page, KERNEL_STATE)
    run_cell(page, 2, wait=False)
    wait_held(page, held, 1)
    held[0].continue_()
    wait_held(page, held, 2)  # the first request's last check
    kid = kernel_id(page)
    _api(info(page).server, "POST", f"api/kernels/{kid}/interrupt")  # the Stop button
    wait_held(page, held, 3)  # the second request's first check
    hold.touch()
    try:
        held[1].continue_()
        if app != "nbclassic":
            assert "nb.ipynb" in accept_restart_dialog(page, timeout=30)
        wait_for(lambda: cell_outputs(page)[0].startswith("PID ") and cell_outputs(page)[0] != pid1, 120,
                 message=lambda: f"{prompts(page)} {cell_outputs(page)}\n{page_log(page)}")
        wait_for(lambda: _kernel_busy(page), 30, message=lambda: page_log(page))
        held[2].continue_()
        page.wait_for_timeout(3000)
        for route in held[3:]:  # (before the fix, the second request went on to its last check)
            route.continue_()
        assert_no_dialog(page, 5)
        assert restart_requests(page) == [f"POST /api/kernels/{kid}/restart 200"], page_log(page)
        assert logged(page, "log: davos: not restarting the kernel (its restart was already asked for"), page_log(page)
    finally:
        hold.unlink(missing_ok=True)
    wait_for(lambda: cell_outputs(page)[2].count(LOOP_START) == 2, 60,
             message=lambda: f"{prompts(page)} {cell_outputs(page)}\n{page_log(page)}")


@pytest.mark.parametrize("app", ["lab", "notebook"])
def test_cell_with_collapsed_code_is_rerun_and_stays_collapsed(notebook_page, app):  # review 15, M1
    """The running cell's code is collapsed (View > Collapse Selected Code), as setup cells often are: the dialog, the
    restart and the rerun up to the cell, and its code is still collapsed."""
    page = notebook_page(app, [c0, c1, c2])
    run_cell(page, 0)
    run_cell(page, 1)
    wait_output(page, 1, "TC 2.4.0")
    pid1 = wait_output(page, 0, "PID ")
    edit_cell(page, 1, c1_new)
    select_cell(page, 1)
    cell = page.locator(".jp-Notebook .jp-Cell").nth(1)
    page.locator(".lm-MenuBar-itemLabel", has_text=re.compile("^View$")).first.click()
    page.locator(".lm-Menu-itemLabel", has_text=re.compile("^Collapse Selected Code$")).first.click()
    wait_for(lambda: cell.locator(".jp-InputPlaceholder").count() == 1, 10, message=lambda: page_log(page))
    page.keyboard.press("Shift+Enter")
    assert "nb.ipynb" in accept_restart_dialog(page, timeout=60)
    assert_restarted_and_reran(page, pid1)
    assert cell.locator(".jp-InputPlaceholder").count() == 1 and cell.locator(".cm-content:visible").count() == 0
    assert_no_dialog(page, 3)


@pytest.mark.parametrize("failure", ["connection", "HTTP 500"])
def test_failed_rest_restart_can_be_asked_for_again(notebook_page, failure):  # review 15, M2
    """The REST restart fails, without an answer or with an error. The kernel gives up waiting; the user runs the cell
    again, and the same kernel process's new request restarts it."""
    page = notebook_page("lab", [c0 + "\ndavos.restart_timeout = 15", c1, c2], test_options={"skipRegistry": True})
    failed: list = []

    def fail(route):
        failed.append(route)
        if failure == "connection":
            route.abort("connectionrefused")
        else:
            route.fulfill(status=500)

    page.route(KERNEL_RESTART, fail)
    pid1 = start_conflict(page)
    wait_for(lambda: "was not restarted within 15 s" in cell_outputs(page)[1], 90,
             message=lambda: f"{cell_outputs(page)}\n{page_log(page)}")
    assert len(failed) == 1 and logged(page, "warning: davos: restarting the kernel failed ("), page_log(page)
    page.unroute(KERNEL_RESTART)
    kid = kernel_id(page)
    run_cell(page, 1, wait=False)
    wait_for(lambda: f"POST /api/kernels/{kid}/restart 200" in restart_requests(page), 60, message=lambda: page_log(page))
    wait_kernel_reaches_page(page)
    assert rerun_pid(page) != pid1


def test_rest_restart_whose_answer_is_lost_is_not_repeated(notebook_page, tmp_path):  # wave 15
    """The server gets davos's REST restart, but the page never gets the answer. The interrupted cell caught the error
    and went on to a second conflict, whose request the page acts on only when the restarted kernel is busy with a
    cell the user ran: it does nothing, and that cell is not interrupted."""
    uv = shutil.which("uv")
    if uv is None:
        require_or_skip("uv", "the parent copies are installed with `uv pip install --target`")
    parent = tmp_path / "parent"
    subprocess.run([uv, "pip", "install", "--quiet", "--target", str(parent), "termcolor==2.4.0", "tabulate==0.9.0"],
                   check=True, capture_output=True, text=True)
    pythonpath = os.pathsep.join(p for p in (str(parent), os.environ.get("PYTHONPATH", "")) if p)
    hold = tmp_path / "hold-busy"
    hold.touch()
    busy = (f"import os, time\nprint('BUSY')\nwhile os.path.exists({str(hold)!r}):\n    time.sleep(0.2)\n"
            "print('NOT INTERRUPTED')")
    page = notebook_page("lab", [c0, "import termcolor, tabulate\nprint('IMPORTED')", CATCH_BOTH, busy],
                         env={"PYTHONPATH": pythonpath}, test_options={"skipRegistry": True})
    try:
        run_cell(page, 0)
        run_cell(page, 1)
        states, restarts = hold_requests(page, KERNEL_STATE), hold_requests(page, KERNEL_RESTART)
        run_cell(page, 2, wait=False)
        for n in (1, 2):
            wait_held(page, states, n)
            states[n - 1].continue_()
        wait_held(page, restarts, 1)
        kid = kernel_id(page)
        _api(info(page).server, "POST", f"api/kernels/{kid}/interrupt")  # (a restart does this first too)
        wait_held(page, states, 3)  # the second request's first check
        assert restarts[0].fetch().status == 200  # the real server restarted the kernel ...
        restarts[0].abort("connectionreset")  # ... and the page never hears of it
        wait_for(lambda: logged(page, "warning: davos: restarting the kernel failed ("), 30, message=lambda: page_log(page))
        wait_kernel_reaches_page(page)
        wait_server_hears_kernel(page, 0)
        run_cell(page, 3, wait=False)
        wait_output(page, 3, "BUSY")
        wait_for(lambda: _kernel_busy(page), 30, message=lambda: page_log(page))
        states[2].continue_()
        wait_for(lambda: logged(page, "log: davos: not restarting the kernel (its restart was already asked for")
                 or len(states) > 3, 30, message=lambda: page_log(page))
        for route in states[3:]:  # (without the protection, the second request goes on to its last check)
            route.continue_()
        page.wait_for_timeout(3000)
        assert len(restarts) == 1, page_log(page)
    finally:
        hold.unlink(missing_ok=True)
    wait_output(page, 3, "NOT INTERRUPTED")


def smuggle_in_console(page, source: str) -> None:
    prompt = page.locator(".jp-CodeConsole-promptCell .cm-content").first
    prompt.wait_for(state="visible", timeout=60_000)
    wait_for(lambda: page.locator(".jp-CodeConsole-banner").count() == 1, 60, message=lambda: page_log(page))
    # the status bar shows the current tab's kernel; a new console's is idle a moment after its banner is there
    wait_for(lambda: page.locator("#jp-main-statusbar")
             .filter(has_text=re.compile("Idle")).count(), 60, message=lambda: page_log(page))
    prompt.click()
    page.keyboard.insert_text(source)
    page.keyboard.press("Shift+Enter")


def kernel_name_in_panels(page) -> int:
    """How many notebooks show their kernel's name in their own toolbar (JupyterLab moves it to a popup of the page when
    the notebook is narrow)."""
    return page.locator(".jp-NotebookPanel .jp-Toolbar-kernelName").count()


def wait_toolbars_settled(page) -> None:
    """Wait until the notebooks' toolbars have not changed for a second. JupyterLab 4.3 and 4.4.0 lay out a toolbar in
    steps, up to 0.5 s after a change of its width; another change in between can leave an item in the toolbar for
    which there is no room, until the next one."""
    toolbars = "() => Array.from(document.querySelectorAll('.jp-NotebookPanel-toolbar')).map(t => t.innerHTML).join('\\n')"
    last, since = page.evaluate(toolbars), time.monotonic()

    def settled() -> bool:
        nonlocal last, since
        now = page.evaluate(toolbars)
        if now != last:
            last, since = now, time.monotonic()
        return time.monotonic() - since > 1
    wait_for(settled, 30, interval=0.05)


@pytest.mark.parametrize("width", [1400, 900])
def test_conflict_in_a_console_reruns_no_notebook_cell(notebook_page, width):  # wave 15; review 17, F3
    """The conflict is in a code console attached to the notebook's kernel: JupyterLab's dialog and the restart, but the
    notebook's cells (up to whichever is selected) are not run. The same in a narrow window (before the fix: no dialog,
    a restart through the REST API)."""
    page = notebook_page("lab", [c0, c1, c2])
    page.set_viewport_size({"width": width, "height": 1000})
    wait_for(lambda: kernel_name_in_panels(page) == (width == 1400), 10, message=lambda: str(kernel_name_in_panels(page)))
    run_cell(page, 0)
    run_cell(page, 1)
    wait_output(page, 1, "TC 2.4.0")
    pid1 = wait_output(page, 0, "PID ")
    select_cell(page, 2)
    page.locator(".jp-Notebook .jp-Cell").nth(2).click(button="right")
    page.locator(".lm-Menu-itemLabel", has_text="New Console for Notebook").first.click()
    smuggle_in_console(page, c1_new)
    assert "Restart" in accept_restart_dialog(page, timeout=60)
    wait_for(lambda: restart_requests(page), 30, message=lambda: page_log(page))
    kid = kernel_id(page)
    wait_kernel_reaches_page(page)
    page.wait_for_timeout(5000)
    assert restart_requests(page) == [f"POST /api/kernels/{kid}/restart 200"], page_log(page)
    outs = cell_outputs(page)
    assert outs[0] == pid1 and "TC 2.4.0" in outs[1] and outs[2] == "", outs
    assert RERUN_YOURSELF in " ".join((page.locator(".jp-CodeConsole-content").inner_text()).split())
    assert rerun_pid(page) != pid1


@pytest.mark.parametrize("own_kernel", [False, True])
def test_conflict_in_a_console_next_to_narrow_notebooks(notebook_page, own_kernel):  # review 17, F3
    """Two notebooks side by side, both too narrow to show their kernel's name, and a conflict in a code console. If it
    is attached to a.ipynb's kernel, JupyterLab's dialog asks about a.ipynb, and only that kernel is restarted. If the
    console has a kernel of its own, no notebook uses it: that kernel is restarted, through the REST API, and no
    notebook's is."""
    page = notebook_page("lab", [c0, c1], name="a.ipynb")
    open_notebook(page, "b.ipynb", ["import os; print('PID', os.getpid())"])
    move_tab_to_the_right(page, "b.ipynb")
    wait_toolbars_settled(page)
    page.set_viewport_size({"width": 1280, "height": 1000})
    wait_for(lambda: kernel_name_in_panels(page) == 0, 10, message=lambda: str(kernel_name_in_panels(page)))
    run_cell(page, 0, notebook="b.ipynb")
    b_pid = wait_output(page, 0, "PID ", notebook="b.ipynb")
    page.locator(".lm-TabBar-tab", has_text="a.ipynb").first.click()
    run_cell(page, 0, notebook="a.ipynb")
    run_cell(page, 1, notebook="a.ipynb")
    wait_output(page, 1, "TC 2.4.0", notebook="a.ipynb")
    a_pid = wait_output(page, 0, "PID ", notebook="a.ipynb")
    server = info(page).server
    kernels = {k["id"] for k in _api(server, "GET", "api/kernels")}
    if own_kernel:
        page.locator(".lm-MenuBar-itemLabel", has_text=re.compile("^File$")).first.click()
        page.locator(".lm-Menu-itemLabel", has_text=re.compile("^New$")).first.click()
        page.locator(".lm-Menu-itemLabel", has_text=re.compile("^Console$")).first.click()
        dialog = page.locator(".jp-Dialog").first  # "Select Kernel": the default one
        dialog.wait_for(state="visible", timeout=30_000)
        dialog.locator(".jp-mod-accept").first.click()
        dialog.wait_for(state="detached", timeout=10_000)
        smuggle_in_console(page, "import davos; davos.auto_rerun = True")
        # davos is active once its note about this kernel's Project is there
        wait_for(lambda: "shared project" in page.locator(".jp-CodeConsole-content").inner_text(), 60,
                 message=lambda: page_log(page))
        smuggle_in_console(page, c1)
        wait_for(lambda: "TC 2.4.0" in page.locator(".jp-CodeConsole-content").inner_text(), 180,
                 message=lambda: page_log(page))
    else:
        _cell(page, 1, "a.ipynb").click(button="right")
        page.locator(".lm-Menu-itemLabel", has_text="New Console for Notebook").first.click()
        page.locator(".jp-CodeConsole").first.wait_for(state="visible", timeout=60_000)
    assert kernel_name_in_panels(page) == 0  # precondition
    smuggle_in_console(page, c1_new)
    if own_kernel:
        wait_for(lambda: restart_requests(page), 120, message=lambda: page_log(page))
        assert_no_dialog(page, 5)
        (kid,) = {k["id"] for k in _api(server, "GET", "api/kernels")} - kernels
    else:
        assert "a.ipynb" in accept_restart_dialog(page, timeout=60)
        wait_for(lambda: restart_requests(page), 30, message=lambda: page_log(page))
        kid = kernel_id(page, "a.ipynb")
        wait_kernel_reaches_page(page, "a.ipynb")
    page.wait_for_timeout(3000)
    assert restart_requests(page) == [f"POST /api/kernels/{kid}/restart 200"], page_log(page)
    assert rerun_pid(page, "b.ipynb") == b_pid
    page.locator(".lm-TabBar-tab", has_text="a.ipynb").first.click()
    assert (rerun_pid(page, "a.ipynb") == a_pid) is own_kernel


@pytest.mark.parametrize("first", [0, 1])
def test_view_of_only_the_output_leaves_the_request_to_the_cell(notebook_page, first):  # wave 15
    """JupyterLab's "Create New View for Cell Output" runs the output's JavaScript too, in a tab without the cell.
    Whichever of the two hears from the server first, the cell's own output makes the request: the cells are rerun."""
    page = notebook_page("lab", [c0, c1, c2])
    run_cell(page, 0)
    run_cell(page, 1)
    wait_output(page, 1, "TC 2.4.0")
    pid1 = wait_output(page, 0, "PID ")
    page.locator(".jp-Notebook .jp-Cell").nth(1).locator(".jp-OutputArea-output").first.click(button="right")
    page.locator(".lm-Menu-itemLabel", has_text="Create New View for Cell Output").first.click()
    page.locator(".jp-LinkedOutputView").first.wait_for(state="attached", timeout=30_000)
    edit_cell(page, 1, c1_new)
    states = hold_requests(page, KERNEL_STATE)
    run_cell(page, 1, wait=False)
    wait_held(page, states, 2)
    states[first].continue_()
    page.wait_for_timeout(250)
    states[1 - first].continue_()
    wait_held(page, states, 3)
    states[2].continue_()
    assert "nb.ipynb" in accept_restart_dialog(page, timeout=30)
    assert_restarted_and_reran(page, pid1)
    assert logged(page, ALREADY_HANDLED), page_log(page)
    assert_no_dialog(page, 3)
    kid = kernel_id(page)
    assert restart_requests(page) == [f"POST /api/kernels/{kid}/restart 200"], page_log(page)


def test_conflict_without_auto_rerun_keeps_kernel(notebook_page):
    page = notebook_page("lab", [c0.replace("davos.auto_rerun = True", "davos.auto_rerun = False"), c1, c2])
    pid1 = start_conflict(page)
    wait_for(lambda: "Restart the kernel" in cell_outputs(page)[1], 60, message=lambda: str(cell_outputs(page)))
    assert_no_dialog(page, 10)
    assert restart_requests(page) == [], page_log(page)
    assert rerun_pid(page) == pid1
