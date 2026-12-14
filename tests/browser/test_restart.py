"""davos's kernel restart in real front-ends: JupyterLab, Notebook 7, the classic Notebook (D4).

Real Jupyter servers, a real Chromium (Playwright), real kernels, real
installs of termcolor 2.4.0 / 2.3.0 into the notebook's Project. The
conflict: termcolor 2.4.0 is imported, then the cell is edited to smuggle
2.3.0 and run again. With `davos.auto_rerun`, JupyterLab / Notebook 7 show
their "Restart Kernel?" dialog (davos's JavaScript runs the notebook's
`restart-and-run-to-selected` command); after Restart the cells up to the
running one run again in a new kernel (new PID) and the cell below doesn't.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time

import pytest

from davos.implementations.jupyter import _REQUEST_MARGIN
from engine.helpers import require_or_skip

from .conftest import (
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
    notebook can't be made the current one (JupyterLab < 4.1 would restart the current one): the JS restarts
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
    """Cancel in the dialog: no restart (no REST fallback either); after restart_timeout the error says so."""
    page = notebook_page("lab", [c0.replace("davos.auto_rerun = True", "davos.auto_rerun = True; davos.restart_timeout = 8"), c1, c2])
    pid1 = start_conflict(page)
    reject_restart_dialog(page, timeout=30)
    wait_for(lambda: "was not restarted within 8 s" in cell_outputs(page)[1], 60,
             message=lambda: f"{cell_outputs(page)}\n{page_log(page)}")
    assert "ImportedPackageConflictError" in cell_outputs(page)[1]
    assert restart_requests(page) == [], page_log(page)
    assert_no_dialog(page, 3)
    assert rerun_pid(page) == pid1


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
    # shown once termcolor 2.3.0 is installed (a cold download on CI) and the conflict is found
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


def test_conflict_without_auto_rerun_keeps_kernel(notebook_page):
    page = notebook_page("lab", [c0.replace("davos.auto_rerun = True", "davos.auto_rerun = False"), c1, c2])
    pid1 = start_conflict(page)
    wait_for(lambda: "Restart the kernel" in cell_outputs(page)[1], 60, message=lambda: str(cell_outputs(page)))
    assert_no_dialog(page, 10)
    assert restart_requests(page) == [], page_log(page)
    assert rerun_pid(page) == pid1
