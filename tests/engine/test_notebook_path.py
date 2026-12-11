"""Notebook path discovery (spec §5.4) against real Jupyter servers and kernels."""

from __future__ import annotations

import importlib.util
import json
import os
import secrets
import signal
import time
from pathlib import Path

import pytest

from davos.core.notebook_path import LOOKUP_BUDGET, LOOKUP_TIMEOUT, running_servers

from .helpers import make_notebook, open_session, require_or_skip, run_in_kernel, run_in_session_kernel, start_jupyter_server

FAILED = "Failed to identify notebook path"

# Kernel code: forget JPY_SESSION_NAME (so the lookup has to ask the servers),
# then import davos, recording every warning and timing the lookups.
LOOKUP_CELL = """\
import json, os, time, warnings
os.environ.pop('JPY_SESSION_NAME', None)
with warnings.catch_warnings(record=True) as _rec:
    warnings.simplefilter('always')
    _t0 = time.monotonic()
    import davos
    _t1 = time.monotonic()
    from davos.core.notebook_path import get_notebook_path, running_servers
    _path = get_notebook_path(refresh=True)
    _t2 = time.monotonic()
print(json.dumps({
    'path': _path,
    'project': davos.config.project.name,
    'import_s': _t1 - _t0,
    'refresh_s': _t2 - _t1,
    'servers': [s.url for s in running_servers()],
    'servers_repr': repr(running_servers()),
    'warnings': [str(w.message) for w in _rec],
}))
"""


def _require_servers() -> None:
    missing = [m for m in ("jupyter_server", "jupyterlab", "notebook") if importlib.util.find_spec(m) is None]
    if missing:
        require_or_skip("jupyter-servers", f"{', '.join(missing)} not importable: no real server to look up")


def _env(tmp_path: Path) -> dict[str, str]:
    return {"DAVOS_HOME": str(tmp_path / "home")}


@pytest.mark.parametrize("app", ["lab", "notebook"])
def test_lookup_via_server_sessions_without_jpy_session_name(app, tmp_path):
    _require_servers()
    nb = make_notebook(tmp_path / "root" / "sub" / "nb.ipynb")
    with start_jupyter_server(app, tmp_path / "root", env=_env(tmp_path)) as s:
        kid = open_session(s, "sub/nb.ipynb")
        out = run_in_session_kernel(
            s,
            kid,
            "import os; os.environ.pop('JPY_SESSION_NAME', None)\n"
            "from davos.core.notebook_path import get_notebook_path\nprint(get_notebook_path(refresh=True))",
        )
    assert out.strip() == str(nb.resolve())


def test_lookup_path_with_spaces_and_unicode(tmp_path):
    """Review Focus 2: the Project name is the real absolute path (sessions API paths are unquoted once)."""
    _require_servers()
    nb = make_notebook(tmp_path / "root" / "my notebooks" / "Übung 1.ipynb")
    with start_jupyter_server("lab", tmp_path / "root", env=_env(tmp_path)) as s:
        kid = open_session(s, "my notebooks/Übung 1.ipynb")
        res = json.loads(run_in_session_kernel(s, kid, LOOKUP_CELL))
    assert res["path"] == str(nb.resolve())
    assert res["project"] == str(nb.resolve())
    assert not [w for w in res["warnings"] if FAILED in w], res["warnings"]


def test_lookup_skips_dead_and_unauthorized_servers(tmp_path):
    """Review Focus 1: a stale file of a dead server and a password-only server are skipped within the budget."""
    _require_servers()
    nb = make_notebook(tmp_path / "owner" / "nb.ipynb")
    env = _env(tmp_path)
    with start_jupyter_server("lab", tmp_path / "owner", env) as owner:
        kid = open_session(owner, "nb.ipynb")
        runtime = owner.runtime_dir
        with start_jupyter_server("server", tmp_path / "dead", env) as dead:
            dead_file = runtime / f"jpserver-{dead.pid}.json"
            dead_info = dead_file.read_text()
        # the server removed its file on exit; a crash would have left it behind
        assert not dead_file.exists()
        with pytest.raises(ProcessLookupError):
            os.kill(dead.pid, 0)
        # a random password, hashed into the server's PasswordIdentityProvider (empty token)
        login = {"password": secrets.token_hex(16)}
        with start_jupyter_server("server", tmp_path / "pw", env, **login) as pw:
            assert pw.token == ""
            dead_file.write_text(dead_info)
            # newest first: the stale file, then the password-only server, then the owner
            now = time.time()
            os.utime(runtime / f"jpserver-{owner.pid}.json", (now - 20, now - 20))
            os.utime(runtime / f"jpserver-{pw.pid}.json", (now - 10, now - 10))
            os.utime(dead_file, (now, now))

            res = json.loads(run_in_session_kernel(owner, kid, LOOKUP_CELL))
            in_test_process = running_servers(runtime)

            # a kernel no server owns: the lookup fails, and the one warning names URLs, never tokens
            plain_env = {k: v for k, v in os.environ.items() if k != "JPY_SESSION_NAME"}
            plain_env |= {"DAVOS_HOME": str(tmp_path / "home2"), "JUPYTER_RUNTIME_DIR": str(runtime)}
            fail = json.loads(run_in_kernel(LOOKUP_CELL.replace("_path = get_notebook_path(refresh=True)", "_path = None"),
                                            plain_env))

    assert res["path"] == str(nb.resolve())
    assert res["project"] == str(nb.resolve())
    assert res["servers"] == [pw.url, owner.url]
    assert [s.url for s in in_test_process] == [pw.url, owner.url]
    assert res["refresh_s"] < LOOKUP_BUDGET and res["import_s"] < LOOKUP_BUDGET, res

    assert fail["project"] == "davos-fallback"
    failed = [w for w in fail["warnings"] if FAILED in w]
    assert len(failed) == 1, fail["warnings"]
    assert owner.url in failed[0] and pw.url in failed[0], failed[0]
    assert fail["import_s"] < LOOKUP_BUDGET, fail

    # F15: no token in any warning, repr or printed result
    texts = [json.dumps(res), json.dumps(fail), repr(in_test_process)]
    for token in (owner.token, dead.token):
        assert token and not any(token in text for text in texts)


def test_lookup_never_raises_without_servers(tmp_path):
    runtime = tmp_path / "empty-runtime"
    runtime.mkdir()
    env = {k: v for k, v in os.environ.items() if k != "JPY_SESSION_NAME"}
    env |= {"DAVOS_HOME": str(tmp_path / "home"), "JUPYTER_RUNTIME_DIR": str(runtime)}
    cell = """\
import json, time, warnings
with warnings.catch_warnings(record=True) as rec:
    warnings.simplefilter('always')
    t0 = time.monotonic()
    import davos
    davos.use_default_project()
    elapsed = time.monotonic() - t0
print(json.dumps({'project': davos.config.project.name, 'elapsed': elapsed,
                  'warnings': [str(w.message) for w in rec]}))
"""
    res = json.loads(run_in_kernel(cell, env))
    assert res["project"] == "davos-fallback"
    failed = [w for w in res["warnings"] if FAILED in w]
    assert len(failed) == 1, res["warnings"]
    assert "JPY_SESSION_NAME" in failed[0] and str(runtime) in failed[0], failed[0]
    assert res["elapsed"] < LOOKUP_BUDGET, res


def test_lookup_result_is_cached(tmp_path):
    """F5: the server is made unreachable without stopping it (stopping it would kill the kernel)."""
    _require_servers()
    nb = make_notebook(tmp_path / "root" / "nb.ipynb")
    with start_jupyter_server("lab", tmp_path / "root", env=_env(tmp_path)) as s:
        kid = open_session(s, "nb.ipynb")
        first = run_in_session_kernel(
            s,
            kid,
            "import os; os.environ.pop('JPY_SESSION_NAME', None)\n"
            "from davos.core.notebook_path import get_notebook_path\nprint(get_notebook_path(refresh=True))",
        ).strip()
        if os.name == "nt":
            (s.runtime_dir / f"jpserver-{s.pid}.json").unlink()
        else:
            os.kill(s.pid, signal.SIGSTOP)  # the server answers nothing; its file stays
        try:
            res = json.loads(run_in_session_kernel(s, kid, """\
import json, time
t0 = time.monotonic()
cached = get_notebook_path()
t1 = time.monotonic()
try:
    again = get_notebook_path(refresh=True)
except Exception as e:
    again = f'{type(e).__name__}: {e}'
t2 = time.monotonic()
print(json.dumps({'cached': cached, 'cached_s': t1 - t0, 'again': again, 'refresh_s': t2 - t1}))
"""))
        finally:
            if os.name != "nt":
                os.kill(s.pid, signal.SIGCONT)
    assert first == str(nb.resolve())
    assert res["cached"] == first
    assert res["cached_s"] < 0.01, res
    assert res["again"].startswith("ProjectNotebookNotFoundError: "), res
    assert s.url in res["again"] and s.token not in res["again"]
    assert res["refresh_s"] < LOOKUP_BUDGET, res
    if os.name != "nt":
        # the stopped server was asked and timed out
        assert res["refresh_s"] >= LOOKUP_TIMEOUT * 0.9, res
