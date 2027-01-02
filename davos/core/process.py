"""Subprocess runner shared by every installer."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Mapping, Sequence

from davos.core.children import without_project

__all__ = ["run_command"]


def run_command(
    cmd: Sequence[str | os.PathLike[str]],
    *,
    live: bool,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run `cmd` (an argument list, never a shell string) and capture its output.

    When `live`, stdout and stderr are merged and each line is printed to
    `sys.stdout` as it arrives (and also captured in `stdout`). Otherwise they
    are captured separately. A non-zero exit raises
    `subprocess.CalledProcessError` with `output` (and `stderr` when not live)
    set.
    """
    args = [os.fspath(c) for c in cmd]
    full_env = without_project(os.environ if env is None else env)
    full_env["PYTHONIOENCODING"] = "utf-8"
    if not live:
        result = subprocess.run(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            env=full_env,
        )
        if result.returncode != 0:
            raise subprocess.CalledProcessError(
                result.returncode, args, output=result.stdout, stderr=result.stderr
            )
        return result
    lines: list[str] = []
    with subprocess.Popen(
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=full_env,
    ) as proc:
        assert proc.stdout is not None
        for line in proc.stdout:
            lines.append(line)
            sys.stdout.write(line)
            sys.stdout.flush()
        returncode = proc.wait()
    output = "".join(lines)
    if returncode != 0:
        raise subprocess.CalledProcessError(returncode, args, output=output)
    return subprocess.CompletedProcess(args, returncode, stdout=output, stderr=None)
