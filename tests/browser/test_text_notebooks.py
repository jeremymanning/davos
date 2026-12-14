"""Text notebooks (Jupytext) in real JupyterLab: davos finds a text notebook renamed before `import davos` (review 9, A1).

A real JupyterLab server with Jupytext (its server extension and its
JupyterLab extension), opened in a real Chromium (Playwright). The user
makes a new text notebook from the Launcher's Jupytext card ("Python -
Percent Format"): JupyterLab creates `Untitled.py` and opens it as a
notebook with a kernel at once. JupyterLab sets a session's type from the
file's extension, whatever opens the file: "notebook" only for a `.ipynb`
file, so a text notebook's session has type "file" (`@jupyterlab/docregistry`
`Context`). The user renames the notebook in the file browser, then runs
`import davos`: `JPY_SESSION_NAME` still names `Untitled.py`, and only the
server's session knows the notebook's new path.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from engine.helpers import _api, require_or_skip

from .conftest import edit_cell, info, page_log, run_cell, session_requests, wait_for, wait_output

# the Launcher card Jupytext adds for a new py:percent notebook (jupyterlab-jupytext)
PERCENT_CARD = '.jp-LauncherCard[title="Create a new Python Text Notebook with Percent Format"]'
# the notebook's first cell: import davos (as a user's first cell does), recording every warning
IMPORT_CELL = """\
import json, os, warnings
with warnings.catch_warnings(record=True) as _rec:
    warnings.simplefilter('always')
    import davos
print('RESULT', json.dumps({'jpy': os.environ.get('JPY_SESSION_NAME'), 'project': davos.config.project.name,
                            'warnings': [str(w.message) for w in _rec]}))
"""
# what davos prints in a kernel it takes for a console's
CONSOLE_LINE = "davos: this kernel has no notebook"


def _require_jupytext() -> None:
    if importlib.util.find_spec("jupytext") is None:
        require_or_skip("jupytext", "Jupytext is not importable (pip install '.[notebook-tests]')")


def _sessions(page) -> list[tuple[str, str, str]]:
    """The server's sessions as (path, name, type)."""
    return sorted((s["path"], s["name"], s["type"]) for s in _api(info(page).server, "GET", "api/sessions"))


def _kernel_idle(page, path: str) -> bool:
    return any(s["path"] == path and s["kernel"]["execution_state"] == "idle"
               for s in _api(info(page).server, "GET", "api/sessions"))


def _panel_ready(page, name: str) -> bool:
    """Whether a notebook panel whose tab is `name` shows its kernel idle."""
    return bool(page.evaluate(
        """(name) => {
            for (const tab of document.querySelectorAll('.lm-TabBar-tab')) {
                const label = tab.querySelector('.lm-TabBar-tabLabel');
                const panel = document.getElementById(tab.getAttribute('data-id') || '');
                if (label && label.textContent.trim() === name && panel && panel.classList.contains('jp-NotebookPanel')
                    && panel.querySelector('.jp-Notebook .jp-Cell')
                    && panel.querySelector('.jp-Notebook-ExecutionIndicator[data-status="idle"]')) return true;
            }
            return false;
        }""",
        name,
    ))


def new_text_notebook(page) -> None:
    """Launcher → Jupytext → "Python - Percent Format"; wait until `Untitled.py` is open as a notebook, kernel idle."""
    page.locator(PERCENT_CARD).first.click()
    wait_for(lambda: _kernel_idle(page, "Untitled.py"), 120, message=lambda: f"{_sessions(page)}\n{page_log(page)}")
    wait_for(lambda: _panel_ready(page, "Untitled.py"), 120, message=lambda: page_log(page))


def rename_in_file_browser(page, old: str, new: str) -> None:
    """Rename `old` in JupyterLab's file browser (select it, F2, type the new name, Enter), as a user does.

    JupyterLab then moves the open notebook's session to the new path and name itself.
    """
    page.locator(".jp-DirListing-itemText", has_text=old).first.click()
    page.keyboard.press("F2")
    editor = page.locator(".jp-DirListing-editor")
    editor.wait_for(timeout=10_000)
    editor.fill(new)
    page.keyboard.press("Enter")
    wait_for(lambda: (new, new) in [(path, name) for path, name, _ in _sessions(page)], 30,
             message=lambda: f"{_sessions(page)}\n{page_log(page)}")


def run_import(page, notebook: str) -> tuple[dict[str, object], str]:
    """Show `notebook`'s tab, put IMPORT_CELL in its first cell and run it; return its RESULT and the cell's output."""
    page.locator(".lm-DockPanel-tabBar .lm-TabBar-tab", has_text=notebook).first.click()
    edit_cell(page, 0, IMPORT_CELL, notebook=notebook)
    run_cell(page, 0, notebook=notebook)
    out = wait_output(page, 0, "RESULT ", notebook=notebook, timeout=120)
    result, _ = json.JSONDecoder().raw_decode(out[out.index("RESULT ") + len("RESULT "):])
    assert isinstance(result, dict), out
    return result, out


@pytest.mark.parametrize("another_untitled", [False, True], ids=["renamed", "renamed-then-new-untitled"])
def test_text_notebook_renamed_before_import_davos(notebook_page, another_untitled):
    """A1: a new text notebook (`Untitled.py`, from Jupytext's Launcher card) is renamed to `model.py` in the file
    browser before its first cell runs `import davos`. Its Project is `model.py`'s, with no warning and no console
    line. With `another_untitled`, the user makes a new text notebook again before that import (a new `Untitled.py`,
    open with its own kernel): each notebook gets its own Project."""
    _require_jupytext()
    page = notebook_page("lab", [], name=None)
    root: Path = info(page).root
    new_text_notebook(page)
    # the premise: the front-end opens a text notebook's session with type "file"
    posts = [body for method, body in session_requests(page) if method == "POST"]
    assert [(body["type"], body["name"]) for body in posts] == [("file", "Untitled.py")], posts
    rename_in_file_browser(page, "Untitled.py", "model.py")
    assert _sessions(page) == [("model.py", "model.py", "file")]
    other = None
    if another_untitled:
        page.locator(".jp-FileBrowser [data-command='launcher:create']").first.click()
        new_text_notebook(page)
        assert _sessions(page) == [("Untitled.py", "Untitled.py", "file"), ("model.py", "model.py", "file")]
        other, other_out = run_import(page, "Untitled.py")
    res, out = run_import(page, "model.py")
    assert Path(str(res["jpy"])).name == "Untitled.py", res  # the rename doesn't change it
    assert res["project"] == str((root / "model.py").resolve()), out
    assert res["warnings"] == [], out
    assert CONSOLE_LINE not in out, out
    if another_untitled:
        assert other is not None
        assert other["project"] == str((root / "Untitled.py").resolve()), other_out
        assert other["warnings"] == [], other_out
        assert CONSOLE_LINE not in other_out, other_out
