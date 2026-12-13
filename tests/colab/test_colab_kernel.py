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
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import Any

import pytest
from jupyter_client.kernelspec import find_kernel_specs

from davos.core.notebook_path import LOOKUP_BUDGET
from engine.helpers import IDE_ENV_VARS, _run_cells, _started_kernel, open_session, require_or_skip, run_in_kernel, run_in_session_kernel, start_jupyter_server
from engine.test_notebook_path import _TricklingServer

from .frontend import ColabFrontend

HERE = Path(__file__).resolve().parent
KERNEL = "colab"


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
    """This process's environment for the kernel, without `JPY_SESSION_NAME` (hosted Colab doesn't set it, E9)."""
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
            # jupyter_server sets JPY_SESSION_NAME; hosted Colab doesn't (E9), so the lookup has to ask (F6)
            "import os, time\nos.environ.pop('JPY_SESSION_NAME', None)\n"
            "t = time.monotonic()\nimport davos\ndt = time.monotonic() - t\n"
            "print(davos.config.environment, '|', davos.config.project.name, '|', round(dt, 2))",
        )
    env_name, project, dt = (part.strip() for part in out.split("|"))
    # Colab names Projects by notebook name
    assert (env_name, project) == ("Colaboratory", "Untitled0.ipynb"), out
    assert float(dt) < 3.0, out


def test_colab_name_with_space_from_server_session(tmp_path):
    """The session's notebook name is used as the server returns it (no URL-unquoting; U1)."""
    spec_dir = _colab_spec_dir()
    env = {"DAVOS_HOME": str(tmp_path / "home"), "JUPYTER_PATH": str(spec_dir.parents[1])}
    with start_jupyter_server("server", tmp_path / "root", env) as s:
        kernel_id = open_session(s, "my notebook 100%25.ipynb", kernel_name=KERNEL)
        out = run_in_session_kernel(
            s,
            kernel_id,
            "import os, json\nos.environ.pop('JPY_SESSION_NAME', None)\nimport davos\n"
            "from davos.core.notebook_path import colab_notebook_name\n"
            "print(json.dumps([davos.config.project.name, colab_notebook_name()]))",
        )
    assert json.loads(out) == ["my notebook 100%25.ipynb", "my notebook 100%25.ipynb"], out


def _run_answering_colab_requests(code: str, env: dict[str, str], ipynb: dict[str, Any] | None, timeout: float = 120) -> tuple[str, list[str]]:
    """Run `code` in a `colab` kernel while `ColabFrontend` answers its `get_ipynb` requests with `ipynb`.

    Returns stdout and the request types the front-end saw.
    """
    with _started_kernel(KERNEL, env) as (manager, client):
        with ColabFrontend(manager.connection_file, ipynb) as frontend:
            out = _run_cells(client, [code], timeout)
        return out, frontend.requests


LOOKUP_CELL = (
    "import json, time, warnings\n"
    "with warnings.catch_warnings(record=True) as w:\n"
    "    warnings.simplefilter('always')\n"
    "    t = time.monotonic(); import davos; dt = time.monotonic() - t\n"
    "print(json.dumps({'project': davos.config.project.name, 'dt': dt,"
    " 'warnings': [str(x.message) for x in w]}))"
)


@pytest.mark.parametrize("name", ["From Frontend.ipynb", "Week 1: intro.ipynb"])
def test_colab_name_from_frontend_get_ipynb(tmp_path, name):
    """No server session for this kernel: the name comes from the front-end's `get_ipynb` reply (U1 shape).

    The name is the Project's name as given, whatever characters it holds
    (Colab allows ':'); other names are handled as in Jupyter (a simple name
    is a concrete Project).
    """
    _colab_spec_dir()
    ipynb = {"metadata": {"colab": {"name": name}}, "cells": []}
    cell = LOOKUP_CELL.replace(
        "'warnings':",
        "'type': type(davos.config.project).__name__,"
        " 'simple': type(davos.Project('simple-name')).__name__, 'warnings':",
    )
    out, requests = _run_answering_colab_requests(cell, _kernel_env(tmp_path), ipynb)
    res = json.loads(out)
    assert requests == ["get_ipynb"], requests
    assert (res["project"], res["type"], res["simple"]) == (name, "ConcreteProject", "ConcreteProject"), res
    assert not [m for m in res["warnings"] if "notebook path" in m], res
    assert res["dt"] < 3.0, res


def test_colab_conflict_shows_restart_button_and_note(tmp_path):  # Task 6 review M5
    """A conflict a restart can resolve: Colab's restart button (its pip-warning output) and the manual note, no wait."""
    _colab_spec_dir()
    env = {k: v for k, v in _kernel_env(tmp_path).items() if k not in IDE_ENV_VARS}
    with _started_kernel(KERNEL, env) as (_, client):
        _run_cells(client, ["import davos, json, time", "smuggle termcolor  # pip: termcolor==2.4.0"], 300)
        msg_id = client.execute(
            "t = time.monotonic()\n"
            "try:\n"
            "    smuggle termcolor  # pip: termcolor==2.3.0\n"
            "except davos.core.exceptions.ImportedPackageConflictError as e:\n"
            "    print(json.dumps({'elapsed': time.monotonic() - t, 'notes': getattr(e, '__notes__', [])}))"
        )
        stdout, displays = [], []
        while True:
            msg = client.get_iopub_msg(timeout=300)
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
    assert res["notes"] == ["Restart the kernel, then run the cells again."], res
    assert res["elapsed"] < 10, res
    buttons = [d["application/vnd.colab-display-data+json"] for d in displays
               if "application/vnd.colab-display-data+json" in d]
    assert buttons == [{"pip_warning": {"packages": "termcolor"}}], displays
    assert not list((tmp_path / "projects").rglob(".davos-restart*.json"))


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
    with _started_kernel(KERNEL, env) as (manager, client):
        first = _run_cells(client, [cell_a, cell_240], 300)
        assert "termcolor 2.4.0 from" in first, first
        with pytest.raises(RuntimeError, match="ImportedPackageConflictError"):
            _run_cells(client, [cell_230], 300)
        manager.restart_kernel(now=False)
        client.wait_for_ready(timeout=120)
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


def test_colab_frontend_reply_without_name_falls_back(tmp_path):
    """A `get_ipynb` reply without the name's key path: the fallback Project, one warning, nothing raised."""
    _colab_spec_dir()
    out, requests = _run_answering_colab_requests(LOOKUP_CELL, _kernel_env(tmp_path), {"metadata": {}, "cells": []})
    res = json.loads(out)
    assert requests == ["get_ipynb"], requests
    assert res["project"] == "davos-fallback", res
    failed = [m for m in res["warnings"] if "notebook path" in m]
    assert len(failed) == 1 and "get_ipynb: the reply has no notebook name" in failed[0], res
    assert res["dt"] < 3.0, res


def test_colab_frontend_reply_without_data_is_named_as_such(tmp_path):
    """A `get_ipynb` reply without a `data` field (blocking_request returns None at once) isn't called "no reply"."""
    _colab_spec_dir()
    out, requests = _run_answering_colab_requests(LOOKUP_CELL, _kernel_env(tmp_path), None)
    res = json.loads(out)
    assert requests == ["get_ipynb"], requests
    assert res["project"] == "davos-fallback", res
    failed = [m for m in res["warnings"] if "notebook path" in m]
    assert len(failed) == 1 and "the Colab front-end (get_ipynb: a reply without notebook data)" in failed[0], res
    assert "no reply" not in failed[0], res
    assert res["dt"] < 3.0, res


def test_colab_e9_server_without_this_kernels_session(tmp_path):
    """Hosted Colab's E9 state: a real, tokenless Jupyter server in the runtime dir whose only
    session is another kernel's, and no front-end: one warning naming both steps that ran, the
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
    assert "the Colab front-end (get_ipynb: no reply within 1 s)" in failed[0], failed
    assert res["dt"] < 3.0, res


def test_colab_failure_names_only_the_steps_that_ran(tmp_path):
    """Review Minor 6: servers that use up the lookup budget leave no time for `get_ipynb`; it isn't
    asked, and the warning doesn't say it was."""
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
