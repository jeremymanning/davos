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

from engine.helpers import require_or_skip

from .conftest import (
    accept_restart_dialog,
    assert_no_dialog,
    cell_outputs,
    edit_cell,
    kernel_id,
    open_notebook,
    page_log,
    prompts,
    reject_restart_dialog,
    restart_requests,
    run_cell,
    save,
    select_cell,
    wait_for,
    wait_idle,
)

c0 = "import os, davos\ndavos.auto_rerun = True\nprint('PID', os.getpid())"
c1 = "smuggle termcolor  # pip: termcolor==2.4.0\nimport importlib.metadata as m\nprint('TC', m.version('termcolor'))"
c2 = "print('C2 RAN')"
c1_new = c1.replace("2.4.0", "2.3.0")
# what auto_restart_rerun writes before its JavaScript (davos/implementations/jupyter.py)
RERUN_YOURSELF = "If the kernel restarts but the cells don't run again, run them yourself."


def start_conflict(page, key: str = "Shift+Enter", notebook=None) -> str:
    """Run c0 and c1 (termcolor 2.4.0), then edit c1 to 2.3.0 and start it; return c0's output (the PID line)."""
    run_cell(page, 0, key, notebook=notebook)
    run_cell(page, 1, key, notebook=notebook)
    assert "TC 2.4.0" in cell_outputs(page, notebook)[1], cell_outputs(page, notebook)
    pid = cell_outputs(page, notebook)[0]
    assert pid.startswith("PID "), pid
    edit_cell(page, 1, c1_new, notebook=notebook)
    run_cell(page, 1, key, wait=False, notebook=notebook)
    return pid


def assert_restarted_and_reran(page, pid1: str, notebook=None) -> None:
    wait_for(lambda: "TC 2.3.0" in cell_outputs(page, notebook)[1], 180,
             message=lambda: f"{prompts(page, notebook)} {cell_outputs(page, notebook)}\n{page_log(page)}")
    outs = cell_outputs(page, notebook)
    assert outs[0].startswith("PID ") and outs[0] != pid1, (pid1, outs)
    assert "C2 RAN" not in outs[2], outs


def rerun_pid(page, notebook=None) -> str:
    """Run c0 again; its PID line (the kernel now running)."""
    run_cell(page, 0, notebook=notebook)
    return cell_outputs(page, notebook)[0]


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
    b_pid = cell_outputs(page, "b.ipynb")[0]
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
    wait_idle(page)
    time.sleep(3)
    outs = cell_outputs(page)
    assert outs[0] == pid1 and "C2 RAN" not in outs[2], outs  # nothing reran by itself
    pid2 = rerun_pid(page)
    assert pid2 != pid1  # the kernel was restarted
    saved = save(page, contains=RERUN_YOURSELF)
    assert RERUN_YOURSELF in json.dumps(saved["cells"][1]["outputs"])
    # reload: the saved output must not restart the kernel again
    page.reload()
    page.wait_for_selector(".jp-Notebook .jp-Cell", timeout=120_000)
    wait_idle(page)
    assert_no_dialog(page, 10)
    assert restart_requests(page) == [f"POST /jh/user/api/kernels/{kid}/restart 200"], page_log(page)
    assert rerun_pid(page) == pid2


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
    pid2 = cell_outputs(page)[0]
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
    t = time.monotonic()
    wait_for(lambda: "Restart the kernel, then run the cells again." in cell_outputs(page)[1], 60,
             message=lambda: str(cell_outputs(page)))
    wait_for(lambda: re.search(r"\[\d+\]", prompts(page)[1]), 30, message=lambda: str(prompts(page)))
    assert time.monotonic() - t < 20  # nothing waited for the button
    button = page.locator("#notebook-container > .cell").nth(1).locator("button.davos.prompt-button")
    assert button.inner_text() == "Restart Kernel and Rerun Cells"
    button.click()
    assert_no_dialog(page, 3)
    assert_restarted_and_reran(page, pid1)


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
    pid1 = cell_outputs(page)[0]
    run_cell(page, 1)
    assert str(parent) in cell_outputs(page)[1], cell_outputs(page)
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
