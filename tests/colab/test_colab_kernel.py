"""
davos in a Colab-like kernel (spec §5.4, §6; Review Focus 5).

The kernel is the `colab` kernelspec written by `install_kernel.py`: an
environment pinned to Colab's published pip freeze (`make_pins.py`)
running `google.colab._kernel.Kernel`, as hosted Colab does. Hosted
Colab itself is Task 12.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from urllib.parse import quote
from pathlib import Path
from typing import Any

import pytest
from jupyter_client.kernelspec import find_kernel_specs

from davos.core.notebook_path import LOOKUP_BUDGET
from engine.helpers import IDE_ENV_VARS, Kernel, _api, _run_cells, _started_kernel, open_session, require_or_skip, run_in_kernel, run_in_session_kernel, start_jupyter_server
from engine.test_engine import _local_project
from engine.test_notebook_path import _TricklingServer


HERE = Path(__file__).resolve().parent
KERNEL = "colab"
COLAB_MIME = "application/vnd.colab-display-data+json"
# Colab's restart note (O2): rerunning the cells in the same order would import the package again before the smuggle
COLAB_NOTE_START = "Restart the session (Runtime > Restart session), then "


def colab_restart_note(dist: str) -> str:
    """The note of a conflict with `dist`, which code imported after davos was imported (not Colab's kernel)."""
    return f"{COLAB_NOTE_START}run this smuggle before any code that imports {dist}."


# the note in a plain Jupyter kernel (the python3 variants of the tests below)
JUPYTER_RESTART_NOTE = "Restart the kernel, then run this smuggle before any code that imports termcolor."
_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def _colab_spec_dir() -> Path:
    """The `colab` kernelspec's directory; skips (or fails, if required) when it isn't installed."""
    spec = find_kernel_specs().get(KERNEL)
    if spec is None:
        require_or_skip(
            "colab-kernel",
            "no 'colab' kernelspec (tests/colab/install_kernel.py): the Colab-like kernel tests need it",
        )
    return Path(spec)


def _kernel_env(tmp_path: Path) -> dict[str, str]:
    """This process's environment for the kernel, without `JPY_SESSION_NAME` (Colab's CLI sessions don't set it; browser Colab does, and davos ignores it in Colab)."""
    env = {k: v for k, v in os.environ.items() if k != "JPY_SESSION_NAME"}
    runtime = tmp_path / "rt"
    runtime.mkdir()
    # F9: an empty runtime dir: no Jupyter server to ask
    env |= {"DAVOS_HOME": str(tmp_path), "JUPYTER_RUNTIME_DIR": str(runtime)}
    return env


def test_colab_import_is_fast_with_one_warning(tmp_path):  # Review Focus 5
    _colab_spec_dir()
    out = run_in_kernel(
        "import time, warnings\nwarnings.simplefilter('always')\n"
        "with warnings.catch_warnings(record=True) as w:\n    t = time.monotonic(); import davos; dt = time.monotonic() - t\n"
        "print(davos.config.environment, davos.config.project.name, round(dt, 2),"
        " sum('notebook path' in str(x.message) for x in w))",
        env=_kernel_env(tmp_path),
        kernel_name=KERNEL,
    )
    env_name, project, dt, warns = out.split()
    assert (env_name, project, warns) == ("Colaboratory", "davos-fallback", "1") and float(dt) < 3.0, out


def test_colab_name_from_server_session(tmp_path):
    spec_dir = _colab_spec_dir()
    env = {"DAVOS_HOME": str(tmp_path / "home"), "JUPYTER_PATH": str(spec_dir.parents[1])}
    with start_jupyter_server("server", tmp_path / "root", env) as s:
        # Colab notebooks aren't files on the VM: no file is created
        kernel_id = open_session(s, "Untitled0.ipynb", kernel_name=KERNEL)
        out = run_in_session_kernel(
            s,
            kernel_id,
            # jupyter_server sets JPY_SESSION_NAME for this kernel (as browser Colab does); davos ignores it in Colab (G7)
            "import time\n"
            "t = time.monotonic()\nimport davos\ndt = time.monotonic() - t\n"
            "print(davos.config.environment, '|', davos.config.project.name, '|', round(dt, 2))",
        )
    env_name, project, dt = (part.strip() for part in out.split("|"))
    # Colab names Projects by notebook name
    assert (env_name, project) == ("Colaboratory", "Untitled0.ipynb"), out
    assert float(dt) < 3.0, out


def test_colab_name_with_space_from_server_session(tmp_path):
    """G6: Colab URL-quotes the session's notebook name (check 1b: 'davos%20manual%20check%20100%25.ipynb'
    for "davos manual check 100%.ipynb"); davos unquotes it, as commit 53f8379 (2023) did.
    davos ignores JPY_SESSION_NAME in Colab (G7)."""
    spec_dir = _colab_spec_dir()
    env = {"DAVOS_HOME": str(tmp_path / "home"), "JUPYTER_PATH": str(spec_dir.parents[1])}
    with start_jupyter_server("server", tmp_path / "root", env) as s:
        kernel_id = open_session(s, "my%20notebook%20100%25.ipynb", kernel_name=KERNEL)
        out = run_in_session_kernel(
            s,
            kernel_id,
            "import json\nimport davos\n"
            "from davos.core.notebook_path import colab_notebook_name\n"
            "print(json.dumps([davos.config.project.name, colab_notebook_name()]))",
        )
    assert json.loads(out) == ["my notebook 100%.ipynb", "my notebook 100%.ipynb"], out


# Recorded in hosted Colab, 2026-12-13 (colab-browser-check-1.md, check 1b (b)): the server session of
# a Drive notebook named "davos manual check 100%.ipynb". `path` holds the Drive file id; `name` is the
# URL-quoted notebook name.
# The id below is made up (same length and alphabet as the recorded one); the session name is as recorded.
DRIVE_FILE_ID = "1aB3dE5fG7hI9jK1lM3nO5pQ7rS9tU1vW"
DRIVE_SESSION_PATH = f"fileId={DRIVE_FILE_ID}"
DRIVE_SESSION_NAME = "davos%20manual%20check%20100%25.ipynb"
DRIVE_NOTEBOOK_NAME = "davos manual check 100%.ipynb"


def _session_record(s: Any, kernel_id: str) -> dict[str, Any]:
    (session,) = [x for x in _api(s, "GET", "api/sessions") if x["kernel"]["id"] == kernel_id]
    return session


@pytest.mark.parametrize("started_as", ["name", "file-id"])
def test_colab_drive_notebook_is_named_by_its_unquoted_session_name(tmp_path, started_as):
    """G6, G7 (check 1b): a Drive notebook's Project and `colab_notebook_name()` are both the notebook's
    name, unquoted, from the server session (recorded record).

    The kernel keeps JPY_SESSION_NAME as jupyter_server sets it: `<kernel cwd>/<the session's name when
    the kernel started>`. In real Colab that gave the Project '/content/<Drive file id>' (check 1b), so
    the kernel there was started under the file id; "file-id" starts the session that way and then
    renames it to the recorded name (PATCH, as a rename does), "name" starts it under the recorded name.
    """
    spec_dir = _colab_spec_dir()
    env = {"DAVOS_HOME": str(tmp_path / "home"), "JUPYTER_PATH": str(spec_dir.parents[1])}
    with start_jupyter_server("server", tmp_path / "root", env) as s:
        first = DRIVE_SESSION_NAME if started_as == "name" else DRIVE_FILE_ID
        kernel_id = open_session(s, DRIVE_SESSION_PATH, kernel_name=KERNEL, name=first)
        if started_as == "file-id":
            _api(s, "PATCH", f"api/sessions/{_session_record(s, kernel_id)['id']}", {"name": DRIVE_SESSION_NAME})
        session = _session_record(s, kernel_id)
        assert (session["path"], session["name"]) == (DRIVE_SESSION_PATH, DRIVE_SESSION_NAME), session
        out = run_in_session_kernel(
            s,
            kernel_id,
            "import os, json\nimport davos\n"
            "from davos.core.notebook_path import colab_notebook_name\n"
            "print(json.dumps([os.environ.get('JPY_SESSION_NAME'), davos.config.project.name,"
            " type(davos.config.project).__name__, colab_notebook_name()]))",
        )
    session_env, project, kind, name = json.loads(out)
    assert session_env is not None and session_env.endswith(first), out
    assert (project, kind, name) == (DRIVE_NOTEBOOK_NAME, "ConcreteProject", DRIVE_NOTEBOOK_NAME), out


# Recorded in hosted Colab, 2026-12-13 (colab-browser-check-1.md (b)): the server session of a
# notebook opened from GitHub. `path` is a quoted file id, not a file path; `name` is the file name.
GITHUB_SESSION_PATH = ("fileId=https%3A%2F%2Fgithub.com%2Fjeremymanning%2Fdavos%2Fblob%2F002-m2-notebooks"
                       "%2Ftests%2Fcolab%2Fmanual_check.ipynb")
GITHUB_SESSION_NAME = "manual_check.ipynb"


def test_colab_github_notebook_is_named_by_its_server_session(tmp_path):
    """G7, the main path in real Colab (check 1: the server session gave the name in 0.00 s): a
    notebook opened from GitHub. Its server session (recorded shape) names the Project, not
    JPY_SESSION_NAME's `<kernel cwd>/manual_check.ipynb`."""
    spec_dir = _colab_spec_dir()
    env = {"DAVOS_HOME": str(tmp_path / "home"), "JUPYTER_PATH": str(spec_dir.parents[1])}
    with start_jupyter_server("server", tmp_path / "root", env) as s:
        kernel_id = open_session(s, GITHUB_SESSION_PATH, kernel_name=KERNEL, name=GITHUB_SESSION_NAME)
        with urllib.request.urlopen(s.url + f"api/sessions?token={s.token}", timeout=10) as r:
            (session,) = json.loads(r.read())
        assert (session["path"], session["name"]) == (GITHUB_SESSION_PATH, GITHUB_SESSION_NAME), session
        out = run_in_session_kernel(
            s,
            kernel_id,
            # JPY_SESSION_NAME as jupyter_server sets it (in real Colab it gave the
            # Project '/content/manual_check.ipynb', check 1b)
            "import os, json, time\n"
            "t = time.monotonic()\nimport davos\ndt = time.monotonic() - t\n"
            "from davos.core.notebook_path import colab_notebook_name\n"
            "print(json.dumps([davos.config.project.name, colab_notebook_name(), dt]))",
        )
    project, name, dt = json.loads(out)
    assert (project, name) == (GITHUB_SESSION_NAME, GITHUB_SESSION_NAME), out
    assert dt < 3.0, out


LOOKUP_CELL = (
    "import json, time, warnings\n"
    "with warnings.catch_warnings(record=True) as w:\n"
    "    warnings.simplefilter('always')\n"
    "    t = time.monotonic(); import davos; dt = time.monotonic() - t\n"
    "print(json.dumps({'project': davos.config.project.name, 'dt': dt,"
    " 'warnings': [str(x.message) for x in w]}))"
)


@pytest.mark.parametrize("name", ["From Session.ipynb", "Week 1: intro.ipynb"])
def test_colab_name_from_server_session_any_characters(tmp_path, name):
    """The session's name (URL-quoted, as Colab sends it) is the Project's name as given, whatever
    characters it holds (Colab allows ':'); other names are handled as in Jupyter (a simple name is
    a concrete Project)."""
    spec_dir = _colab_spec_dir()
    env = {"DAVOS_HOME": str(tmp_path / "home"), "JUPYTER_PATH": str(spec_dir.parents[1])}
    cell = LOOKUP_CELL.replace(
        "'warnings':",
        "'type': type(davos.config.project).__name__,"
        " 'simple': type(davos.Project('simple-name')).__name__, 'warnings':",
    )
    with start_jupyter_server("server", tmp_path / "root", env) as s:
        kernel_id = open_session(s, f"fileId={DRIVE_FILE_ID}", kernel_name=KERNEL, name=quote(name))
        res = json.loads(run_in_session_kernel(s, kernel_id, cell))
    assert (res["project"], res["type"], res["simple"]) == (name, "ConcreteProject", "ConcreteProject"), res
    assert not [m for m in res["warnings"] if "notebook path" in m], res
    assert res["dt"] < 3.0, res


def test_colab_conflict_shows_restart_button_and_note(tmp_path):  # Task 6 review M5
    """A conflict a restart can resolve: Colab's restart button (its pip-warning output) and Colab's restart note, no wait."""
    _colab_spec_dir()
    env = {k: v for k, v in _kernel_env(tmp_path).items() if k not in IDE_ENV_VARS}
    with _started_kernel(KERNEL, env) as (_, client):
        _run_cells(client, ["import davos, json, time", "smuggle termcolor  # pip: termcolor==2.4.0"], 300)
        msg_id = client.execute(
            "t = time.monotonic()\n"
            "try:\n"
            "    smuggle termcolor  # pip: termcolor==2.3.0\n"
            "except davos.core.exceptions.ImportedPackageConflictError as e:\n"
            "    print(json.dumps({'elapsed': time.monotonic() - t, 'notes': getattr(e, '__notes__', []), 'msg': str(e)}))"
        )
        stdout, displays = [], []
        deadline = time.monotonic() + 300
        while True:
            msg = client.get_iopub_msg(timeout=max(deadline - time.monotonic(), 0.01))
            if msg["parent_header"].get("msg_id") != msg_id:
                continue
            kind, content = msg["msg_type"], msg["content"]
            if kind == "stream" and content["name"] == "stdout":
                stdout.append(content["text"])
            elif kind == "display_data":
                displays.append(content["data"])
            elif kind == "error":
                raise AssertionError("\n".join(content["traceback"]))
            elif kind == "status" and content["execution_state"] == "idle":
                break
    res = json.loads("".join(stdout).splitlines()[-1])
    assert res["notes"] == [colab_restart_note("termcolor")], res
    # the note carries the restart advice, so the message doesn't repeat it (R1)
    message = res["msg"].splitlines()[0]
    assert message == (
        "termcolor 2.4.0 is already imported; smuggling termcolor would change it to 2.3.0 "
        "(running this smuggle before termcolor is imported avoids this)."
    ), res
    assert "Restart the interpreter" not in res["msg"], res
    assert res["elapsed"] < 10, res
    buttons = [d["application/vnd.colab-display-data+json"] for d in displays
               if "application/vnd.colab-display-data+json" in d]
    # Colab's own shape (google.colab._pip): a list of packages and an id
    assert [b["pip_warning"] for b in buttons] == [{"packages": ["termcolor"]}], displays
    assert [sorted(b) for b in buttons] == [["id", "pip_warning"]], displays
    assert re.fullmatch(r"[0-9a-f]{32}", buttons[0]["id"]), displays
    assert not list((tmp_path / "projects").rglob(".davos-restart*.json"))


def _execute(client: Any, code: str, timeout: float = 300) -> dict[str, Any]:
    """Run one cell; its stdout and stderr, `display_data` contents and `error` content (None if it didn't raise)."""
    # after an error ipykernel drops the cells it receives until a moment after
    # it is idle again, so the next cell could be lost
    msg_id = client.execute(code, stop_on_error=False)
    streams: dict[str, list[str]] = {"stdout": [], "stderr": []}
    displays: list[dict[str, Any]] = []
    error = None
    deadline = time.monotonic() + timeout
    while True:
        msg = client.get_iopub_msg(timeout=max(deadline - time.monotonic(), 0.01))
        if msg["parent_header"].get("msg_id") != msg_id:
            continue
        kind, content = msg["msg_type"], msg["content"]
        if kind == "stream":
            streams[content["name"]].append(content["text"])
        elif kind == "display_data":
            displays.append(content)
        elif kind == "error":
            error = content
        elif kind == "status" and content["execution_state"] == "idle":
            return {**{name: "".join(texts) for name, texts in streams.items()}, "displays": displays, "error": error}


def _colab_outputs(displays: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [d for d in displays if COLAB_MIME in d["data"]]


def _rendered(error: dict[str, Any]) -> str:
    """An `error` message's traceback as the front-end shows it (ANSI colors removed)."""
    return _ANSI.sub("", "\n".join(error["traceback"]))


def test_colab_restart_button_is_colabs_own_pip_warning(tmp_path):
    """G1 (real Colab showed no button): davos's restart button is the output Colab's own pip-install
    warning publishes (google.colab._pip.print_previous_import_warning, run in the same kernel), which
    Colab's front-end shows as a warning with a restart button."""
    _colab_spec_dir()
    env = {k: v for k, v in _kernel_env(tmp_path).items() if k not in IDE_ENV_VARS}
    with _started_kernel(KERNEL, env) as (_, client):
        _run_cells(client, ["import davos", "smuggle termcolor  # pip: termcolor==2.4.0"], 300)
        colab = _execute(
            client,
            "from google.colab import _pip\n"
            "_pip.print_previous_import_warning('Successfully installed termcolor-2.4.0')",
        )
        smuggled = _execute(client, "smuggle termcolor  # pip: termcolor==2.3.0")
    assert colab["error"] is None, colab
    (reference,) = _colab_outputs(colab["displays"])
    (button,) = _colab_outputs(smuggled["displays"])
    # Colab's own output, as its front-end gets it
    assert reference["data"][COLAB_MIME]["pip_warning"] == {"packages": ["termcolor"]}, reference
    assert sorted(button["data"]) == sorted(reference["data"]), (button, reference)
    assert button["metadata"] == reference["metadata"], (button, reference)
    ours, theirs = button["data"][COLAB_MIME], reference["data"][COLAB_MIME]
    assert sorted(ours) == sorted(theirs) == ["id", "pip_warning"], (ours, theirs)
    assert ours["pip_warning"] == theirs["pip_warning"], (ours, theirs)
    assert re.fullmatch(r"[0-9a-f]{32}", ours["id"]) and ours["id"] != theirs["id"], (ours, theirs)
    # the conflict error still reaches the user, after the button
    assert smuggled["error"] is not None and smuggled["error"]["ename"] == "ImportedPackageConflictError", smuggled


def _kernel_ipython(client: Any) -> tuple[int, int]:
    out = _run_cells(client, ["import IPython; print(*IPython.version_info[:2])"], 60)
    major, minor = out.split()
    return int(major), int(minor)


@pytest.mark.parametrize("kernel", [KERNEL, "python3"])
def test_conflict_traceback_shows_the_restart_note_once(tmp_path, kernel):
    """G2: the restart note is in the traceback the user sees, exactly once: in the Colab-like kernel
    (IPython 7.34, which doesn't render exception notes) and in a kernel whose IPython does."""
    if kernel == KERNEL:
        _colab_spec_dir()
    env = {k: v for k, v in _kernel_env(tmp_path).items() if k not in IDE_ENV_VARS}
    with _started_kernel(kernel, env) as (_, client):
        ipython = _kernel_ipython(client)
        _run_cells(client, ["import davos", "smuggle termcolor  # pip: termcolor==2.4.0"], 300)
        res = _execute(client, "smuggle termcolor  # pip: termcolor==2.3.0")
        notes = _run_cells(client, ["import sys; print(repr(sys.last_value.__notes__))"], 60)
    if kernel == KERNEL:
        assert ipython == (7, 34), ipython
    assert res["error"] is not None, res
    shown = _rendered(res["error"])
    # the note carries the restart advice, so the message only names the alternative (R1)
    assert ("ImportedPackageConflictError: termcolor 2.4.0 is already imported; smuggling termcolor would change "
            "it to 2.3.0 (running this smuggle before termcolor is imported avoids this).") in shown, shown
    assert "Restart the interpreter" not in shown, shown
    expected = colab_restart_note("termcolor") if kernel == KERNEL else JUPYTER_RESTART_NOTE
    assert shown.count(expected) == 1, shown
    # the note stays an exception note in every environment
    assert notes.strip() == repr([expected]), notes


def test_colab_traceback_shows_the_pins_note(tmp_path):
    """G2: the note on the pins davos gave uv (engine._note_pins) is in the traceback a Colab user sees.

    A real resolution failure: a local package needs a packaging other than the
    one the kernel imported (davos imports packaging), which davos pins.
    """
    from davos.core.installers.uv import find_uv

    _colab_spec_dir()
    if find_uv() is None:
        require_or_skip("uv", "the Colab-like uv pins-note test cannot run")
    env = {k: v for k, v in _kernel_env(tmp_path).items() if k not in IDE_ENV_VARS}
    with _started_kernel(KERNEL, env) as (_, client):
        version = _run_cells(client, ["import davos, packaging; print(packaging.__version__)"], 120).strip()
        src = _local_project(tmp_path, "davos_needs_other_packaging")
        pyproject = src / "pyproject.toml"
        pyproject.write_text(pyproject.read_text().replace(
            'version = "0.1"\n', f'version = "0.1"\ndependencies = ["packaging!={version}"]\n'
        ))
        res = _execute(client, f"smuggle davos_needs_other_packaging  # uv: {src}")
    assert res["error"] is not None and res["error"]["ename"] == "InstallerError", res
    note = (f"davos asked uv to keep packaging=={version}: already imported, at that version, from the "
            "environment running this code (which uv does not see).")
    shown = _rendered(res["error"])
    assert shown.count(note) == 1, shown
    # after uv's output, which the message ends with
    assert "No solution found" in shown and shown.rstrip().endswith(note), shown


def test_colab_dependency_conflict_names_the_smuggled_package_and_gives_the_restart_note_once(tmp_path):
    """T1, U2: smuggling yaspin 3.1.0 would change the imported termcolor (Colab's pin) to 2.3.0. The message
    names both packages, and the restart advice is in Colab's note alone."""
    _colab_spec_dir()
    env = {k: v for k, v in _kernel_env(tmp_path).items() if k not in IDE_ENV_VARS}
    with _started_kernel(KERNEL, env) as (_, client):
        _run_cells(client, ["import davos, json", "import termcolor"], 300)
        res = _execute(
            client,
            "try:\n"
            "    smuggle yaspin  # pip: yaspin==3.1.0\n"
            "except davos.core.exceptions.ImportedPackageConflictError as e:\n"
            "    print(json.dumps({'notes': getattr(e, '__notes__', []), 'msg': str(e)}))",
        )
    assert res["error"] is None, res
    out = json.loads(res["stdout"].splitlines()[-1])
    assert out["notes"] == [colab_restart_note("termcolor")], out
    assert out["msg"].splitlines()[0] == (
        f"termcolor {_colab_pin('termcolor')} is already imported; smuggling yaspin would change it to 2.3.0 "
        "(running this smuggle before termcolor is imported avoids this)."
    ), out
    assert "Restart the interpreter" not in out["msg"], out
    # the restart advice is in the note alone (IPython 7 appends notes to str(error): look at the message line)
    assert "estart" not in out["msg"].splitlines()[0], out
    assert [d["data"][COLAB_MIME]["pip_warning"] for d in _colab_outputs(res["displays"])] == [{"packages": ["termcolor"]}], res


def test_colab_conflict_with_a_package_a_cell_imported_says_to_smuggle_it_first(tmp_path):
    """O2: a cell imports termcolor (Colab ships it; its kernel doesn't import it at startup), then a later cell
    smuggles another version. Nothing is installed (the conflict is found before installing), so restarting and
    rerunning the cells in the same order would raise the same error again: the note says to restart and run the
    smuggle before the cell that imports termcolor. Followed after a restart (Colab's restart button restarts the
    kernel), that loads the smuggled version, in the smuggle's cell and in the cell that imports termcolor."""
    _colab_spec_dir()
    colab = _colab_pin("termcolor")
    assert colab != "2.4.0"
    env = {k: v for k, v in _kernel_env(tmp_path).items() if k not in IDE_ENV_VARS}
    smuggle = "smuggle termcolor  # pip: termcolor==2.4.0"
    with Kernel(env, KERNEL) as k:
        client = k.client
        _run_cells(client, ["import davos, json", "import termcolor"], 300)
        res = _execute(
            client,
            "try:\n"
            f"    {smuggle}\n"
            "except davos.core.exceptions.ImportedPackageConflictError as e:\n"
            "    print(json.dumps({'notes': getattr(e, '__notes__', []), 'msg': str(e)}))",
        )
        k.restart(now=True)
        client = k.client
        _run_cells(client, ["import davos", smuggle], 300)
        after = _run_cells(client, ["import importlib.metadata, termcolor\n"
                                    "print(importlib.metadata.version('termcolor'), termcolor.__file__)"], 300)
    assert res["error"] is None, res
    out = json.loads(res["stdout"].splitlines()[-1])
    assert out["notes"] == [colab_restart_note("termcolor")], out
    assert out["msg"].splitlines()[0] == (
        f"termcolor {colab} is already imported; smuggling termcolor would change it to 2.4.0 "
        "(running this smuggle before termcolor is imported avoids this)."
    ), out
    # the note doesn't promise that rerunning the cells (in the same order) resolves it
    assert "run the cells again" not in out["msg"] and "run the cells again" not in out["notes"][0], out
    assert [d["data"][COLAB_MIME]["pip_warning"] for d in _colab_outputs(res["displays"])] == [{"packages": ["termcolor"]}], res
    version, where = after.split()
    assert version == "2.4.0", after
    assert Path(where).is_relative_to(tmp_path / "projects"), after


def _colab_pin(dist: str) -> str:
    """The version of `dist` in Colab's published freeze (colab-pins.txt), which the Colab-like env installs."""
    (version,) = [line.split("==", 1)[1].strip() for line in (HERE / "colab-pins.txt").read_text().splitlines()
                  if line.lower().startswith(f"{dist}==")]
    return version


# where the smuggled package was loaded from, and where the Project sits on sys.path (G8)
_WHERE = (
    "import importlib.metadata, json, site, sys\n"
    "_p = davos.config.project\n"
    "_parents = (_p.site_packages_dir / '_davos_parent.pth').read_text().split()\n"
    "print(json.dumps({{\n"
    "    'version': importlib.metadata.version({dist!r}),\n"
    "    'file': sys.modules[{module!r}].__file__,\n"
    "    'site': str(_p.site_packages_dir),\n"
    "    'environment': [d for d in site.getsitepackages() if d in sys.path],\n"
    "    'parents': [d for d in _parents if d in sys.path],\n"
    "    'path': sys.path,\n"
    "}}))"
)


def _loaded_from_project(res: dict[str, Any], version: str) -> dict[str, Any]:
    """The `_WHERE` output of a cell that must not have raised; checks it is `version`, from the Project."""
    assert res["error"] is None, _rendered(res["error"])
    where = json.loads(res["stdout"].splitlines()[-1])
    assert where["version"] == version, where
    assert Path(where["file"]).is_relative_to(where["site"]), where
    # the Project's site-packages comes before the environment's, and before every parent directory
    # `_davos_parent.pth` links to (which are already on sys.path, so it adds none of them again)
    first = where["path"].index(where["site"])
    assert where["environment"] and all(first < where["path"].index(d) for d in where["environment"]), where
    assert where["parents"] and all(first < where["path"].index(d) for d in where["parents"]), where
    assert where["path"].count(where["site"]) == 1, where
    return where


def test_colab_smuggled_version_wins_over_colabs(tmp_path):
    """G8 (1): Colab ships termcolor (colab-pins.txt), not imported at startup. The smuggled version is the
    one imported, from the Project, in the cell that smuggles it, in a later cell, and after a restart.

    termcolor, not the brief's tabulate: the whole suite runs in the Colab-like env in CI, and the engine
    tests smuggle tabulate 0.9.0 assuming the running environment lacks it (the hosted notebook test,
    test_core.ipynb::test_smuggled_version_wins_over_the_environments, uses Colab's own tabulate 0.9.0)."""
    _colab_spec_dir()
    colab = _colab_pin("termcolor")
    assert colab != "2.4.0"
    env = {k: v for k, v in _kernel_env(tmp_path).items() if k not in IDE_ENV_VARS}
    where = _WHERE.format(dist="termcolor", module="termcolor")
    smuggle = "smuggle termcolor  # pip: termcolor==2.4.0\n"
    with Kernel(env, KERNEL) as k:
        client = k.client
        shipped = _execute(client, "import importlib.metadata, sys\n"
                                   "print(importlib.metadata.version('termcolor'), 'termcolor' in sys.modules)")
        _run_cells(client, ["import davos"], 120)
        same_cell = _execute(client, smuggle + where)
        later_cell = _execute(client, "import termcolor\n" + where)
        k.restart(now=True)
        client = k.client
        _run_cells(client, ["import davos"], 120)
        restarted = _execute(client, smuggle + where)
    assert shipped["stdout"].split() == [colab, "False"], shipped
    _loaded_from_project(same_cell, "2.4.0")
    _loaded_from_project(later_cell, "2.4.0")
    _loaded_from_project(restarted, "2.4.0")


def test_colab_smuggled_dependency_wins_over_colabs(tmp_path):
    """G8 (2): yaspin 3.1.0 needs termcolor<2.4.0; Colab ships termcolor 3.3.0 (colab-pins.txt). The
    termcolor yaspin imports is the Project's 2.3.0, not Colab's."""
    _colab_spec_dir()
    colab = _colab_pin("termcolor")
    assert not colab.startswith("2."), colab
    env = {k: v for k, v in _kernel_env(tmp_path).items() if k not in IDE_ENV_VARS}
    with _started_kernel(KERNEL, env) as (_, client):
        shipped = _execute(client, "import importlib.metadata, sys\n"
                                   "print(importlib.metadata.version('termcolor'), 'termcolor' in sys.modules)")
        _run_cells(client, ["import davos"], 120)
        smuggled = _execute(client, "smuggle yaspin  # pip: yaspin==3.1.0\n"
                                    + _WHERE.format(dist="termcolor", module="termcolor"))
        later_cell = _execute(client, "import termcolor\n" + _WHERE.format(dist="termcolor", module="termcolor"))
    assert shipped["stdout"].split() == [colab, "False"], shipped
    # yaspin imported termcolor: the cell only reads sys.modules
    _loaded_from_project(smuggled, "2.3.0")
    _loaded_from_project(later_cell, "2.3.0")


# where modules come from, and that google.colab still works (`import google.colab.files` runs its submodules' code)
_GOOGLE = (
    "import google.colab, google.colab.files, google.colab.userdata, importlib.metadata, json, sys\n"
    "print(json.dumps([{{n: sys.modules[n].__file__ for n in {modules!r}}}, str(davos.config.project.env_dir),"
    " google.colab.__file__, {{d: importlib.metadata.version(d) for d in {dists!r}}}]))"
)


def test_colab_smuggles_into_googles_namespace(tmp_path):
    """R21-I1: Colab's kernel imports `google.colab`, whose `google` has a fixed `__path__`. A distribution in
    `google` that Colab lacks, one in `google.cloud` with its dependencies, and another version of one that Colab
    has are loaded from the Project, in the same session and after a restart, and google.colab still works."""
    _colab_spec_dir()
    colab = _colab_pin("google-auth")
    assert colab != "2.40.0"
    env = {k: v for k, v in _kernel_env(tmp_path).items() if k not in IDE_ENV_VARS}
    runs = {
        # (google-auth, which it needs too, is Colab's own)
        "cloud": (["smuggle google.cloud.client  # pip: google-cloud-core==2.4.3"],
                  ["google.cloud.client", "google.api_core"], {"google-cloud-core": "2.4.3", "google-auth": colab}),
        "other": (["smuggle google.protobuf  # pip: protobuf==6.31.0",
                   "from google smuggle auth  # pip: google-auth==2.40.0\nimport google.auth.transport"],
                  ["google.protobuf", "google.auth", "google.auth.transport"],
                  {"protobuf": "6.31.0", "google-auth": "2.40.0"}),
    }
    with Kernel(env, KERNEL) as k:
        for name, (smuggles, modules, dists) in runs.items():
            k.restart(now=True)
            at_start = _execute(k.client, "import google, sys\nprint(type(google.__path__).__name__, 'google.auth' in sys.modules)")
            assert at_start["stdout"].split() == ["list", "False"], at_start
            for _ in range(2):
                for cell in ("import davos", f"davos.project = {name!r}", *smuggles):
                    res = _execute(k.client, cell)
                    assert res["error"] is None, _rendered(res["error"])
                res = _execute(k.client, _GOOGLE.format(modules=modules, dists=list(dists)))
                assert res["error"] is None, _rendered(res["error"])
                files, project, colab_file, versions = json.loads(res["stdout"].splitlines()[-1])
                assert all(Path(f).is_relative_to(project) for f in files.values()), files
                assert versions == dists and not Path(colab_file).is_relative_to(project), (versions, colab_file)
                off = _execute(k.client, "davos.project = 'another'\nprint(google.__path__)")
                assert project not in off["stdout"] and "google" in off["stdout"], off
                k.restart(now=True)


def test_colab_conflict_in_googles_namespace(tmp_path):
    """R21-I1: a part of `google` that a cell imported, at another version: restarting and smuggling first does
    help, as Colab's kernel imports only google.colab, and the message doesn't blame Colab's kernel."""
    _colab_spec_dir()
    colab = _colab_pin("google-auth")
    env = {k: v for k, v in _kernel_env(tmp_path).items() if k not in IDE_ENV_VARS}
    smuggle = "smuggle google.auth  # pip: google-auth==2.40.0"
    with Kernel(env, KERNEL) as k:
        _run_cells(k.client, ["import davos, json", "import google.auth"], 300)
        res = _execute(k.client, f"try:\n    {smuggle}\n"
                                 "except davos.core.exceptions.ImportedPackageConflictError as e:\n"
                                 "    print(json.dumps({'notes': getattr(e, '__notes__', []), 'msg': str(e)}))")
        k.restart(now=True)
        after = _run_cells(k.client, ["import davos", smuggle, "import google.auth\nprint(google.auth.__version__)"], 300)
    assert res["error"] is None, _rendered(res["error"])
    out = json.loads(res["stdout"].splitlines()[-1])
    assert out["notes"] == [colab_restart_note("google-auth")], out
    assert out["msg"].splitlines()[0] == (
        f"google-auth {colab} is already imported; smuggling google.auth would change it to 2.40.0 "
        "(running this smuggle before google-auth is imported avoids this)."
    ), out
    assert after.splitlines()[-1] == "2.40.0", after


def test_colab_conflict_with_a_package_colab_imports_at_startup(tmp_path):
    """G8 (3), E10: Colab's kernel imports numpy when it starts, before the first cell, and again after a
    restart, so no restart (and no earlier `import davos`) can change it. davos says so, and offers no
    restart: no restart button, no restart note."""
    _colab_spec_dir()
    env = {k: v for k, v in _kernel_env(tmp_path).items() if k not in IDE_ENV_VARS}
    first_cell = "import sys\nprint('numpy' in sys.modules, sys.modules['numpy'].__version__)"
    with Kernel(env, KERNEL) as k:
        client = k.client
        before = _execute(client, first_cell)
        _run_cells(client, ["import davos"], 120)
        res = _execute(client, "smuggle numpy as np  # pip: numpy<2.4")
        k.restart(now=True)
        client = k.client
        after_restart = _execute(client, first_cell)
    imported, version = before["stdout"].split()
    assert imported == "True" and int(version.split(".")[0]) == 2 and int(version.split(".")[1]) >= 4, before
    assert after_restart["stdout"] == before["stdout"], (before, after_restart)
    assert res["error"] is not None and res["error"]["ename"] == "ImportedPackageConflictError", res
    shown = _rendered(res["error"])
    assert (f"ImportedPackageConflictError: numpy {version} is already imported; smuggling numpy would change "
            "it to ") in shown, shown
    assert ("Colab's kernel imports numpy when it starts, before any cell runs, and again after every restart, "
            "so neither a restart nor importing davos earlier can change numpy in this session") in shown, shown
    assert (f"Use numpy {version}, or change numpy in Colab's own environment (%pip install it, then "
            "Runtime > Restart session).") in shown, shown
    # nothing suggests a restart that would import numpy again
    assert COLAB_NOTE_START not in shown and "import davos first" not in shown, shown
    assert _colab_outputs(res["displays"]) == [], res["displays"]
    assert not list((tmp_path / "projects").rglob(".davos-restart*.json"))


def test_colab_warning_for_a_dependency_colab_imports_at_startup(tmp_path):
    """R23-M1: the Project has another numpy than the one Colab's kernel imported, and both will do. The advice is not
    to restart, which imports Colab's again, and it works: the warning is gone once the Project has that version too."""
    _colab_spec_dir()
    env = {k: v for k, v in _kernel_env(tmp_path).items() if k not in IDE_ENV_VARS}
    script = ("import subprocess, sys\nsubprocess.run([sys.executable, '-c', \"import davos; davos.project = 'shared'; "
              "davos.smuggle('numpy', 'pip: numpy==2.3.5')\"], check=True, capture_output=True)")
    smuggle = "smuggle bottleneck  # pip: bottleneck"
    with Kernel(env, KERNEL) as k:
        _run_cells(k.client, [script, "import davos", "davos.project = 'shared'"], 300)
        first, again = _execute(k.client, smuggle), _execute(k.client, "smuggle bottleneck as bn  # pip: bottleneck>=1")
        version = _execute(k.client, "import numpy\nprint(numpy.__version__)")["stdout"].strip()
        _run_cells(k.client, [f"smuggle numpy  # pip: numpy=={version}"], 300)
        k.restart(now=True)
        _run_cells(k.client, ["import davos", "davos.project = 'shared'"], 300)
        after = _execute(k.client, smuggle + "\nimport importlib.metadata\nprint(importlib.metadata.version('numpy'))")
    assert first["error"] is None, _rendered(first["error"])
    shown = " ".join(first["stderr"].split())
    assert version != "2.3.5" and (
        f"UserWarning: numpy {version} is imported, but the active Project has numpy 2.3.5. bottleneck accepts both, but "
        "a package that looks up the version of numpy is told 2.3.5, and may fail. Colab's kernel imports numpy "
        f"{version} at every start, before any cell runs: smuggle numpy=={version}, so that the Project has that version "
        "too.") in shown, first
    assert "numpy" not in again["stderr"], again
    assert after["error"] is None and "UserWarning" not in after["stderr"], after
    assert after["stdout"].split()[-1] == version, after


def _manual_check_cells() -> tuple[str, list[str], list[str]]:
    """tests/colab/manual_check.ipynb: the (c) instructions, the code cell of (a), the code cells of (c)."""
    import nbformat

    nb = nbformat.read(str(HERE / "manual_check.ipynb"), as_version=4)
    sections: dict[str, list[str]] = {}
    instructions: dict[str, str] = {}
    section = ""
    for cell in nb.cells:
        if cell.cell_type == "markdown" and cell.source.startswith("## ("):
            section = cell.source[3:6]
            instructions[section] = cell.source
        elif cell.cell_type == "code":
            sections.setdefault(section, []).append(cell.source)
    return instructions["(c)"], sections["(a)"], sections["(c)"]


def test_manual_check_conflict_steps_give_the_expected_result(tmp_path):
    """F9: Maintainer action 2's step (c), followed as written in the Colab-like kernel, prints termcolor 2.3.0.

    Session 1 runs (a) and both (c) cells: the second stops with the conflict.
    The kernel is restarted (as Colab's restart button does); session 2 runs
    what the instructions say: (a) again, not the 2.4.0 cell, then the last
    cell. No browser front-end: the Project is the fallback one in both.
    """
    _colab_spec_dir()
    text, (cell_a,), (cell_240, cell_230) = _manual_check_cells()
    assert "termcolor==2.4.0" in cell_240 and "termcolor==2.3.0" in cell_230
    assert "run cell **(a)** again" in text and "**skip the termcolor 2.4.0 cell**" in text, text
    assert "termcolor after the second smuggle: 2.3.0" in text, text
    env = {k: v for k, v in _kernel_env(tmp_path).items() if k not in IDE_ENV_VARS}
    with Kernel(env, KERNEL) as k:
        client = k.client
        first = _run_cells(client, [cell_a, cell_240], 300)
        assert "termcolor 2.4.0 from" in first, first
        with pytest.raises(RuntimeError, match="ImportedPackageConflictError"):
            _run_cells(client, [cell_230], 300)
        k.restart(now=False)
        client = k.client
        second = _run_cells(client, [cell_a, cell_230], 300)
    last = second.strip().splitlines()[-1]
    assert last.startswith("termcolor after the second smuggle: 2.3.0 from "), second
    assert str(tmp_path / "projects") in last, last


def test_colab_jupyter_only_options_accept_false(tmp_path):
    """auto_rerun and noninteractive are unavailable in Colab: True raises, False (their only value there) is accepted."""
    _colab_spec_dir()
    cell = (
        "import davos\n"
        "from davos.core.exceptions import DavosConfigError\n"
        "davos.configure(noninteractive=False, auto_rerun=False)\n"
        "davos.noninteractive = False\n"
        "davos.auto_rerun = False\n"
        "raised = []\n"
        "for field in ('noninteractive', 'auto_rerun'):\n"
        "    try:\n"
        "        setattr(davos, field, True)\n"
        "    except DavosConfigError as e:\n"
        "        raised.append(field)\n"
        "print(davos.config.environment, davos.noninteractive, davos.auto_rerun, *raised)"
    )
    out = run_in_kernel(cell, env=_kernel_env(tmp_path), kernel_name=KERNEL)
    assert out.split() == ["Colaboratory", "False", "False", "noninteractive", "auto_rerun"], out


def test_colab_lookup_never_asks_the_frontend(tmp_path):
    """G3 (checks 1 and 1b): Colab's `get_ipynb` reply carried no notebook name, for a GitHub and a
    Drive notebook, so davos doesn't ask the front-end: no `colab_request` is published, and
    without a session the lookup is quick (it used to wait 1 s for a reply)."""
    _colab_spec_dir()
    env = {k: v for k, v in _kernel_env(tmp_path).items() if k not in IDE_ENV_VARS}
    with _started_kernel(KERNEL, env) as (_, client):
        msg_id = client.execute(LOOKUP_CELL)
        stdout, requests = [], []
        deadline = time.monotonic() + 120
        while True:
            msg = client.get_iopub_msg(timeout=max(deadline - time.monotonic(), 0.01))
            if msg["msg_type"] == "colab_request":
                # google.colab sends it with the session's header only (no msg_id)
                requests.append(msg["metadata"].get("colab_request_type"))
            if msg["parent_header"].get("msg_id") != msg_id:
                continue
            if msg["msg_type"] == "stream" and msg["content"]["name"] == "stdout":
                stdout.append(msg["content"]["text"])
            elif msg["msg_type"] == "error":
                raise AssertionError("\n".join(msg["content"]["traceback"]))
            elif msg["msg_type"] == "status" and msg["content"]["execution_state"] == "idle":
                break
    res = json.loads("".join(stdout))
    assert requests == [], requests
    assert res["project"] == "davos-fallback", res
    failed = [m for m in res["warnings"] if "notebook path" in m]
    assert len(failed) == 1 and "get_ipynb" not in failed[0] and "front-end" not in failed[0], res
    assert res["dt"] < 0.9, res


def test_colab_e9_server_without_this_kernels_session(tmp_path):
    """Hosted Colab's E9 state: a real, tokenless Jupyter server in the runtime dir whose only
    session is another kernel's, and no front-end: one warning naming the server asked, the
    fallback Project, under 3 s (Review Focus 5)."""
    spec_dir = _colab_spec_dir()
    env = {"DAVOS_HOME": str(tmp_path / "home"), "JUPYTER_PATH": str(spec_dir.parents[1])}
    with start_jupyter_server("server", tmp_path / "root", env, token=None) as s:
        other = open_session(s, "Other.ipynb", kernel_name=KERNEL)
        with urllib.request.urlopen(s.url + "api/sessions", timeout=10) as r:
            assert [x["kernel"]["id"] for x in json.loads(r.read())] == [other]
        kernel_env = _kernel_env(tmp_path) | {"JUPYTER_RUNTIME_DIR": str(s.runtime_dir)}
        res = json.loads(run_in_kernel(LOOKUP_CELL, env=kernel_env, kernel_name=KERNEL))
    port = s.url.rstrip("/").rpartition(":")[2]
    assert res["project"] == "davos-fallback", res
    failed = [m for m in res["warnings"] if "notebook path" in m]
    assert len(failed) == 1, res
    assert f"localhost:{port}" in failed[0] and "no session for kernel" in failed[0], failed
    assert "get_ipynb" not in failed[0] and "front-end" not in failed[0], failed
    assert res["dt"] < 3.0, res


@pytest.mark.parametrize("server", ["none", "without-this-kernels-session"])
@pytest.mark.parametrize("notebook", ["exists", "missing"])
def test_colab_subkernel_uses_the_notebook_jpy_session_name_names(tmp_path, server, notebook):
    """F1 (hosted Colab, test_project.ipynb): a kernel started on a Colab VM by other code than Colab's front-end
    (`jupyter nbconvert --execute other.ipynb`, nbclient, a test harness) runs Colab's kernel class, so davos
    sees Colaboratory, but Colab's server has no session for it. Its JPY_SESSION_NAME names the notebook it runs:
    if that is an existing `.ipynb` file, the notebook gets that file's Project, as it would outside Colab
    ("exists"). Otherwise ("missing": a browser kernel's made-up `<cwd>/<session name>` when the server can't
    tell) the lookup falls back as before. "none": an empty runtime dir; "without-this-kernels-session": a real,
    tokenless Jupyter server (hosted Colab's) whose only session is another kernel's."""
    spec_dir = _colab_spec_dir()
    work = (tmp_path / "work").resolve()
    work.mkdir()
    nb = work / "other.ipynb"
    if notebook == "exists":
        nb.write_text(json.dumps({"cells": [], "metadata": {}, "nbformat": 4, "nbformat_minor": 5}))
    cell = LOOKUP_CELL.replace("'warnings':", "'environment': davos.config.environment, 'warnings':")
    kernel_env = _kernel_env(tmp_path) | {"JPY_SESSION_NAME": str(nb)}
    if server == "none":
        res = json.loads(run_in_kernel(cell, env=kernel_env, kernel_name=KERNEL, cwd=work))
    else:
        env = {"DAVOS_HOME": str(tmp_path / "home"), "JUPYTER_PATH": str(spec_dir.parents[1])}
        with start_jupyter_server("server", tmp_path / "root", env, token=None) as s:
            other = open_session(s, "Other.ipynb", kernel_name=KERNEL)
            assert [x["kernel"]["id"] for x in _api(s, "GET", "api/sessions")] == [other]
            kernel_env |= {"JUPYTER_RUNTIME_DIR": str(s.runtime_dir)}
            res = json.loads(run_in_kernel(cell, env=kernel_env, kernel_name=KERNEL, cwd=work))
    assert res["environment"] == "Colaboratory", res
    failed = [m for m in res["warnings"] if "notebook path" in m]
    if notebook == "exists":
        assert res["project"] == str(nb), res
        assert failed == [], res
    else:
        assert res["project"] == "davos-fallback", res
        assert len(failed) == 1 and f"JPY_SESSION_NAME (names no .ipynb file: {str(nb)!r})" in failed[0], res


def test_colab_failure_names_only_the_steps_that_ran(tmp_path):
    """Review Minor 6: servers that use up the lookup budget: the warning says which weren't asked
    (and names no front-end request, which davos doesn't make)."""
    _colab_spec_dir()
    env = _kernel_env(tmp_path)
    trickling = _TricklingServer(7)
    try:
        for i, port in enumerate(trickling.ports):
            (Path(env["JUPYTER_RUNTIME_DIR"]) / f"jpserver-{i}.json").write_text(json.dumps(
                {"url": f"http://127.0.0.1:{port}/", "token": "", "root_dir": str(tmp_path), "pid": os.getpid()}
            ))
        res = json.loads(run_in_kernel(LOOKUP_CELL, env=env, kernel_name=KERNEL))
    finally:
        trickling.close()
    assert res["project"] == "davos-fallback", res
    failed = [m for m in res["warnings"] if "notebook path" in m]
    assert len(failed) == 1, res
    assert "not asked: time budget used up" in failed[0] and "get_ipynb" not in failed[0], failed
    assert res["dt"] < LOOKUP_BUDGET + 1, res


def test_colab_notebook_name_outside_colab_is_none(tmp_path):
    """Outside a Colab kernel (here: this test process, no kernel) the lookup returns None at once, without raising."""
    code = (
        "import sys, time\n"
        "from davos.core.notebook_path import colab_notebook_name\n"
        "t = time.monotonic(); name = colab_notebook_name(); dt = time.monotonic() - t\n"
        "print(name, 'google.colab' in sys.modules, dt < 0.5)"
    )
    env = {**os.environ, "DAVOS_HOME": str(tmp_path / "home"), "JUPYTER_RUNTIME_DIR": str(tmp_path / "rt")}
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True).stdout
    assert out.split() == ["None", "False", "True"], out


def test_install_kernel_writes_colab_spec(tmp_path):
    subprocess.run(
        [sys.executable, str(HERE / "install_kernel.py"), "--python", sys.executable, "--prefix", str(tmp_path)],
        check=True,
        capture_output=True,
    )
    spec = json.loads((tmp_path / "share" / "jupyter" / "kernels" / "colab" / "kernel.json").read_text())
    assert spec["argv"] == [
        str(Path(sys.executable).absolute()), "-m", "ipykernel_launcher", "-f", "{connection_file}",
        "--IPKernelApp.kernel_class=google.colab._kernel.Kernel",
    ]


def test_make_pins_reproduces_committed_files(tmp_path):
    """make_pins.py at the committed backend-info commit gives exactly the committed pins (the weekly refresh step).

    Reads GitHub's API, so it runs only with a token in GITHUB_TOKEN (60
    unauthenticated requests/hour made it flaky). In CI it runs in one job,
    colab-like, in a step of its own that gets the token and requires it
    (DAVOS_REQUIRE_TOOLS=github-api), so it can't pass by skipping.
    """
    if not os.environ.get("GITHUB_TOKEN"):
        require_or_skip("github-api", "no GITHUB_TOKEN: make_pins.py reads GitHub's API")
    runtime: dict[str, Any] = json.loads((HERE / "colab-runtime.json").read_text())
    proc = subprocess.run(
        [sys.executable, str(HERE / "make_pins.py"), "--ref", runtime["backend_info_sha"], "--out-dir", str(tmp_path)],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    assert json.loads((tmp_path / "colab-runtime.json").read_text()) == runtime
    assert (tmp_path / "colab-pins.txt").read_text() == (HERE / "colab-pins.txt").read_text()
    pins = (HERE / "colab-pins.txt").read_text().splitlines()
    assert "ipython==7.34.0" in pins and not [p for p in pins if " @ " in p or p.startswith("#")]


def test_joblib_workers_get_the_projects_version(tmp_path):
    """Child processes see the Project before Colab's own packages, which have another version of scipy; also after a restart."""
    _colab_spec_dir()
    cells = [
        "import davos",
        "from importlib.metadata import distribution\nfrom packaging.version import Version\n"
        "there = distribution('scipy').version\nprint('BESIDE', there)",
        "smuggle scipy  # pip: scipy==1.16.2\nsmuggle joblib  # pip: joblib",
        "def version(_):\n    import os, scipy\n    return scipy.__version__, scipy.__file__, os.getpid()\n"
        "found = joblib.Parallel(n_jobs=2)(joblib.delayed(version)(i) for i in range(4))\n"
        "import os\nprint('WORKERS', {v for v, _, _ in found}, {file for _, file, _ in found} == {scipy.__file__},\n"
        "      os.getpid() not in {pid for _, _, pid in found}, scipy.__file__.startswith(str(davos.project.env_dir)))",
    ]
    with Kernel(_kernel_env(tmp_path), KERNEL) as k:
        first = k.run(cells, timeout=600)
        k.restart(now=True)
        again = k.run(cells, timeout=600)
    assert "BESIDE 1.16.3" in first, first
    for out in (first, again):
        assert "WORKERS {'1.16.2'} True True True" in out, out
