"""Plain helper functions shared by the engine tests."""

from __future__ import annotations

import builtins
import os
import queue
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import NoReturn

import pytest
from jupyter_client.manager import start_new_kernel

REPO = Path(__file__).resolve().parents[2]


# The tool names `require_or_skip` and `DAVOS_REQUIRE_TOOLS` know.
KNOWN_TOOLS = ("uv", "conda", "mamba", "jupyter-servers", "chromium", "colab-kernel")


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


def run_in_kernel(
    code: str | Sequence[str], env: Mapping[str, str], timeout: float = 120, cwd: Path | None = None
) -> str:
    """Run `code` (one cell, or a sequence of cells run in order) in a real ipykernel; return its stdout.

    `smuggle` syntax is a `SyntaxError` in the cell that runs `import davos`,
    so tests that use it put `import davos` in cell 1.

    If the code raises, the kernel's error output and stderr are raised
    here: as the same builtin exception type when it has one (so tests can
    xfail on it), otherwise as `RuntimeError`. Stderr alone (warnings) is not
    an error.
    """
    manager, client = start_new_kernel(
        kernel_name="python3", env=dict(env), **({} if cwd is None else {"cwd": str(cwd)})
    )
    out: list[str] = []
    err: list[str] = []
    ename = ""
    try:
        for cell in [code] if isinstance(code, str) else code:
            msg_id = client.execute(cell)
            while True:
                try:
                    msg = client.get_iopub_msg(timeout=timeout)
                except queue.Empty as e:
                    raise RuntimeError(f"kernel timed out; stderr so far: {''.join(err)}") from e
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
    finally:
        client.stop_channels()
        manager.shutdown_kernel(now=True)
    if ename:
        exc_type = getattr(builtins, ename, None)
        if not (isinstance(exc_type, type) and issubclass(exc_type, Exception)):
            exc_type = RuntimeError
        raise exc_type(f"kernel reported {ename}:\n{''.join(err)}\n(stdout: {''.join(out)!r})")
    return "".join(out)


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

    pip is always the dev environment's (`sys.executable -m pip`).
    """
    if tool == "pip":
        return [sys.executable, "-m", "pip", *args]
    exe = shutil.which(tool) or os.environ.get({"conda": "CONDA_EXE", "mamba": "MAMBA_EXE"}.get(tool, ""))
    if exe is None:
        return None
    return [exe, *(("pip", *args) if tool == "uv" else args)]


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
