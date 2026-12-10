"""Plain helper functions shared by the engine tests."""

from __future__ import annotations

import builtins
import queue
from collections.abc import Mapping
from pathlib import Path

from jupyter_client.manager import start_new_kernel

REPO = Path(__file__).resolve().parents[2]


def run_in_kernel(
    code: str, env: Mapping[str, str], timeout: float = 120, cwd: Path | None = None
) -> str:
    """Run `code` in a real ipykernel started with `env`; return its stdout.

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
        msg_id = client.execute(code)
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
