"""Notebook path discovery (spec §5.4) against real Jupyter servers and kernels."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from davos.core.notebook_path import LOOKUP_BUDGET, LOOKUP_TIMEOUT, notebook_from_sessions, running_servers

from .helpers import _PortTaken, _api, _port_taken_message, _start_jupyter_server_once, make_notebook, open_session, require_or_skip, run_in_kernel, run_in_session_kernel, start_jupyter_server

FAILED = "Failed to identify notebook path"

# Kernel code: forget JPY_SESSION_NAME (so only the servers can name the notebook),
# then import davos, recording every warning and timing the lookups.
LOOKUP_CELL = """\
import json, os, time, warnings
_jpy = os.environ.pop('JPY_SESSION_NAME', None)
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
    'jpy': _jpy,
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


# F3: server files whose "url" urllib can't parse (an unclosed IPv6 bracket raises in
# urlsplit; a port over 65535 and a non-numeric port raise in `.port`), and one with no host
_MALFORMED_URLS = {
    "bad-ipv6": "http://[::1/",
    "bad-port": "http://127.0.0.1:99999/",
    "word-port": "http://localhost:eight/",
    "no-host": "http:///lab",
}


def test_running_servers_skips_unparsable_urls(tmp_path):
    """F3: one malformed server file is skipped; it doesn't abort the whole list."""
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    good = runtime / "jpserver-good.json"
    good.write_text(json.dumps({"url": "http://127.0.0.1:8888/", "token": "", "root_dir": str(tmp_path)}),
                    encoding="utf-8")
    now = time.time()
    os.utime(good, (now - 10, now - 10))
    for stem, url in _MALFORMED_URLS.items():
        bad = runtime / f"jpserver-{stem}.json"
        bad.write_text(json.dumps({"url": url, "token": "", "root_dir": str(tmp_path)}), encoding="utf-8")
    assert [s.url for s in running_servers(runtime)] == ["http://127.0.0.1:8888/"]


# M2: root directories (valid JSON strings) that no path can hold: `Path.resolve()` raises ValueError for them
_MALFORMED_ROOT_DIRS = {"nul": "a\u0000b", "lone-surrogate": "a\ud800b"}


@pytest.mark.parametrize("root_dir", list(_MALFORMED_ROOT_DIRS), ids=list(_MALFORMED_ROOT_DIRS))
def test_malformed_root_dir_is_skipped_and_the_live_server_still_asked(tmp_path, root_dir):
    """M2: the runtime dir holds a live server's file and one corrupt file whose `root_dir` can't be a path (valid
    JSON, a live pid, no token). The corrupt file is skipped as malformed, and the notebook's own server is still
    asked: `import davos` in the notebook's kernel gives the notebook's Project, with no warning."""
    _require_servers()
    root = tmp_path / "root"
    nb = make_notebook(root / "nb.ipynb")
    with start_jupyter_server("lab", root, env=_env(tmp_path)) as s:
        bad = s.runtime_dir / "jpserver-corrupt.json"
        bad.write_text(json.dumps({"url": "http://127.0.0.1:9/", "token": "", "pid": os.getpid(),
                                   "root_dir": _MALFORMED_ROOT_DIRS[root_dir]}), encoding="utf-8")
        res = _last_json(run_in_session_kernel(s, open_session(s, "nb.ipynb"), IMPORT_CELL))
        listed = running_servers(s.runtime_dir)
    assert res["project"] == str(nb.resolve()), res
    assert _fallback_warnings(res) == [], res
    assert [x.pid for x in listed] == [s.pid], listed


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
            assert dead_file.exists()
            # a crash: the server gets no chance to remove its file
            os.kill(dead.pid, getattr(signal, "SIGKILL", signal.SIGTERM))
        # (leaving the block reaped the process)
        assert dead_file.exists()
        with pytest.raises(ProcessLookupError):
            os.kill(dead.pid, 0)
        # a random password, hashed into the server's PasswordIdentityProvider (empty token)
        with start_jupyter_server("server", tmp_path / "pw", env, password_only=True) as pw:
            assert pw.token == ""
            # newest first: the stale file, then the password-only server, then the owner
            now = time.time()
            os.utime(runtime / f"jpserver-{owner.pid}.json", (now - 20, now - 20))
            os.utime(runtime / f"jpserver-{pw.pid}.json", (now - 10, now - 10))
            os.utime(dead_file, (now, now))
            # F3: files whose URL can't be parsed (no pid, so only the URL can rule them out), newest of all
            for stem, url in _MALFORMED_URLS.items():
                bad = runtime / f"jpserver-{stem}.json"
                bad.write_text(json.dumps({"url": url, "token": "", "root_dir": str(tmp_path)}), encoding="utf-8")
                os.utime(bad, (now + 10, now + 10))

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


@pytest.mark.parametrize("app", ["server", "lab", "notebook", "nbclassic"])
def test_server_start_on_a_taken_port_is_told_apart(tmp_path, app):
    """F13: the helper retries only when jupyter_server says *its* port is taken, not on any "is not available"."""
    _require_servers()
    module = {"server": "jupyter_server", "lab": "jupyterlab", "notebook": "notebook", "nbclassic": "nbclassic"}[app]
    if importlib.util.find_spec(module) is None:
        require_or_skip("jupyter-servers", f"{module} not importable")
    with socket.socket() as holder:
        holder.bind(("127.0.0.1", 0))
        holder.listen()
        port = holder.getsockname()[1]
        with pytest.raises(_PortTaken, match=re.escape(_port_taken_message(port))):
            with _start_jupyter_server_once(app, tmp_path / "taken" / "root", {"DAVOS_HOME": str(tmp_path / "h")},
                                            port=port):
                pass
    # another start-up failure that says "... is not available": the server's
    # Python stops at start-up (sitecustomize) with such a message
    site_dir = tmp_path / "site"
    site_dir.mkdir()
    (site_dir / "sitecustomize.py").write_text(
        "import os, sys\nsys.stderr.write(\"ERROR: kernel spec 'python3' is not available.\\n\")\n"
        "sys.stderr.flush()\nos._exit(1)\n"
    )
    env = {"DAVOS_HOME": str(tmp_path / "h"), "PYTHONPATH": str(site_dir)}
    with pytest.raises(RuntimeError, match="exited with 1") as excinfo:
        with _start_jupyter_server_once(app, tmp_path / "other" / "root", env):
            pass
    assert "kernel spec 'python3' is not available" in str(excinfo.value)
    assert not isinstance(excinfo.value, _PortTaken), excinfo.value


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


def test_lookup_literal_percent_in_name(tmp_path):
    """Task 4 review I1: the sessions API path is the real path; `100%25.ipynb` is not `100%.ipynb`."""
    _require_servers()
    nb = make_notebook(tmp_path / "root" / "100%25.ipynb")
    make_notebook(tmp_path / "root" / "100%.ipynb")  # the file an unquoted path would name
    with start_jupyter_server("lab", tmp_path / "root", env=_env(tmp_path)) as s:
        kid = open_session(s, "100%25.ipynb")
        res = json.loads(run_in_session_kernel(s, kid, LOOKUP_CELL))
    # a kernel no server owns: step 2, the JPY_SESSION_NAME route
    (tmp_path / "empty-runtime").mkdir()
    env = {k: v for k, v in os.environ.items() if k != "JPY_SESSION_NAME"}
    env |= {"JPY_SESSION_NAME": str(nb), "DAVOS_HOME": str(tmp_path / "home2"),
            "JUPYTER_RUNTIME_DIR": str(tmp_path / "empty-runtime")}
    via_jpy = run_in_kernel(
        "from davos.core.notebook_path import get_notebook_path, running_servers\n"
        "assert running_servers() == []\nprint(get_notebook_path())", env
    ).strip()
    assert res["jpy"] is not None and Path(res["jpy"]).resolve() == nb.resolve()
    assert res["path"] == res["project"] == str(nb.resolve())
    assert via_jpy == res["path"]


def test_lookup_via_tokenless_server(tmp_path):
    """A server without a token (Colab runs one): no Authorization header is sent, the lookup works."""
    _require_servers()
    nb = make_notebook(tmp_path / "root" / "nb.ipynb")
    with start_jupyter_server("server", tmp_path / "root", env=_env(tmp_path), token=None) as s:
        assert s.token == ""
        with urllib.request.urlopen(s.url + "api/sessions", timeout=10) as r:  # no credentials needed
            assert r.status == 200
        kid = open_session(s, "nb.ipynb")
        res = json.loads(run_in_session_kernel(s, kid, LOOKUP_CELL))
    assert res["path"] == str(nb.resolve())


def _write_server_file(path: Path, **info: object) -> Path:
    path.write_text(json.dumps(info))
    return path


def test_running_servers_reads_runtime_dir_files(tmp_path):
    """Review M3: real server files: nbserver/notebook_dir fallback, sock skip, unparsable, dead pid, order."""
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    alive = os.getpid()
    dead = subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True,
                          text=True, check=True).stdout.strip()
    tokens = [secrets.token_hex(16) for _ in range(3)]
    now = time.time()
    files = [
        # (file, info, mtime offset)
        (_write_server_file(runtime / "nbserver-1.json", url="http://localhost:1001/", token=tokens[0],
                            notebook_dir=str(tmp_path / "classic"), pid=alive), 0),
        (_write_server_file(runtime / "jpserver-2.json", url="http://localhost:1002/", token=tokens[1],
                            root_dir=str(tmp_path / "old"), pid=alive, sock=""), -30),
        (_write_server_file(runtime / "jpserver-3.json", url="http://localhost:1003/", token=tokens[2],
                            root_dir=str(tmp_path / "new"), pid=alive), -10),
        (_write_server_file(runtime / "jpserver-4.json", url="", token="", root_dir="/", pid=alive,
                            sock=str(tmp_path / "jupyter.sock")), -5),
        (_write_server_file(runtime / "jpserver-5.json", url="http://localhost:1005/", token="",
                            root_dir="/", pid=int(dead)), -5),
    ]
    (runtime / "jpserver-6.json").write_text('{"url": "http://localhost:1006/", "tok')  # being written
    (runtime / "nbserver-7.json").write_text("[1, 2]")
    for path, offset in files:
        os.utime(path, (now + offset, now + offset))

    servers = running_servers(runtime)
    # jpserver files first (newest first), then nbserver files; sock, dead and unparsable skipped
    assert [(s.url, s.root_dir) for s in servers] == [
        ("http://localhost:1003/", tmp_path / "new"),
        ("http://localhost:1002/", tmp_path / "old"),
        ("http://localhost:1001/", tmp_path / "classic"),
    ]
    assert [s.token for s in servers] == [tokens[2], tokens[1], tokens[0]]
    assert all(s.pid == alive for s in servers)
    assert not any(t in repr(servers) for t in tokens)
    assert running_servers(tmp_path / "no-such-dir") == []
    # read-only: nothing was deleted
    assert len(list(runtime.iterdir())) == 7


class _TricklingServer:
    """Real TCP servers that accept and send an HTTP response one byte per second, never finishing it."""

    def __init__(self, count: int) -> None:
        self.stop = threading.Event()
        self.listeners = []
        for _ in range(count):
            sock = socket.socket()
            sock.bind(("127.0.0.1", 0))
            sock.listen()
            sock.settimeout(0.2)
            self.listeners.append(sock)
            threading.Thread(target=self._accept, args=(sock,), daemon=True).start()

    @property
    def ports(self) -> list[int]:
        return [int(s.getsockname()[1]) for s in self.listeners]

    def _accept(self, listener: socket.socket) -> None:
        while not self.stop.is_set():
            try:
                conn, _ = listener.accept()
            except OSError:
                continue
            threading.Thread(target=self._trickle, args=(conn,), daemon=True).start()

    def _trickle(self, conn: socket.socket) -> None:
        with conn:
            for byte in b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nX-Padding: " + b"a" * 200:
                if self.stop.wait(1.0):
                    return
                try:
                    conn.sendall(bytes([byte]))
                except OSError:
                    return

    def close(self) -> None:
        self.stop.set()
        for sock in self.listeners:
            sock.close()


def test_lookup_budget_is_strict_with_trickling_servers(tmp_path):
    """Review M1: servers that trickle their headers can't stretch the lookup past LOOKUP_BUDGET."""
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    trickling = _TricklingServer(4)
    count = len(trickling.ports)
    try:
        for i, port in enumerate(trickling.ports):
            path = _write_server_file(runtime / f"jpserver-{i}.json", url=f"http://127.0.0.1:{port}/",
                                      token=secrets.token_hex(16), root_dir=str(tmp_path), pid=os.getpid())
            os.utime(path, (time.time() - i, time.time() - i))
        env = {k: v for k, v in os.environ.items() if k != "JPY_SESSION_NAME"}
        env |= {"DAVOS_HOME": str(tmp_path / "home"), "JUPYTER_RUNTIME_DIR": str(runtime)}
        cell = """\
import gc, json, threading, time, warnings
def lookup_threads():
    return [t for t in threading.enumerate() if t.name == 'davos-notebook-lookup']
with warnings.catch_warnings(record=True) as rec:
    warnings.simplefilter('always')
    t0 = time.monotonic()
    import davos
    t1 = time.monotonic()
    from davos.core.notebook_path import LOOKUP_TIMEOUT, get_notebook_path
    try:
        get_notebook_path(refresh=True)
    except Exception as e:
        err = f'{type(e).__name__}: {e}'
    t2 = time.monotonic()
    # every abandoned request's thread ends (and closes its socket) within one LOOKUP_TIMEOUT
    while lookup_threads() and time.monotonic() < t2 + LOOKUP_TIMEOUT:
        time.sleep(0.02)
    threads_end_s = time.monotonic() - t2
    alive = len(lookup_threads())
    gc.collect()
resource = [str(w.message) for w in rec if issubclass(w.category, ResourceWarning)]
print(json.dumps({'import_s': t1 - t0, 'refresh_s': t2 - t1, 'error': err, 'project': davos.config.project.name,
                  'alive': alive, 'threads_end_s': threads_end_s, 'resource_warnings': resource}))
"""
        res = json.loads(run_in_kernel(cell, env, timeout=60))
    finally:
        trickling.close()
    assert res["project"] == "davos-fallback"
    assert res["error"].startswith("ProjectNotebookNotFoundError: ")
    # 2 s + 2 s + the last second of the budget: the 4th server is never asked
    assert "1 not asked: time budget used up" in res["error"], res["error"]
    for elapsed in (res["import_s"], res["refresh_s"]):
        assert LOOKUP_BUDGET - 0.5 < elapsed < LOOKUP_BUDGET + 0.5, res
    # review round 2: no request thread outlives the lookup, no socket is left unclosed
    assert res["alive"] == 0, res
    assert res["resource_warnings"] == [], res


def test_vscode_path_is_resolved(tmp_path):
    """Review M2: the VS Code route resolves symlinks like the other routes."""
    real = tmp_path / "real"
    nb = make_notebook(real / "nb.ipynb")
    (tmp_path / "link").symlink_to(real, target_is_directory=True)
    runtime = tmp_path / "empty-runtime"
    runtime.mkdir()
    env = {k: v for k, v in os.environ.items() if k != "JPY_SESSION_NAME"}
    env |= {"DAVOS_HOME": str(tmp_path / "home"), "JUPYTER_RUNTIME_DIR": str(runtime)}
    cells = [
        f"__vsc_ipynb_file__ = {str(tmp_path / 'link' / 'nb.ipynb')!r}",
        "from davos.core.notebook_path import get_notebook_path\nprint(get_notebook_path(refresh=True))",
    ]
    assert run_in_kernel(cells, env).strip() == str(nb.resolve())


def test_http_debuglevel_does_not_print_the_token(tmp_path):
    """Review round 2: user code that turns on http.client debugging must not make the lookup print the token."""
    _require_servers()
    nb = make_notebook(tmp_path / "root" / "nb.ipynb")
    with start_jupyter_server("lab", tmp_path / "root", env=_env(tmp_path)) as s:
        kid = open_session(s, "nb.ipynb")
        port = s.url.rsplit(":", 1)[1].strip("/")
        setup = (
            "import http.client, threading\n"
            "http.client.HTTPConnection.debuglevel = 1\n"
            # control: debug output of a request made in a thread reaches the captured output
            "def _control():\n"
            f"    c = http.client.HTTPConnection('localhost', {port}, timeout=10)\n"
            "    c.request('GET', '/api/status', headers={'X-Control': 'visible'})\n"
            "    c.getresponse().read()\n"
            "    c.close()\n"
            "_t = threading.Thread(target=_control)\n_t.start()\n_t.join()\n"
        )
        out = run_in_session_kernel(s, kid, [setup, LOOKUP_CELL], include_stderr=True)
    assert "X-Control: visible" in out, out  # the capture sees http.client's debug output
    res = json.loads(next(line for line in out.splitlines() if line.startswith('{"path"')))
    assert res["path"] == res["project"] == str(nb.resolve())
    assert s.token not in out


class _SessionsServer:
    """A real HTTP server on a loopback address answering `GET /api/sessions` with one session; records each request's headers."""

    def __init__(self, family: socket.AddressFamily, address: str, kernel_id: str, path: str) -> None:
        body = json.dumps([{"kernel": {"id": kernel_id}, "path": path}]).encode()
        self.requests: list[dict[str, str]] = []
        requests = self.requests

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 (http.server's name)
                requests.append({"path": self.path, **{k.lower(): v for k, v in self.headers.items()}})
                status = 200 if self.path == "/api/sessions" else 404
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body) if status == 200 else 0))
                self.end_headers()
                if status == 200:
                    self.wfile.write(body)

            def log_message(self, *args: object) -> None:
                pass

        class Server(ThreadingHTTPServer):
            address_family = family

        self.httpd = Server((address, 0), Handler)
        self.port = int(self.httpd.server_address[1])
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.mark.parametrize(
    ("wildcard", "loopback", "family"),
    [("0.0.0.0", "127.0.0.1", socket.AF_INET), ("::", "::1", socket.AF_INET6)],
)
def test_server_on_every_interface_is_asked_on_loopback_without_a_name_lookup(tmp_path, wildcard, loopback, family):
    """Task 4 deferred item: a server listening on every interface is reached without resolving its host name.

    jupyter_server writes the machine's host name into `url` when it listens on
    every interface (`hostname` 0.0.0.0 or ::), and the system resolver can't
    be timed out. Here the URL's host is a name that never resolves (RFC 6761
    `.invalid`); the lookup must still reach the server, on loopback, and still
    send the URL's host and the token to it.
    """
    kid = "4b1c8e0e-6c39-4a8e-9d43-0d7a8e0c5f11"
    token = secrets.token_hex(16)
    server = _SessionsServer(family, loopback, kid, "sub/nb.ipynb")
    try:
        runtime = tmp_path / "runtime"
        runtime.mkdir()
        host = "davos-unresolvable.invalid"
        _write_server_file(runtime / "jpserver-1.json", url=f"http://{host}:{server.port}/", hostname=wildcard,
                           token=token, root_dir=str(tmp_path / "root"), pid=os.getpid())
        (info,) = running_servers(runtime)
        assert info.url == f"http://{host}:{server.port}/"
        assert info.connect_host == loopback
        t0 = time.monotonic()
        path = notebook_from_sessions(info, kid, LOOKUP_TIMEOUT)
        elapsed = time.monotonic() - t0
    finally:
        server.close()
    assert path == str(tmp_path / "root" / "sub" / "nb.ipynb")
    assert elapsed < LOOKUP_TIMEOUT
    (request,) = server.requests
    assert request["path"] == "/api/sessions"
    assert request["host"] == f"{host}:{server.port}"
    assert request["authorization"] == f"token {token}"


def test_running_servers_connect_host_only_for_wildcard_listeners(tmp_path):
    """`connect_host` is set only for a server listening on every interface; other hosts are used as written."""
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    pid = os.getpid()
    cases = {
        "1": ("localhost", "http://localhost:1001/", None),
        "2": ("127.0.0.1", "http://127.0.0.1:1002/", None),
        "3": ("0.0.0.0", "http://machine.example:1003/", "127.0.0.1"),
        "4": ("::", "http://machine.example:1004/", "::1"),
        "5": ("0:0:0:0:0:0:0:0", "http://machine.example:1005/", "::1"),
        "6": (None, "http://localhost:1006/", None),
    }
    now = time.time()
    for n, (hostname, url, _) in cases.items():
        info = {"url": url, "token": "", "root_dir": "/", "pid": pid}
        if hostname is not None:
            info["hostname"] = hostname
        path = _write_server_file(runtime / f"jpserver-{n}.json", **info)
        os.utime(path, (now - int(n), now - int(n)))
    servers = running_servers(runtime)
    assert [(s.url, s.connect_host) for s in servers] == [(url, expected) for _, url, expected in cases.values()]


def test_session_without_file_name_falls_back_to_server_lookup(tmp_path):  # Task 7 (nbclassic)
    """nbclassic opens sessions with an empty name, so jupyter_server sets JPY_SESSION_NAME to the
    notebook's directory plus "/": that names no notebook; the server's session does."""
    _require_servers()
    nb = make_notebook(tmp_path / "root" / "sub" / "nb.ipynb")
    with start_jupyter_server("server", tmp_path / "root", env=_env(tmp_path)) as s:
        body = {"path": "sub/nb.ipynb", "name": "", "type": "notebook", "kernel": {"name": "python3"}}
        kid = str(_api(s, "POST", "api/sessions", body, timeout=120)["kernel"]["id"])
        out = run_in_session_kernel(
            s,
            kid,
            "import os, json, davos\nfrom davos.core.notebook_path import get_notebook_path\n"
            "print(json.dumps([os.environ['JPY_SESSION_NAME'], get_notebook_path(), davos.config.project.name]))",
        )
    jpy, path, project = json.loads(out.strip().splitlines()[-1])
    assert jpy.endswith(os.sep) and Path(jpy).resolve() == nb.parent.resolve(), jpy
    assert path == str(nb.resolve())
    assert project == str(nb.resolve())


@pytest.mark.parametrize("name", ["Console 1", "gone.py"])
def test_console_session_uses_fallback_project_with_one_info_line(tmp_path, name):  # Task 7, review M6 + rereview
    """A JupyterLab console's kernel: jupyter_server sets JPY_SESSION_NAME to "<cwd>/Console 1", which names no
    notebook. `import davos` uses the shared fallback Project, with no warning and one plain info line; the
    notebook lookup says the session is not a notebook. A script run from that console inherits the variable:
    its Project is the script's, with no info line.

    "gone.py" (Z2): a console whose name has a file suffix but names no file. That could be a text notebook
    renamed since its kernel started, so the servers are asked first; the server's session is a console's (type
    "console", no such file), so it is no notebook either."""
    _require_servers()
    (tmp_path / "root").mkdir(parents=True)
    with start_jupyter_server("server", tmp_path / "root", env=_env(tmp_path)) as s:
        body = {"path": "console-1-abc", "name": name, "type": "console", "kernel": {"name": "python3"}}
        kid = str(_api(s, "POST", "api/sessions", body, timeout=120)["kernel"]["id"])
        out = run_in_session_kernel(
            s,
            kid,
            "import os, json, warnings\n"
            "with warnings.catch_warnings(record=True) as rec:\n"
            "    warnings.simplefilter('always')\n"
            "    import davos\n"
            "from davos.core.notebook_path import get_notebook_path\n"
            "try:\n"
            "    found = get_notebook_path()\n"
            "except Exception as e:\n"
            "    found = type(e).__name__ + ': ' + str(e)\n"
            "print(json.dumps([os.environ['JPY_SESSION_NAME'], davos.config.project.name, "
            "[str(w.message) for w in rec], found]))",
            include_stderr=True,
        )
        # a script run from the console (`!python script.py`) inherits JPY_SESSION_NAME; its Project
        # is the script's, and it doesn't print the console's line
        script = tmp_path / "root" / "script.py"
        script.write_text("import os, davos\nprint('SCRIPT', os.environ['JPY_SESSION_NAME'], '|', davos.config.project.name)\n")
        sub = run_in_session_kernel(
            s,
            kid,
            "import subprocess, sys\n"
            f"r = subprocess.run([sys.executable, {str(script)!r}], capture_output=True, text=True)\n"
            "print(r.stdout, end='')\n"
            "print('STDERR', r.stderr.replace(chr(10), ' | '))",
        )
    sub_lines = sub.strip().splitlines()
    script_line = [line for line in sub_lines if line.startswith("SCRIPT ")]
    assert len(script_line) == 1, sub_lines
    jpy_sub, script_project = script_line[0][len("SCRIPT "):].split(" | ")
    assert jpy_sub.endswith(os.sep + name), sub_lines  # inherited
    assert script_project == str(script.resolve()), sub_lines
    assert not [line for line in sub_lines if line.startswith("davos: ")], sub_lines
    assert not [line for line in sub_lines if "Warning" in line], sub_lines
    lines = out.strip().splitlines()
    (result,) = [line for line in lines if line.startswith('["')]
    jpy, project, warned, found = json.loads(result)
    assert not [line for line in lines if "Warning" in line], lines
    assert jpy.endswith(os.sep + name), jpy
    assert project == "davos-fallback"
    assert warned == []
    info = [line for line in lines if line.startswith("davos: ")]
    assert info == [
        "davos: this kernel has no notebook (e.g., it runs a console), so it uses the shared project "
        "'davos-fallback'. To use another one, set davos.project."
    ], lines
    assert found.startswith("ProjectNotebookNotFoundError: This kernel's Jupyter session ("), found
    assert "is not a notebook" in found, found


# Kernel code: import davos as a user's first cell does (JPY_SESSION_NAME kept), recording every warning.
IMPORT_CELL = """\
import json, os, time, warnings
with warnings.catch_warnings(record=True) as _rec:
    warnings.simplefilter('always')
    _t0 = time.monotonic()
    import davos
    _t1 = time.monotonic()
print(json.dumps({'jpy': os.environ.get('JPY_SESSION_NAME'), 'project': davos.config.project.name,
                  'import_s': _t1 - _t0, 'warnings': [str(w.message) for w in _rec]}))
"""
# what davos warns when the default Project is not the notebook's
FALLBACK_WARNINGS = (FAILED, "Falling back to generic default project")


def _last_json(out: str) -> dict[str, object]:
    result = json.loads(out.strip().splitlines()[-1])
    assert isinstance(result, dict), out
    return result


def _fallback_warnings(result: dict[str, object]) -> list[str]:
    warned = result["warnings"]
    assert isinstance(warned, list), result
    return [str(w) for w in warned if any(text in str(w) for text in FALLBACK_WARNINGS)]


def _session_id(server, kernel_id: str) -> str:
    for session in _api(server, "GET", "api/sessions"):
        if session["kernel"]["id"] == kernel_id:
            return str(session["id"])
    raise AssertionError(f"no session for kernel {kernel_id}")


@pytest.mark.parametrize("another_untitled", [False, True], ids=["renamed", "renamed-then-new-untitled"])
def test_notebook_renamed_before_import_davos(tmp_path, another_untitled):
    """X1: JupyterLab's New Notebook makes `Untitled.ipynb` and starts its kernel at once; the user renames it, then
    runs `import davos` (no restart). JPY_SESSION_NAME still names `Untitled.ipynb` (jupyter_server sets it when the
    kernel starts); the server's session has the new path, and davos asks the server first. With `another_untitled`,
    a new `Untitled.ipynb` with its own kernel exists again before that import: it gets its own Project."""
    _require_servers()
    root = tmp_path / "root"
    root.mkdir()
    other = None
    with start_jupyter_server("lab", root, env=_env(tmp_path)) as s:
        # New Notebook: JupyterLab creates the file, then opens a session for it
        assert _api(s, "POST", "api/contents", {"type": "notebook"})["path"] == "Untitled.ipynb"
        kid = open_session(s, "Untitled.ipynb")
        # Rename: the file, then the session's path and name (JupyterLab's setPath, setName)
        sid = _session_id(s, kid)
        _api(s, "PATCH", "api/contents/Untitled.ipynb", {"path": "analysis.ipynb"})
        _api(s, "PATCH", f"api/sessions/{sid}", {"path": "analysis.ipynb"})
        _api(s, "PATCH", f"api/sessions/{sid}", {"name": "analysis.ipynb"})
        if another_untitled:
            assert _api(s, "POST", "api/contents", {"type": "notebook"})["path"] == "Untitled.ipynb"
            other = _last_json(run_in_session_kernel(s, open_session(s, "Untitled.ipynb"), IMPORT_CELL))
        res = _last_json(run_in_session_kernel(s, kid, IMPORT_CELL))
    assert Path(str(res["jpy"])).name == "Untitled.ipynb", res  # the rename doesn't change it
    assert res["project"] == str((root / "analysis.ipynb").resolve()), res
    assert _fallback_warnings(res) == [], res
    if another_untitled:
        assert other is not None
        assert other["project"] == str((root / "Untitled.ipynb").resolve()), other
        assert _fallback_warnings(other) == [], other


# What Jupytext writes into a new py:percent text notebook (Jupytext 1.19.8, the Launcher's "Python - Percent Format").
TEXT_NOTEBOOK = """\
# ---
# jupyter:
#   jupytext:
#     formats: py:percent
#     text_representation:
#       extension: .py
#       format_name: percent
#       format_version: '1.3'
#       jupytext_version: 1.19.8
# ---

"""


def _open_text_notebook_session(server, name: str) -> tuple[str, str]:
    """Open a session for text notebook `name` with the requests the front-end sends; return (kernel id, session id).

    Captured from a real browser: JupyterLab 4.6.7 with Jupytext 1.19.8 (jupyterlab-jupytext 1.4.6) on
    jupyter_server 2.21.2, a new text notebook from Jupytext's Launcher card (tests/browser/test_text_notebooks.py
    drives that run): the session is created with a temporary path and type "file" (JupyterLab sets "notebook" only
    for a `.ipynb` file, `@jupyterlab/docregistry` `Context`), then moved to the file's path, then named.
    """
    body = {"path": str(uuid.uuid4()), "type": "file", "name": name, "kernel": {"name": "python3"}}
    session = _api(server, "POST", "api/sessions", body, timeout=120)
    sid = str(session["id"])
    _api(server, "PATCH", f"api/sessions/{sid}", {"path": name, "id": sid})
    _api(server, "PATCH", f"api/sessions/{sid}", {"name": name, "id": sid})
    return str(session["kernel"]["id"]), sid


@pytest.mark.parametrize("another_untitled", [False, True], ids=["renamed", "renamed-then-new-untitled"])
def test_text_notebook_renamed_before_import_davos(tmp_path, another_untitled):
    """Z2, A1: a new text notebook (`Untitled.py`, a `.py` file opened as a notebook with Jupytext) is renamed to
    `model.py` before `import davos`. The sessions are opened and moved with the requests JupyterLab sends (see
    `_open_text_notebook_session`): type "file". JPY_SESSION_NAME still names `Untitled.py`, which no longer
    exists; that is no console, so the servers are asked, and their session (type "file", an existing file) names
    `model.py`. With `another_untitled`, a new `Untitled.py` with its own kernel exists again before that import:
    each notebook gets its own Project. tests/browser/test_text_notebooks.py runs this in real JupyterLab."""
    _require_servers()
    root = tmp_path / "root"
    root.mkdir()
    other = None
    with start_jupyter_server("lab", root, env=_env(tmp_path)) as s:
        (root / "Untitled.py").write_text(TEXT_NOTEBOOK)
        kid, sid = _open_text_notebook_session(s, "Untitled.py")
        # Rename (the file browser): the file, then the session's path and name, as JupyterLab sends them
        _api(s, "PATCH", "api/contents/Untitled.py", {"path": "model.py"})
        _api(s, "PATCH", f"api/sessions/{sid}", {"path": "model.py", "id": sid})
        _api(s, "PATCH", f"api/sessions/{sid}", {"name": "model.py", "id": sid})
        assert [(x["path"], x["type"]) for x in _api(s, "GET", "api/sessions")] == [("model.py", "file")]
        if another_untitled:
            (root / "Untitled.py").write_text(TEXT_NOTEBOOK)
            other = _last_json(run_in_session_kernel(s, _open_text_notebook_session(s, "Untitled.py")[0], IMPORT_CELL))
        res = _last_json(run_in_session_kernel(s, kid, IMPORT_CELL))
    assert Path(str(res["jpy"])).name == "Untitled.py", res  # the rename doesn't change it
    assert res["project"] == str((root / "model.py").resolve()), res
    assert _fallback_warnings(res) == [], res
    if another_untitled:
        assert other is not None
        assert other["project"] == str((root / "Untitled.py").resolve()), other
        assert _fallback_warnings(other) == [], other


@pytest.mark.parametrize("case", ["text-notebook", "text-notebook-renamed", "text-notebook-renamed-name-reused", "ipynb"])
def test_notebook_moved_outside_jupyter_is_named_in_the_warning(tmp_path, case):
    """M1: a notebook open in JupyterLab is moved (`mv` in a terminal, `git checkout`) before `import davos`. Its
    session still names the old path. A text notebook's session (type "file", opened with the requests JupyterLab
    sends: `_open_text_notebook_session`) is no console's, so davos must not call the kernel a console's: like a
    `.ipynb` notebook's ("ipynb", the control), `import davos` warns that the notebook's file does not exist and
    uses davos-fallback, with no console line. "text-notebook-renamed": `Untitled.py` was renamed to `model.py` in
    JupyterLab first, so JPY_SESSION_NAME still names `Untitled.py`; the warning names the file the server's
    session names, `model.py`. "text-notebook-renamed-name-reused": then a new `Untitled.py` exists too, which
    JPY_SESSION_NAME names; it is another notebook, so its Project isn't used."""
    _require_servers()
    root = tmp_path / "root"
    root.mkdir()
    with start_jupyter_server("lab", root, env=_env(tmp_path)) as s:
        if case == "ipynb":
            name = "analysis.ipynb"
            make_notebook(root / name)
            kid = open_session(s, name)
        else:
            (root / "Untitled.py").write_text(TEXT_NOTEBOOK)
            kid, sid = _open_text_notebook_session(s, "Untitled.py")
            name = "Untitled.py"
            if case.startswith("text-notebook-renamed"):
                name = "model.py"
                _api(s, "PATCH", "api/contents/Untitled.py", {"path": name})
                _api(s, "PATCH", f"api/sessions/{sid}", {"path": name, "id": sid})
                _api(s, "PATCH", f"api/sessions/{sid}", {"name": name, "id": sid})
        # moved outside Jupyter: the server's session keeps the old path
        (root / name).rename(root / f"moved{Path(name).suffix}")
        if case == "text-notebook-renamed-name-reused":
            (root / "Untitled.py").write_text(TEXT_NOTEBOOK)
        session_type = "notebook" if case == "ipynb" else "file"
        assert [(x["path"], x["type"]) for x in _api(s, "GET", "api/sessions")] == [(name, session_type)]
        out = run_in_session_kernel(s, kid, IMPORT_CELL)
    res = _last_json(out)
    expected_jpy = "analysis.ipynb" if case == "ipynb" else "Untitled.py"
    assert Path(str(res["jpy"])).name == expected_jpy, res
    assert res["project"] == "davos-fallback", res
    missing = str((root / name).resolve())
    assert _fallback_warnings(res) == [
        f"The file for the default project {missing!r} does not exist. Falling back to generic default project"
    ], res
    assert not [line for line in out.splitlines() if line.startswith("davos: ")], out  # no console line


def test_vscode_notebook_on_a_jupyter_server(tmp_path):
    """X1: VS Code's Jupyter extension, with a kernel from a Jupyter server, opens the session with a made-up path
    and name (vscode-jupyter jupyterKernelSessionFactory.ts: `<name>-jvsc-<uuid><uuid>.ipynb`, `<name>-<uuid>.ipynb`),
    so neither JPY_SESSION_NAME nor the server's session names a file; its start-up code sets
    `__vsc_ipynb_file__` to the notebook's real path (kernel.ts) before any user cell."""
    _require_servers()
    root = tmp_path / "root"
    nb = make_notebook(root / "mynb.ipynb")
    ids = [str(uuid.uuid4()) for _ in range(3)]
    with start_jupyter_server("lab", root, env=_env(tmp_path)) as s:
        kid = open_session(s, f"mynb-jvsc-{ids[0]}{ids[1]}.ipynb", name=f"mynb-{ids[2]}.ipynb")
        res = _last_json(run_in_session_kernel(s, kid, [f"__vsc_ipynb_file__ = {str(nb)!r}", IMPORT_CELL]))
    assert Path(str(res["jpy"])).name == f"mynb-{ids[2]}.ipynb", res
    assert res["project"] == str(nb.resolve()), res
    assert _fallback_warnings(res) == [], res


def test_server_serving_the_kernels_folder_is_asked_first(tmp_path):
    """X1: davos asks the servers before it uses JPY_SESSION_NAME. A listed server that never answers (e.g., one
    suspended with Ctrl-Z in its terminal) must not make every `import davos` wait LOOKUP_TIMEOUT: the servers whose
    root holds the kernel's working directory (the notebook's folder) are asked first."""
    _require_servers()
    nb = make_notebook(tmp_path / "root" / "nb.ipynb")
    trickling = _TricklingServer(1)
    try:
        with start_jupyter_server("lab", tmp_path / "root", env=_env(tmp_path)) as s:
            kid = open_session(s, "nb.ipynb")
            (port,) = trickling.ports
            info = _write_server_file(s.runtime_dir / "jpserver-trickling.json", url=f"http://127.0.0.1:{port}/",
                                      token=secrets.token_hex(16), root_dir=str(tmp_path / "elsewhere"),
                                      pid=os.getpid())
            now = time.time()
            os.utime(info, (now + 10, now + 10))
            # the server that never answers is listed first (newest file)
            assert [srv.url for srv in running_servers(s.runtime_dir)] == [f"http://127.0.0.1:{port}/", s.url]
            res = _last_json(run_in_session_kernel(s, kid, IMPORT_CELL))
    finally:
        trickling.close()
    assert res["project"] == str(nb.resolve()), res
    assert _fallback_warnings(res) == [], res
    assert float(str(res["import_s"])) < LOOKUP_TIMEOUT, res


@pytest.mark.skipif(os.name == "nt", reason="SIGSTOP is POSIX-only (Windows support is a later milestone)")
@pytest.mark.parametrize("owner", ["older", "newer"])
def test_kernels_own_server_is_asked_first(tmp_path, owner):
    """Y2: two servers over the same folder (e.g., two `jupyter lab` started from the home folder), and the one that
    didn't start the kernel is suspended (Ctrl-Z in its terminal). The server that started the kernel is the
    kernel's parent process: it is asked first, so `import davos` doesn't wait for the other one."""
    _require_servers()
    root = tmp_path / "root"
    nb = make_notebook(root / "nb.ipynb")
    env = _env(tmp_path)
    with start_jupyter_server("lab", root, env) as older, start_jupyter_server("lab", root, env) as newer:
        # `jupyter server list` order: the newer one's file first
        now = time.time()
        os.utime(newer.runtime_dir / f"jpserver-{newer.pid}.json", (now + 10, now + 10))
        assert [srv.url for srv in running_servers(older.runtime_dir)] == [newer.url, older.url]
        own, other = (older, newer) if owner == "older" else (newer, older)
        kid = open_session(own, "nb.ipynb")
        # the premise: a server-started kernel's parent is the server
        assert int(run_in_session_kernel(own, kid, "import os\nprint(os.getppid())").strip()) == own.pid
        os.kill(other.pid, signal.SIGSTOP)
        try:
            res = _last_json(run_in_session_kernel(own, kid, IMPORT_CELL))
        finally:
            os.kill(other.pid, signal.SIGCONT)
    assert res["project"] == str(nb.resolve()), res
    assert _fallback_warnings(res) == [], res
    assert float(str(res["import_s"])) < LOOKUP_TIMEOUT, res


# Kernel code: import davos as a user's first cell does, then forget JPY_SESSION_NAME and look the notebook up again
# (so only the servers can name it), recording the import's warnings and the lookup's result or failure.
IMPORT_THEN_LOOKUP_CELL = """\
import json, os, warnings
with warnings.catch_warnings(record=True) as _rec:
    warnings.simplefilter('always')
    import davos
from davos.core.notebook_path import get_notebook_path
os.environ.pop('JPY_SESSION_NAME', None)
try:
    _found = get_notebook_path(refresh=True)
except Exception as e:
    _found = type(e).__name__ + ': ' + str(e)
print(json.dumps({'project': davos.config.project.name, 'warnings': [str(w.message) for w in _rec], 'found': _found}))
"""


@pytest.mark.skipif(sys.platform not in ("linux", "darwin"), reason="the start-time check runs on Linux and macOS only")
def test_kernels_own_server_whose_file_predates_its_process(tmp_path):
    """Z1: on Linux a process's start time is computed from the boot time, which moves when the wall clock is stepped
    (a Linux VM resumed after a pause, a board that sets its clock after boot); the server file's mtime doesn't. After
    a forward step of 10 minutes, the kernel's own running server looks as if it started 600 s after it wrote its
    file. Simulated here by setting the file's mtime back 600 s, after a notebook was renamed (so JPY_SESSION_NAME is
    stale and only the server knows the notebook).

    Linux: the kernel's parent is still used when it listens on the file's port (it is then the server that serves
    that port; `_linux_listens_on`), so the server is asked and the notebook gets its new name's Project. macOS: the start time is recorded when the process starts and
    doesn't move with the clock, so such a file can only be one that outlived another process with that pid: it is
    skipped, as for any server, and the lookup's message says a file was skipped as stale, not "none running"."""
    _require_servers()
    root = tmp_path / "root"
    root.mkdir()
    with start_jupyter_server("lab", root, env=_env(tmp_path)) as s:
        assert _api(s, "POST", "api/contents", {"type": "notebook"})["path"] == "Untitled.ipynb"
        kid = open_session(s, "Untitled.ipynb")
        sid = _session_id(s, kid)
        _api(s, "PATCH", "api/contents/Untitled.ipynb", {"path": "analysis.ipynb"})
        _api(s, "PATCH", f"api/sessions/{sid}", {"path": "analysis.ipynb"})
        _api(s, "PATCH", f"api/sessions/{sid}", {"name": "analysis.ipynb"})
        # the premise: a server-started kernel's parent is the server
        assert int(run_in_session_kernel(s, kid, "import os\nprint(os.getppid())").strip()) == s.pid
        info = s.runtime_dir / f"jpserver-{s.pid}.json"
        back = time.time() - 600
        os.utime(info, (back, back))
        res = _last_json(run_in_session_kernel(s, kid, IMPORT_THEN_LOOKUP_CELL))
    nb = str((root / "analysis.ipynb").resolve())
    if sys.platform == "linux":
        assert res["project"] == nb, res
        assert _fallback_warnings(res) == [], res
        assert res["found"] == nb, res
    else:
        assert res["project"] == "davos-fallback", res
        assert _fallback_warnings(res) == [
            f"The file for the default project {str((root / 'Untitled.ipynb').resolve())!r} does not exist. "
            "Falling back to generic default project"
        ], res
        found = str(res["found"])
        assert found.startswith("ProjectNotebookNotFoundError: "), res
        assert "(none running)" not in found, res
        assert (f"Jupyter servers in {s.runtime_dir} (none asked; skipped 1 server file as stale: its pid is not the "
                "process that wrote it)") in found, res


class _RecordingServer:
    """A real HTTP server that answers every GET with an empty sessions list and records its path and Authorization."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str | None]] = []
        recorded = self.requests

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 (http.server's name)
                recorded.append((self.path, self.headers.get("Authorization")))
                body = b"[]"
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: object) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def _wait_for_zombie(pid: int, timeout: float = 30) -> None:
    """Wait until process `pid` has exited but is not reaped (`ps` state Z)."""
    deadline = time.monotonic() + timeout
    while True:
        state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True,
                               check=False).stdout.strip()
        if state.startswith("Z"):
            return
        assert time.monotonic() < deadline, f"process {pid} is not a zombie: {state!r}"
        time.sleep(0.05)


@pytest.mark.skipif(os.name == "nt", reason="zombies are POSIX-only (Windows support is a later milestone)")
def test_token_is_never_sent_for_a_stale_server_file(tmp_path):
    """Y2: a server file outlives its server after a crash, or a reboot that keeps the runtime dir; its port may
    now be anyone's. Stale files point at a real HTTP listener that records every request: one whose pid no
    longer exists, one whose process has exited but isn't reaped yet (a zombie), and one whose pid now belongs to
    a process that started after the file was written (the pid was reused). None of their tokens may arrive.
    A live server's file (this test process, which started the kernel) pointing at the same listener is the
    control: the kernel does ask it, with its token."""
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    listener = _RecordingServer()
    gone = subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True, text=True,
                          check=True)
    zombie = subprocess.Popen([sys.executable, "-c", "pass"])
    reused = None
    try:
        # wait for it to exit; nothing reaps it until `zombie.wait()`
        _wait_for_zombie(zombie.pid)
        tokens = {name: secrets.token_hex(16) for name in ("live", "gone", "zombie", "reused")}
        now = time.time()
        files = {
            "live": (os.getpid(), now),
            "gone": (int(gone.stdout), now + 10),
            "zombie": (zombie.pid, now + 20),
        }
        # written an hour ago (before a reboot); its pid now names a process started just now
        reused = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
        files["reused"] = (reused.pid, now - 3600)
        for name, (pid, mtime) in files.items():
            # one listener, a URL per file (servers are told apart by URL)
            path = _write_server_file(runtime / f"jpserver-{name}.json", url=f"{listener.url}{name}/", token=tokens[name],
                                      root_dir=str(tmp_path / name), pid=pid)
            os.utime(path, (mtime, mtime))
        listed = running_servers(runtime)
        env = {k: v for k, v in os.environ.items() if k != "JPY_SESSION_NAME"}
        env |= {"DAVOS_HOME": str(tmp_path / "home"), "JUPYTER_RUNTIME_DIR": str(runtime)}
        res = json.loads(run_in_kernel(LOOKUP_CELL.replace("_path = get_notebook_path(refresh=True)", "_path = None"),
                                       env))
    finally:
        listener.close()
        zombie.wait()
        if reused is not None:
            reused.kill()
            reused.wait()
    # only the live server was asked
    assert listener.requests == [("/live/api/sessions", f"token {tokens['live']}")], listener.requests
    assert [s.token for s in listed] == [tokens["live"]]
    assert res["project"] == "davos-fallback", res
    # the lookup's message counts the two files skipped as stale (Z1); the gone pid's file is no running server
    failed = [str(w) for w in res["warnings"] if FAILED in str(w)]
    assert len(failed) == 1, res
    assert "skipped 2 server files as stale: their pids are not the processes that wrote them)" in failed[0], res


# A kernel's parent that is no Jupyter server (as nbclient, VS Code or a wrapping kernelspec): it writes a server file
# with its own pid, as if a server with that pid had written it before a reboot, sets its mtime back past the slack,
# then starts a kernel that imports davos and prints the result. argv: runtime dir, listener URL, token, DAVOS_HOME.
_NON_SERVER_PARENT = """\
import json, os, queue, sys, time
from jupyter_client.manager import start_new_kernel
runtime, url, token, home = sys.argv[1:]
path = os.path.join(runtime, f'jpserver-{os.getpid()}.json')
with open(path, 'w') as f:
    json.dump({'url': url, 'token': token, 'root_dir': runtime, 'pid': os.getpid()}, f)
back = time.time() - 600
os.utime(path, (back, back))
env = {k: v for k, v in os.environ.items() if k != 'JPY_SESSION_NAME'}
env.update(JUPYTER_RUNTIME_DIR=runtime, DAVOS_HOME=home)
km, kc = start_new_kernel(kernel_name='python3', env=env)
try:
    msg_id = kc.execute(sys.stdin.read())
    out = []
    deadline = time.monotonic() + 120
    while True:
        msg = kc.get_iopub_msg(timeout=max(deadline - time.monotonic(), 0.01))
        if msg['parent_header'].get('msg_id') != msg_id:
            continue
        if msg['msg_type'] == 'stream' and msg['content']['name'] == 'stdout':
            out.append(msg['content']['text'])
        elif msg['msg_type'] == 'error':
            raise RuntimeError('\\n'.join(msg['content']['traceback']))
        elif msg['msg_type'] == 'status' and msg['content']['execution_state'] == 'idle':
            break
finally:
    kc.stop_channels()
    km.shutdown_kernel(now=True)
print(json.dumps({'parent': os.getpid(), 'lines': ''.join(out).strip().splitlines()}))
"""


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux-only check")
def test_token_is_never_sent_for_a_non_server_parents_stale_file(tmp_path):
    """Review 8 follow-up: on Linux, the start-time check is skipped for the kernel's parent only if the parent
    listens on the file's port. Here the kernel's parent is no server (it starts the kernel as nbclient does) and
    its pid matches a stale token file, left as if from before a reboot, whose port another process (a real HTTP
    listener that records every request) listens on now. The parent doesn't listen on that port, so the file is
    skipped as stale: no request may arrive, and the lookup falls back, counting the stale file."""
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    listener = _RecordingServer()
    token = secrets.token_hex(16)
    cell = ("import os\nprint(json.dumps({'ppid': os.getppid()}))\n"
            + LOOKUP_CELL.replace("_path = get_notebook_path(refresh=True)", "_path = None"))
    try:
        r = subprocess.run([sys.executable, "-c", _NON_SERVER_PARENT, str(runtime), listener.url, token,
                            str(tmp_path / "home")], input="import json\n" + cell, capture_output=True, text=True,
                           timeout=300, check=False)
    finally:
        listener.close()
    assert r.returncode == 0, r.stdout + r.stderr
    res = json.loads(r.stdout.strip().splitlines()[-1])
    # the premise: the kernel's parent is the process whose pid the file names
    assert json.loads(res["lines"][0])["ppid"] == res["parent"], res
    kernel = json.loads(res["lines"][-1])
    assert listener.requests == [], listener.requests
    assert kernel["project"] == "davos-fallback", res
    failed = [str(w) for w in kernel["warnings"] if FAILED in str(w)]
    assert len(failed) == 1, res
    assert (f"Jupyter servers in {runtime} (none asked; skipped 1 server file as stale: its pid is not the process "
            "that wrote it)") in failed[0], res


@pytest.mark.skipif(os.name == "nt", reason="os.kill(pid, 0) is POSIX-only (Windows support is a later milestone)")
@pytest.mark.skipif(getattr(os, "geteuid", lambda: -1)() == 0,
                    reason="run as root, os.kill(1, 0) succeeds: pid 1 is then this user's process, not another user's")
def test_token_is_never_sent_for_another_users_process(tmp_path):
    """Z4: a server writes its file into this user's runtime dir, so it runs as this user. A file whose pid belongs to
    another user's process (`os.kill(pid, 0)` raises PermissionError) outlived its server, e.g. after a reboot that
    kept the runtime dir; on Linux with /proc mounted `hidepid`, that process's start can't even be read, so the
    start-time check can't tell. A file written just now with pid 1 (init or launchd, root's) points at a real
    HTTP listener that records every request: none may arrive, and the lookup's message counts the skipped file."""
    with pytest.raises(PermissionError):
        os.kill(1, 0)  # the premise: pid 1 is another user's process
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    listener = _RecordingServer()
    try:
        _write_server_file(runtime / "jpserver-1.json", url=listener.url, token=secrets.token_hex(16),
                           root_dir=str(tmp_path), pid=1)
        listed = running_servers(runtime)
        env = {k: v for k, v in os.environ.items() if k != "JPY_SESSION_NAME"}
        env |= {"DAVOS_HOME": str(tmp_path / "home"), "JUPYTER_RUNTIME_DIR": str(runtime)}
        res = json.loads(run_in_kernel(LOOKUP_CELL.replace("_path = get_notebook_path(refresh=True)", "_path = None"),
                                       env))
    finally:
        listener.close()
    assert listener.requests == [], listener.requests
    assert listed == []
    assert res["project"] == "davos-fallback", res
    failed = [str(w) for w in res["warnings"] if FAILED in str(w)]
    assert len(failed) == 1, res
    # O1: the message names the reason (the pid is another user's process), not a reused pid
    assert (f"Jupyter servers in {runtime} (none asked; skipped 1 server file as stale: its pid is another user's "
            "process)") in failed[0], res


@pytest.mark.skipif(sys.platform not in ("linux", "darwin"), reason="the start-time check runs on Linux and macOS only")
def test_token_is_never_sent_for_a_server_file_without_a_pid(tmp_path):
    """Review 12, M1: a server file with a token and no pid (no "pid" key, or "pid": null: a leftover or hand-made
    file; every Jupyter server writes its pid) is skipped, as `jupyter server list` skips it: nothing shows that its
    server is running, so whatever listens on its URL must not get the token. Both point at a real HTTP listener that
    records every request: none may arrive. A token-less file without a pid is still listed (nothing secret is sent).
    The lookup's message counts the skipped files, next to a stale one (its pid reused)."""
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    listener = _RecordingServer()
    reused = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    try:
        _write_server_file(runtime / "jpserver-no-pid.json", url=f"{listener.url}no-pid/",
                           token=secrets.token_hex(16), root_dir=str(tmp_path))
        _write_server_file(runtime / "jpserver-null-pid.json", url=f"{listener.url}null-pid/",
                           token=secrets.token_hex(16), root_dir=str(tmp_path), pid=None)
        listed = running_servers(runtime)
        assert listed == [], listed
        path = _write_server_file(runtime / "jpserver-reused.json", url=f"{listener.url}reused/",
                                  token=secrets.token_hex(16), root_dir=str(tmp_path), pid=reused.pid)
        back = time.time() - 3600
        os.utime(path, (back, back))
        env = {k: v for k, v in os.environ.items() if k != "JPY_SESSION_NAME"}
        env |= {"DAVOS_HOME": str(tmp_path / "home"), "JUPYTER_RUNTIME_DIR": str(runtime)}
        res = json.loads(run_in_kernel(LOOKUP_CELL.replace("_path = get_notebook_path(refresh=True)", "_path = None"),
                                       env))
        # control: the same file without a token is listed (no pid to check, but nothing to protect)
        no_token = runtime / "tokenless"
        no_token.mkdir()
        _write_server_file(no_token / "jpserver-1.json", url=f"{listener.url}tokenless/", token="",
                           root_dir=str(tmp_path))
        assert [s.url for s in running_servers(no_token)] == [f"{listener.url}tokenless/"]
    finally:
        listener.close()
        reused.kill()
        reused.wait()
    assert listener.requests == [], listener.requests
    assert res["project"] == "davos-fallback", res
    failed = [str(w) for w in res["warnings"] if FAILED in str(w)]
    assert len(failed) == 1, res
    assert (f"Jupyter servers in {runtime} (none asked; skipped 1 server file as stale: its pid is not the process "
            "that wrote it; skipped 2 server files that have a token but no pid)") in failed[0], res


@pytest.mark.skipif(sys.platform not in ("linux", "darwin"), reason="the start-time check runs on Linux and macOS only")
@pytest.mark.skipif(getattr(os, "geteuid", lambda: -1)() == 0,
                    reason="run as root, os.kill(1, 0) succeeds: pid 1 is then this user's process, not another user's")
def test_stale_server_files_are_counted_by_reason(tmp_path):
    """O1: stale token files skipped for different reasons are counted by reason: two whose pid is another user's
    process (pid 1, root's; with /proc mounted `hidepid`, such a process can't even be seen) and one whose pid was
    reused (written an hour ago; the pid now names a process started just now). All point at a real HTTP listener
    that records every request: none may arrive."""
    with pytest.raises(PermissionError):
        os.kill(1, 0)  # the premise: pid 1 is another user's process
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    listener = _RecordingServer()
    reused = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    try:
        for name in ("root-a", "root-b"):
            _write_server_file(runtime / f"jpserver-{name}.json", url=f"{listener.url}{name}/",
                               token=secrets.token_hex(16), root_dir=str(tmp_path), pid=1)
        path = _write_server_file(runtime / "jpserver-reused.json", url=f"{listener.url}reused/",
                                  token=secrets.token_hex(16), root_dir=str(tmp_path), pid=reused.pid)
        back = time.time() - 3600
        os.utime(path, (back, back))
        env = {k: v for k, v in os.environ.items() if k != "JPY_SESSION_NAME"}
        env |= {"DAVOS_HOME": str(tmp_path / "home"), "JUPYTER_RUNTIME_DIR": str(runtime)}
        res = json.loads(run_in_kernel(LOOKUP_CELL.replace("_path = get_notebook_path(refresh=True)", "_path = None"),
                                       env))
    finally:
        listener.close()
        reused.kill()
        reused.wait()
    assert listener.requests == [], listener.requests
    assert res["project"] == "davos-fallback", res
    failed = [str(w) for w in res["warnings"] if FAILED in str(w)]
    assert len(failed) == 1, res
    assert (f"Jupyter servers in {runtime} (none asked; skipped 3 server files as stale: 2 whose pids are other "
            "users' processes, 1 whose pid is not the process that wrote it)") in failed[0], res


# Kernel code: import davos as a user's first cell does, recording every warning, then the lookup's message.
IMPORT_AND_LOOKUP_CELL = """\
import json, warnings
with warnings.catch_warnings(record=True) as _rec:
    warnings.simplefilter('always')
    import davos
from davos.core.notebook_path import get_notebook_path
try:
    _found = get_notebook_path()
except Exception as e:
    _found = type(e).__name__ + ': ' + str(e)
print(json.dumps({'project': davos.config.project.name, 'warnings': [str(w.message) for w in _rec], 'found': _found}))
"""


@pytest.mark.skipif(os.name == "nt", reason="the stale-file checks are POSIX-only (Windows support is a later milestone)")
@pytest.mark.parametrize("server", ["stale-file", "password-only"])
def test_renamed_text_notebook_name_when_no_server_can_be_asked(tmp_path, server):
    """A3: JPY_SESSION_NAME names a missing file with a suffix (`gone.py`: a text notebook renamed since its kernel
    started, or a console), and no server can say which: davos can't tell, so it doesn't call the kernel a console's.
    `import davos` uses davos-fallback with the lookup's usual warning, which says what was tried, and prints no
    console line.

    "stale-file": the only server file has a token and was written an hour ago (before a reboot); its pid now names a
    process started just now, and its port a real HTTP listener that records every request. It is skipped as stale
    (no request arrives), and the message counts it. "password-only": a real Jupyter server that only a password
    opens (its file has no token): it is asked and refuses, so it has no session for the kernel."""
    if server == "password-only":
        _require_servers()
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    gone = str((cwd / "gone.py").resolve())
    env = {k: v for k, v in os.environ.items() if k != "JPY_SESSION_NAME"}
    env |= {"DAVOS_HOME": str(tmp_path / "home"), "JPY_SESSION_NAME": gone}
    if server == "stale-file":
        runtime = tmp_path / "runtime"
        runtime.mkdir()
        listener = _RecordingServer()
        reused = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
        try:
            path = _write_server_file(runtime / "jpserver-old.json", url=listener.url, token=secrets.token_hex(16),
                                      root_dir=str(cwd), pid=reused.pid)
            back = time.time() - 3600
            os.utime(path, (back, back))
            out = run_in_kernel(IMPORT_AND_LOOKUP_CELL, env | {"JUPYTER_RUNTIME_DIR": str(runtime)}, cwd=cwd)
        finally:
            listener.close()
            reused.kill()
            reused.wait()
        assert listener.requests == [], listener.requests
        servers = (f"Jupyter servers in {runtime} (none asked; skipped 1 server file as stale: its pid is not the "
                   "process that wrote it)")
    else:
        root = tmp_path / "root"
        with start_jupyter_server("server", root, env=_env(tmp_path), password_only=True) as s:
            out = run_in_kernel(IMPORT_AND_LOOKUP_CELL, env | {"JUPYTER_RUNTIME_DIR": str(s.runtime_dir)}, cwd=cwd)
        servers = f"sessions of the Jupyter servers in {s.runtime_dir} (asked {s.url}: no session for kernel "
    lines = out.strip().splitlines()
    res = json.loads(lines[-1])
    assert res["project"] == "davos-fallback", out
    assert not [line for line in lines if line.startswith("davos: ")], out  # no console line
    expected = (f"Could not find the notebook for this kernel. Tried: {servers}" if server == "stale-file"
                else "Could not find the notebook for this kernel. Tried: ")
    failed = [str(w) for w in res["warnings"] if FAILED in str(w)]
    assert len(failed) == 1, out
    assert f"(ProjectNotebookNotFoundError: {expected}" in failed[0], failed
    assert servers in failed[0], failed
    assert f"JPY_SESSION_NAME (names no file: {gone!r})" in failed[0], failed
    assert "is not a notebook" not in res["found"], res
    assert res["found"].startswith(f"ProjectNotebookNotFoundError: {expected}"), res
