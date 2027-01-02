"""Plain helper functions shared by the engine tests."""

from __future__ import annotations

import builtins
import contextlib
import hashlib
import io
import json
import os
import queue
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, NoReturn

import pytest
from jupyter_client import BlockingKernelClient
from jupyter_client.manager import KernelManager, start_new_kernel

REPO = Path(__file__).resolve().parents[2]


def run_installer(cmd: Sequence[str], **kwargs: Any) -> None:
    """Run a pip, uv or conda command; if it fails, so does the test, with everything the command printed."""
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, check=False, **kwargs)
    assert r.returncode == 0, f"{' '.join(cmd)} exited with {r.returncode}:\n{r.stdout}"


def build_davos_wheel(folder: Path) -> Path:
    """Build a wheel of the working tree's davos, as it is now, in `folder` (see the `davos_wheel` fixture)."""
    source = folder / "source"
    shutil.copytree(REPO / "davos", source / "davos", ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("pyproject.toml", "README.md", "LICENSE"):
        shutil.copy2(REPO / name, source)
    run_installer([sys.executable, "-m", "pip", "wheel", "--disable-pip-version-check", "--no-deps",
                   "--wheel-dir", str(folder / "dist"), str(source)])
    (wheel,) = (folder / "dist").iterdir()
    return wheel


def create_conda_env(exe: Path, prefix: Path, specs: Sequence[str]) -> None:
    """Create a conda-forge environment at `prefix` with `exe` (conda or mamba), as davos does.

    Like a davos Project, it is not registered in ~/.conda/environments.txt
    (no entry is written; conda still touches the file, see conda.py
    `CONDA_SET_ENV`): `CONDA_REGISTER_ENVS=false`, and for mamba (which
    registers every environment it `create`s, whatever the setting)
    `install` into a prepared empty environment.
    """
    from davos.core.installers.conda import CONDA_SET_ENV

    mamba = Path(exe).name.lower().startswith("mamba")
    if mamba:
        (prefix / "conda-meta").mkdir(parents=True)
        (prefix / "conda-meta" / "history").touch()
    run_installer(
        [str(exe), "install" if mamba else "create", "--prefix", str(prefix), "--yes", "--quiet",
         "--override-channels", "--channel", "conda-forge", *specs],
        env={**os.environ, **CONDA_SET_ENV},
    )


# The tool names `require_or_skip` and `DAVOS_REQUIRE_TOOLS` know.
# "github-api": a GitHub token in GITHUB_TOKEN (tests that read GitHub's API);
# "jupytext": Jupytext with its JupyterLab extension (the text-notebook browser tests)
KNOWN_TOOLS = ("uv", "conda", "mamba", "jupyter-servers", "chromium", "colab-kernel", "github-api", "jupytext")


def require_or_skip(tool: str, reason: str) -> NoReturn:
    """Skip the calling test because `tool` is missing, or fail if CI requires `tool`.

    `DAVOS_REQUIRE_TOOLS` is a comma-separated list of names from `KNOWN_TOOLS`
    that must be present: for those a missing tool is a failure, not a skip.
    An unknown name (in the variable or as `tool`) always fails, so a typo
    cannot silently turn enforcement off.
    """
    required = {t.strip() for t in os.environ.get("DAVOS_REQUIRE_TOOLS", "").split(",") if t.strip()}
    unknown = sorted(({tool} | required) - set(KNOWN_TOOLS))
    if unknown:
        pytest.fail(
            f"unknown tool name(s) {unknown} (DAVOS_REQUIRE_TOOLS or require_or_skip); known: {list(KNOWN_TOOLS)}"
        )
    if tool in required:
        pytest.fail(f"{tool} is required (DAVOS_REQUIRE_TOOLS) but is not installed: {reason}")
    pytest.skip(f"{tool} is not installed: {reason}")


class KernelStderr:
    """A kernel process's own stderr (its log) in a temporary file: off the terminal, attached to errors.

    pytest runs with `--capture=no`, so a kernel started with the test
    process's stderr would print its log (e.g. ipykernel's "Kernel is running
    over TCP without encryption" warning, debugpy's frozen-modules note) into
    the test output. Pass `file` as `stderr=` to `start_new_kernel` (forwarded
    to `Popen` by jupyter_client's provisioner, and kept for restarts); cell
    output is unaffected (it arrives over the kernel's iopub channel). Use
    `attached()` around the code that talks to the kernel: an exception
    leaving it gets the log as a note.
    """

    NOTE_HEADER = "kernel log (stderr of the kernel process):\n"

    def __init__(self) -> None:
        self.file = tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace")

    def text(self) -> str:
        """Everything the kernel process wrote to its stderr so far."""
        self.file.flush()
        self.file.seek(0)
        return self.file.read().strip()

    def attach_to(self, error: BaseException) -> None:
        text = self.text()
        if text:
            error.add_note(self.NOTE_HEADER + text)

    @contextlib.contextmanager
    def attached(self) -> Iterator[None]:
        try:
            yield
        except Exception as e:
            self.attach_to(e)
            raise

    def close(self) -> None:
        self.file.close()


@contextlib.contextmanager
def _started_kernel(kernel_name: str, env: Mapping[str, str], cwd: Path | None = None) -> Iterator[tuple[Any, Any]]:
    """Start a real kernel (`start_new_kernel`); yield (manager, client); shut it down after.

    The kernel process's stderr goes to a `KernelStderr`; if the kernel
    doesn't start or the body raises, that log is added to the exception as
    a note.
    """
    stderr = KernelStderr()
    try:
        with stderr.attached():
            manager, client = start_new_kernel(
                kernel_name=kernel_name, env=dict(env), stderr=stderr.file,
                **({} if cwd is None else {"cwd": str(cwd)}),
            )
            try:
                yield manager, client
            finally:
                client.stop_channels()
                manager.shutdown_kernel(now=True)
    finally:
        stderr.close()


class Kernel:
    """
    A real kernel that a test runs cells in step by step, and restarts or
    interrupts like a front-end. Also a context manager (shut down on exit).

    Started with `cache_ports=False`: jupyter_client then picks the ports
    when it writes the connection file, so `restart` can ask for fresh
    ones (with its port cache, `newports=True` keeps the old ports).
    """

    def __init__(self, env: Mapping[str, str], kernel_name: str = "python3") -> None:
        # the kernel's own log goes to a file (restarts keep it), attached to errors
        self.stderr = KernelStderr()
        self.manager = KernelManager(kernel_name=kernel_name, cache_ports=False)
        try:
            with self.stderr.attached():
                self.manager.start_kernel(env=dict(env), stderr=self.stderr.file)
                self.client = self._connect(timeout=60)
        except BaseException:
            if self.manager.has_kernel:
                self.manager.shutdown_kernel(now=True)
            self.stderr.close()
            raise
        kernel_id = Path(self.manager.connection_file).stem.removeprefix("kernel-")
        # davos's restart marker for this kernel (the id survives a restart)
        self.marker_name = f".davos-restart-{kernel_id}.json"

    def __enter__(self) -> Kernel:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        try:
            self.client.stop_channels()
            self.manager.shutdown_kernel(now=True)
        finally:
            self.stderr.close()

    def _connect(self, timeout: float) -> BlockingKernelClient:
        """A client of the kernel, once it has answered kernel_info."""
        client = self.manager.client()
        client.start_channels()
        try:
            client.wait_for_ready(timeout=timeout)
        except BaseException:
            client.stop_channels()
            raise
        return client

    def run(self, cells: Sequence[str], timeout: float = 300) -> str:
        with self.stderr.attached():
            return _run_cells(self.client, cells, timeout)

    def start(self, cell: str) -> str:
        """Start running `cell`; its message id."""
        return self.client.execute(cell)

    def read(self, msg_id: str, until: str | None = None, timeout: float = 300) -> str:
        """The stdout of `msg_id` until it contains `until` (or, without `until`, until the cell ends)."""
        with self.stderr.attached():
            return self._read(msg_id, until, timeout)

    def wait_for_display(self, msg_id: str, timeout: float = 120) -> None:
        """Wait until `msg_id` has displayed something (a `display_data` message)."""
        deadline = time.monotonic() + timeout
        with self.stderr.attached():
            while True:
                msg = self.client.get_iopub_msg(timeout=max(0.1, deadline - time.monotonic()))
                if msg["parent_header"].get("msg_id") != msg_id:
                    continue
                if msg["msg_type"] == "display_data":
                    return
                ended = msg["msg_type"] == "status" and msg["content"]["execution_state"] == "idle"
                if ended or time.monotonic() > deadline:
                    raise AssertionError(f"the cell displayed nothing ({'it ended' if ended else 'timed out'})")

    def _read(self, msg_id: str, until: str | None, timeout: float) -> str:
        out: list[str] = []
        deadline = time.monotonic() + timeout
        while True:
            try:
                msg = self.client.get_iopub_msg(timeout=max(0.1, deadline - time.monotonic()))
            except queue.Empty as e:
                raise AssertionError(f"timed out; stdout so far: {''.join(out)!r}") from e
            if msg["parent_header"].get("msg_id") != msg_id:
                continue
            kind, content = msg["msg_type"], msg["content"]
            if kind == "stream" and content["name"] == "stdout":
                out.append(content["text"])
                if until is not None and until in "".join(out):
                    return "".join(out)
            elif kind == "error":
                raise AssertionError("\n".join(content["traceback"]))
            elif kind == "status" and content["execution_state"] == "idle":
                if until is not None:
                    raise AssertionError(f"the cell ended before printing {until!r}: {''.join(out)!r}")
                return "".join(out)

    def restart(self, now: bool = False) -> None:
        """
        Restart the kernel the way Jupyter's Restart does (a shutdown
        request, same kernel id; `now=True`: killed, as Colab's restart
        button does it), on fresh ports; return once a new client receives
        the new kernel's IOPub messages.

        Fresh ports: jupyter_client starts the new kernel even when the old
        one is still there 5 s after its SIGKILL ("Wait for final
        termination of kernel timed out - continuing..."), and on the old
        ports the new kernel then can't bind (EADDRINUSE). The old client is
        connected to the old ports, so a new one is made.
        """
        with self.stderr.attached():
            self.client.stop_channels()
            self.manager.restart_kernel(now=now, newports=True)
            self.client = self._connect(timeout=120)
            self._wait_for_iopub(timeout=120)

    def _wait_for_iopub(self, timeout: float) -> None:
        """
        `wait_for_ready` takes any IOPub message as proof that IOPub is
        connected; send kernel_info requests until IOPub carries the status
        of one: then it is connected to the new kernel, as a front-end makes
        sure of. (Before `restart` made a new client, a message the old
        kernel published as it shut down could be that proof, and a fast
        cell's output was then lost, seen on Linux CI after a second
        restart; with a new client nothing of the old kernel is queued, so
        this is a second check.)
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            msg_id = self.client.kernel_info()
            probe_end = min(deadline, time.monotonic() + 1)
            while (left := probe_end - time.monotonic()) > 0:
                try:
                    msg = self.client.get_iopub_msg(timeout=left)
                except queue.Empty:
                    break
                if msg["msg_type"] == "status" and msg["parent_header"].get("msg_id") == msg_id:
                    return
        raise RuntimeError(f"IOPub carried no message of the restarted kernel within {timeout} s")


def run_in_kernel(
    code: str | Sequence[str],
    env: Mapping[str, str],
    timeout: float = 120,
    cwd: Path | None = None,
    *,
    kernel_name: str = "python3",
) -> str:
    """Run `code` (one cell, or a sequence of cells run in order) in a real ipykernel; return its stdout.

    `kernel_name` selects the kernelspec (e.g. "colab", the Colab-like kernel
    from tests/colab/install_kernel.py). `env` is the kernel's whole
    environment.

    `smuggle` syntax is a `SyntaxError` in the cell that runs `import davos`,
    so tests that use it put `import davos` in cell 1.

    If the code raises, the kernel's error output and stderr are raised
    here: as the same builtin exception type when it has one (so tests can
    xfail on it), otherwise as `RuntimeError`. Stderr alone (warnings) is not
    an error.
    """
    with _started_kernel(kernel_name, env, cwd) as (_, client):
        return _run_cells(client, [code] if isinstance(code, str) else code, timeout)


def _run_cells(
    client: Any,
    cells: Sequence[str],
    timeout: float,
    include_stderr: bool = False,
    on_idle: Callable[[], None] | None = None,
) -> str:
    """Run `cells` in order through a started kernel client; return stdout (then stderr, if asked) or raise like `run_in_kernel`.

    `timeout` is the time each cell may take in all: a deadline checked on
    every message, so steady output can't postpone it. With `on_idle`, the
    iopub channel is polled in 0.05 s steps and `on_idle()` is called before
    each poll (it serves the stdin channel).
    """
    out: list[str] = []
    err: list[str] = []
    ename = ""
    for cell in cells:
        msg_id = client.execute(cell)
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError(f"kernel timed out after {timeout} s; stderr so far: {''.join(err)}")
            if on_idle is not None:
                on_idle()
            try:
                msg = client.get_iopub_msg(timeout=remaining if on_idle is None else min(remaining, 0.05))
            except queue.Empty:
                continue
            if msg["parent_header"].get("msg_id") != msg_id:
                continue
            kind = msg["msg_type"]
            content = msg["content"]
            if kind == "stream":
                (out if content["name"] == "stdout" else err).append(content["text"])
            elif kind == "error":
                ename = content["ename"]
                err.append("\n".join(content["traceback"]))
            elif kind == "status" and content["execution_state"] == "idle":
                break
        if ename:
            break
    if ename:
        exc_type = getattr(builtins, ename, None)
        if not (isinstance(exc_type, type) and issubclass(exc_type, Exception)):
            exc_type = RuntimeError
        raise exc_type(f"kernel reported {ename}:\n{''.join(err)}\n(stdout: {''.join(out)!r})")
    return "".join(out) + ("".join(err) if include_stderr else "")


def run_in_kernel_with_input(
    code: str | Sequence[str],
    env: Mapping[str, str],
    answers: Sequence[str | type[KeyboardInterrupt]],
    timeout: float = 120,
    *,
    kernel_name: str = "python3",
) -> tuple[str, list[str]]:
    """Run `code` (one cell or a sequence of cells) in a real kernel that may ask for input; return (stdout, prompts).

    Every `input_request` the kernel sends on its stdin channel is answered
    with the next item of `answers` through `input_reply`: a string is the
    reply, the class `KeyboardInterrupt` means "interrupt the kernel instead"
    (the kernel's own `input()` then raises `KeyboardInterrupt`). Nothing in
    the kernel is replaced: `input` is the kernel's real one. `prompts` holds
    the text of each request, in order. A request with no answer left raises
    `RuntimeError` here; errors in the code are raised as in `run_in_kernel`.
    """
    prompts: list[str] = []
    pending = list(answers)
    with _started_kernel(kernel_name, env) as (manager, client):
        out = _run_cells(
            client, [code] if isinstance(code, str) else code, timeout,
            on_idle=lambda: _serve_stdin(manager, client, prompts, pending),
        )
    return out, prompts


def _serve_stdin(manager: Any, client: Any, prompts: list[str], pending: list[str | type[KeyboardInterrupt]]) -> None:
    """Answer one pending `input_request` of `client`'s kernel with the next of `pending` (see `run_in_kernel_with_input`)."""
    try:
        msg = client.get_stdin_msg(timeout=0.05)
    except queue.Empty:
        return
    if msg["msg_type"] != "input_request":
        return
    prompts.append(msg["content"]["prompt"])
    if not pending:
        manager.interrupt_kernel()
        raise RuntimeError(f"the kernel asked for input with no answer left: {prompts!r}")
    answer = pending.pop(0)
    if answer is KeyboardInterrupt:
        manager.interrupt_kernel()
    else:
        client.input(answer)


def read_line(proc: subprocess.Popen[str], timeout: float = 60) -> str:
    """The next line `proc` prints; after `timeout` seconds `proc` is killed (and the line is then usually empty)."""
    assert proc.stdout is not None
    timer = threading.Timer(timeout, proc.kill)
    timer.start()
    try:
        return proc.stdout.readline()
    finally:
        timer.cancel()


def wait_for_file(path: Path, proc: subprocess.Popen[str], timeout: float = 60) -> None:
    """Wait until `path` exists, which `proc` (or a process it started) creates.

    If `proc` ends first or `timeout` seconds pass, `proc` is killed and
    `AssertionError` raised with what it printed: as far as that can be read
    within 10 s, since a process it started may live on and hold its output open.
    """
    deadline = time.monotonic() + timeout
    while not path.exists():
        if proc.poll() is not None or time.monotonic() > deadline:
            why = f"did not create {path} within {timeout} s" if proc.poll() is None else f"ended ({proc.returncode})"
            proc.kill()
            try:
                output: object = proc.communicate(timeout=10)
            except subprocess.TimeoutExpired as e:
                output = (e.stdout, e.stderr)
            raise AssertionError(f"the process {why}: {output!r}")
        time.sleep(0.02)


def ipython_script(cell: str, epilogue: str = "") -> str:
    """Python source that runs `cell` in a bare `InteractiveShell`, after `import davos`.

    Each cell is run with `run_cell` and must succeed, otherwise the script
    raises the cell's error. `epilogue` (Python source; `sh` is the shell) runs
    last.
    """
    return (
        "from IPython.core.interactiveshell import InteractiveShell\n"
        "sh = InteractiveShell.instance()\n"
        "def _run(src):\n"
        "    res = sh.run_cell(src)\n"
        "    if not res.success:\n"
        "        raise (res.error_in_exec or res.error_before_exec)\n"
        "_run('import davos')\n"
        f"_run({cell!r})\n"
        f"{epilogue}\n"
    )


def installer_command(tool: str, *args: str) -> list[str] | None:
    """The argv for running `tool` with `args`, or `None` if `tool` is not installed.

    pip is always the dev environment's (`sys.executable -m pip`), and uv the
    one davos itself runs (`find_uv`: the dev environment's, else `PATH`'s).
    """
    if tool == "pip":
        return [sys.executable, "-m", "pip", *args]
    if tool == "uv":
        from davos.core.installers.uv import find_uv

        uv = find_uv()
        return None if uv is None else [str(uv), "pip", *args]
    exe = shutil.which(tool) or os.environ.get({"conda": "CONDA_EXE", "mamba": "MAMBA_EXE"}.get(tool, ""))
    if exe is None:
        return None
    return [exe, *args]


def installer_version(tool: str) -> str | None:
    """The version number of the installed `tool` (`None` if it is not installed)."""
    cmd = installer_command(tool, "--version")
    if cmd is None:
        return None
    if tool == "uv":
        cmd = [cmd[0], "--version"]
    out = subprocess.run(cmd, capture_output=True, text=True, check=True).stdout
    match = re.search(r"\d+(?:\.\d+)+", out)
    assert match is not None, out
    return match.group()


def parent_version(dist: str) -> str:
    """Version of `dist` as seen by a fresh `sys.executable` process.

    Proves that the running environment was not touched by an install.
    """
    code = "import importlib.metadata, sys; print(importlib.metadata.version(sys.argv[1]))"
    out = subprocess.run([sys.executable, "-c", code, dist], capture_output=True, text=True, check=True).stdout
    return out.strip()


def run_with_pty(cmd: Sequence[str | os.PathLike[str]], answer: str, env: Mapping[str, str], timeout: float = 120) -> str:
    """Run `cmd` with a pseudo-terminal as its stdin/stdout/stderr; return all output.

    `answer` is written after the first ``[y/N]`` appears. If the prompt never
    appears, `answer` is not sent; after `timeout` seconds the child is killed
    and whatever it printed is returned.
    """
    import pty
    import select
    import time

    primary, secondary = pty.openpty()
    proc = subprocess.Popen(
        [os.fspath(c) for c in cmd],
        stdin=secondary,
        stdout=secondary,
        stderr=secondary,
        env={**os.environ, **env},
        close_fds=True,
    )
    os.close(secondary)
    chunks: list[bytes] = []
    answered = False
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline:
            ready, _, _ = select.select([primary], [], [], 0.2)
            if ready:
                try:
                    data = os.read(primary, 4096)
                except OSError:  # the child closed its end (Linux raises EIO)
                    break
                if not data:
                    break
                chunks.append(data)
                if not answered and b"[y/N]" in b"".join(chunks):
                    os.write(primary, answer.encode())
                    answered = True
            elif proc.poll() is not None:
                break
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        os.close(primary)
    return b"".join(chunks).decode(errors="replace")


def local_wheel(folder: Path, name: str) -> Path:
    """Write a wheel of version 1.0 of the one-module package `name` (an importable name) into `folder`."""
    folder.mkdir(parents=True, exist_ok=True)
    info = f"{name}-1.0.dist-info"
    files = {
        f"{name}.py": "VALUE = 7\n",
        f"{info}/METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: 1.0\n",
        f"{info}/WHEEL": "Wheel-Version: 1.0\nGenerator: davos-tests\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    wheel = folder / f"{name}-1.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        for file, text in files.items():
            archive.writestr(file, text)
        archive.writestr(f"{info}/RECORD", "".join(f"{file},,\n" for file in (*files, f"{info}/RECORD")))
    return wheel


def local_conda_channel(folder: Path) -> str:
    """The URL of a new conda channel in `folder` with the package davos-conda-probe 1.0.

    It has a module, a script that prints its Python's prefix, a file
    conda writes the environment's prefix into, and a menu without items.
    """
    placeholder = "/opt/davos_probe_placeholder"
    files = {
        "site-packages/davos_conda_probe.py": "import sys\n\n\ndef main():\n    print(sys.prefix)\n",
        "site-packages/davos_conda_probe-1.0.dist-info/METADATA":
            "Metadata-Version: 2.1\nName: davos-conda-probe\nVersion: 1.0\n",
        "share/davos-conda-probe.txt": placeholder,
        "Menu/davos-conda-probe.json": json.dumps({"menu_name": "davos-conda-probe", "menu_items": []}),
    }
    paths: list[dict[str, Any]] = [
        {"_path": path, "path_type": "hardlink", "sha256": hashlib.sha256(text.encode()).hexdigest(),
         "size_in_bytes": len(text)} for path, text in files.items()
    ]
    paths[2].update({"prefix_placeholder": placeholder, "file_mode": "text"})
    index = {"name": "davos-conda-probe", "version": "1.0", "build": "0", "build_number": 0, "depends": ["python"],
             "noarch": "python", "subdir": "noarch"}
    link = {"noarch": {"type": "python", "entry_points": ["davos-conda-probe = davos_conda_probe:main"]},
            "package_metadata_version": 1}
    info = {"info/index.json": json.dumps(index), "info/link.json": json.dumps(link),
            "info/paths.json": json.dumps({"paths": paths, "paths_version": 1}),
            "info/files": "".join(f"{path}\n" for path in files)}
    package = folder / "noarch" / "davos-conda-probe-1.0-0.tar.bz2"
    package.parent.mkdir(parents=True)
    with tarfile.open(package, "w:bz2") as archive:
        for path, text in {**files, **info}.items():
            member = tarfile.TarInfo(path)
            member.size = len(text.encode())
            archive.addfile(member, io.BytesIO(text.encode()))
    content = package.read_bytes()
    record = {**index, "size": len(content), "md5": hashlib.md5(content).hexdigest(),
              "sha256": hashlib.sha256(content).hexdigest()}
    (package.parent / "repodata.json").write_text(json.dumps(
        {"info": {"subdir": "noarch"}, "packages": {package.name: record}, "packages.conda": {}}))
    return folder.as_uri()


def tree_state(folder: Path) -> dict[str, tuple[int, int]]:
    """(size, modification time) of everything in `folder`, to compare before and after."""
    return {str(path.relative_to(folder)): (path.lstat().st_size, path.lstat().st_mtime_ns)
            for path in folder.rglob("*")}


def git_project(root: Path, name: str) -> Path:
    """A real git repository at `<root>/<name>-repo` holding an installable package `name` (`VALUE = 7`).

    Skips the calling test if git is not installed.
    """
    git = shutil.which("git")
    if git is None:
        pytest.skip("git is not installed: VCS requirements cannot be tested")
    repo = root / f"{name}-repo"
    (repo / name).mkdir(parents=True)
    (repo / name / "__init__.py").write_text("VALUE = 7\n")
    (repo / "pyproject.toml").write_text(
        f'[project]\nname = "{name.replace("_", "-")}"\nversion = "0.1"\n'
        '[build-system]\nrequires = ["setuptools>=77"]\nbuild-backend = "setuptools.build_meta"\n'
    )
    identity = ["-c", "user.name=davos-tests", "-c", "user.email=davos-tests@example.invalid"]
    for args in (["init", "--quiet"], ["add", "."], [*identity, "commit", "--quiet", "-m", "init"]):
        subprocess.run([git, "-C", str(repo), *args], check=True, capture_output=True)
    return repo


def make_notebook(path: Path, cells: Sequence[str] = ()) -> Path:
    """Write an nbformat v4 notebook with these code cells at `path` (parents created); return `path`."""
    import nbformat

    path.parent.mkdir(parents=True, exist_ok=True)
    nb = nbformat.v4.new_notebook(cells=[nbformat.v4.new_code_cell(c) for c in cells])
    nbformat.write(nb, str(path))
    return path


@dataclass(frozen=True)
class ServerHandle:
    """A Jupyter server started by `start_jupyter_server`."""

    url: str
    token: str
    runtime_dir: Path
    pid: int


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _api(server: ServerHandle, method: str, path: str, body: object = None, timeout: float = 30) -> Any:
    """Call the server's REST API with its token; return the decoded JSON reply (None if empty)."""
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(server.url + path, data=data, method=method)
    if server.token:
        req.add_header("Authorization", f"token {server.token}")
    elif method != "GET":
        # without token authentication the server checks XSRF (cookie == header) on changes
        xsrf = secrets.token_hex(16)
        req.add_header("Cookie", f"_xsrf={xsrf}")
        req.add_header("X-XSRFToken", xsrf)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=timeout) as response:
        raw = response.read()
    return json.loads(raw) if raw else None


# the environment variables davos's IDE detection reads (`davos.core.restart.ide_name`):
# tests drop them from the inherited environment and set them when they want an IDE
IDE_ENV_VARS = ("PYCHARM_HOSTED", "TERMINAL_EMULATOR")
# Jupyter's own environment variables that would point a test server at the
# user's Jupyter setup; they are removed from the server's environment.
_USER_JUPYTER_VARS = ("JUPYTER_PATH", "JUPYTER_CONFIG_PATH", "JUPYTER_TOKEN", "JPY_SESSION_NAME")


@contextlib.contextmanager
def start_jupyter_server(
    app: Literal["server", "lab", "notebook", "nbclassic"],
    root: Path,
    env: Mapping[str, str],
    *,
    token: str | None = "<random>",
    password_only: bool = False,
    base_url: str = "/",
) -> Iterator[ServerHandle]:
    """Run a real Jupyter server (`<app>` with this interpreter) serving `root`; stop it (and its kernels) on exit.

    Every Jupyter directory the server reads or writes is under `root`'s
    parent: the runtime dir is `<root>/../runtime` (shared by servers whose
    roots have the same parent), config/data/lab dirs are next to it, so the
    user's Jupyter setup is neither read nor changed. The app runs as
    `sys.executable -m <its module>`, so the dev environment's server and
    kernel run whatever PATH says. `token` "<random>" (default) means a
    fresh random token; `None` or "" means no token (authentication off
    unless `password_only`). With `password_only` (keyword), a fresh random
    password is hashed into the `PasswordIdentityProvider` and the token is
    empty: a server that only a password opens, which no test knows.
    The server counts as ready when `GET <base_url>api/status` gets any HTTP
    reply (an unauthenticated request gets 403). `base_url` (keyword; starts
    and ends with "/") is the server's `ServerApp.base_url`, as JupyterHub
    sets it (e.g. "/jh/user/"); `ServerHandle.url` includes it.
    """
    with contextlib.ExitStack() as stack:
        for attempt in range(5):
            try:
                server = stack.enter_context(_start_jupyter_server_once(app, root, env, token=token, password_only=password_only,
                                                                         base_url=base_url))
                break
            except _PortTaken:
                if attempt == 4:
                    raise
        yield server


class _PortTaken(RuntimeError):
    """The free port found for a server was taken by another process before the server bound it."""


def _port_taken_message(port: int) -> str:
    """What jupyter_server logs (critical) when it can't bind `port` with `port_retries=0`, then exits.

    jupyter_server/serverapp.py (`ServerApp._bind_http_server_tcp`, 2.x).
    Its own port is in it, so no other start-up failure reads as this one.
    """
    return f"ERROR: the Jupyter server could not be started because port {port} is not available."


@contextlib.contextmanager
def _start_jupyter_server_once(
    app: Literal["server", "lab", "notebook", "nbclassic"],
    root: Path,
    env: Mapping[str, str],
    *,
    token: str | None = "<random>",
    password_only: bool = False,
    base_url: str = "/",
    port: int | None = None,
) -> Iterator[ServerHandle]:
    """One start attempt of `start_jupyter_server`; raises `_PortTaken` when the chosen port was taken first.

    `port` (keyword): the port to use (default: one that is free now).
    """
    from jupyter_server.auth import passwd

    root.mkdir(parents=True, exist_ok=True)
    base = root.parent
    runtime_dir = base / "runtime"
    if password_only or token is None:
        token = ""
    elif token == "<random>":
        token = secrets.token_hex(24)
    if port is None:
        port = _free_port()
    module = {"server": "jupyter_server", "lab": "jupyterlab", "notebook": "notebook", "nbclassic": "nbclassic"}[app]
    cmd = [
        sys.executable, "-m", module, "--no-browser", f"--port={port}", "--ServerApp.port_retries=0",
        f"--IdentityProvider.token={token}", f"--ServerApp.root_dir={root}",
    ]
    if not (base_url.startswith("/") and base_url.endswith("/")):
        raise ValueError(f"base_url must start and end with '/': {base_url!r}")
    if base_url != "/":
        cmd.append(f"--ServerApp.base_url={base_url}")
    if password_only:
        cmd += ["--PasswordIdentityProvider.hashed_password", passwd(secrets.token_hex(16))]
    full_env = {k: v for k, v in os.environ.items() if k not in _USER_JUPYTER_VARS}
    full_env |= dict(env)
    full_env |= {
        "JUPYTER_RUNTIME_DIR": str(runtime_dir),
        "JUPYTER_CONFIG_DIR": str(base / "jupyter-config"),
        "JUPYTER_DATA_DIR": str(base / "jupyter-data"),
        "JUPYTERLAB_SETTINGS_DIR": str(base / "lab-settings"),
        "JUPYTERLAB_WORKSPACES_DIR": str(base / "lab-workspaces"),
    }
    log_path = base / f"server-{app}-{port}.log"
    with open(log_path, "wb") as log:
        proc = subprocess.Popen(cmd, env=full_env, stdout=log, stderr=subprocess.STDOUT, cwd=root)
    server = ServerHandle(url=f"http://localhost:{port}{base_url}", token=token, runtime_dir=runtime_dir, pid=proc.pid)

    def log_tail() -> str:
        text = log_path.read_text(errors="replace")[-3000:]
        return text.replace(token, "<token>") if token else text

    try:
        deadline = time.monotonic() + 120
        while True:
            if proc.poll() is not None:
                text = log_tail()
                if _port_taken_message(port) in text:
                    raise _PortTaken(f"jupyter {app}: port {port} was taken:\n{text}")
                raise RuntimeError(f"jupyter {app} exited with {proc.returncode}:\n{text}")
            if time.monotonic() > deadline:
                raise RuntimeError(f"jupyter {app} did not answer within 120 s:\n{log_tail()}")
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}{base_url}api/status", timeout=2):
                    break
            except urllib.error.HTTPError:
                break  # any HTTP reply (403 without a token) means the server is up
            except OSError:
                time.sleep(0.2)
        yield server
    finally:
        if os.name != "nt" and proc.poll() is None:
            os.kill(proc.pid, signal.SIGCONT)  # a test may have stopped it (SIGSTOP)
        with contextlib.suppress(Exception):
            for kernel in _api(server, "GET", "api/kernels", timeout=10):
                with contextlib.suppress(Exception):
                    _api(server, "DELETE", f"api/kernels/{kernel['id']}", timeout=30)
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def open_session(server: ServerHandle, path: str, kernel_name: str = "python3", *, name: str | None = None) -> str:
    """Open a notebook session for `path` (relative to the server root) with `POST /api/sessions`; return the kernel id.

    The session's name is `name`, else the last part of `path`. jupyter_server
    sets `JPY_SESSION_NAME` in the kernel it starts.
    """
    body = {"path": path, "name": Path(path).name if name is None else name, "type": "notebook",
            "kernel": {"name": kernel_name}}
    session = _api(server, "POST", "api/sessions", body, timeout=120)
    return str(session["kernel"]["id"])


def run_in_session_kernel(
    server: ServerHandle, kernel_id: str, code: str | Sequence[str], timeout: float = 120, *, include_stderr: bool = False
) -> str:
    """Run `code` (one cell or a sequence of cells) in a kernel the server started; return its stdout.

    With `include_stderr`, the kernel's stderr (warnings included) follows stdout.

    Connects with `BlockingKernelClient` to `<runtime_dir>/kernel-<id>.json`;
    raises like `run_in_kernel`. The kernel keeps running (its state persists
    between calls); the server's shutdown stops it.
    """
    connection_file = server.runtime_dir / f"kernel-{kernel_id}.json"
    deadline = time.monotonic() + timeout
    while not connection_file.exists():
        if time.monotonic() > deadline:
            raise RuntimeError(f"no connection file for kernel {kernel_id} in {server.runtime_dir}")
        time.sleep(0.1)
    client = BlockingKernelClient()
    client.load_connection_file(str(connection_file))
    client.start_channels()
    try:
        while True:
            try:
                client.wait_for_ready(timeout=max(1.0, deadline - time.monotonic()))
                break
            except RuntimeError:
                # A kernel still importing (a Colab kernel imports google.colab
                # and numpy before it starts its heartbeat) can miss heartbeats,
                # which jupyter_client 7's `wait_for_ready` reports as "Kernel
                # died before replying to kernel_info". Wait on while the
                # server still has the kernel (a 404 here raises).
                if time.monotonic() > deadline:
                    raise
                _api(server, "GET", f"api/kernels/{kernel_id}")
                time.sleep(0.5)
        return _run_cells(client, [code] if isinstance(code, str) else code, timeout, include_stderr)
    finally:
        client.stop_channels()
