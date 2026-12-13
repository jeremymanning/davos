"""
Run the test notebooks on hosted Colab through the Colab CLI (spec §6; D5).

Usage::

    python tests/colab/hosted.py --session NAME [--auth oauth2|adc] \\
        --ref SHA --owner OWNER [--log-dir DIR] NOTEBOOK...

Starts one Colab CPU session (`colab new -s NAME`). For each notebook it
restarts the session's kernel (`colab restart-kernel`), writes a script
that runs the notebook's code cells in order with
`get_ipython().run_cell(...)` (stopping at the first cell that fails, as
nbclient does), and runs it with `colab exec`. The notebooks' template
values are filled in for hosted Colab: `$NOTEBOOK_TYPE$` = colab,
`$DAVOS_SOURCE$` = github (C6: the only place davos is installed from
GitHub, inside Colab), `$GITHUB_REF$` = SHA, `$GITHUB_USERNAME$` = OWNER,
and `$PYTHON_VERSION$`/`$IPYTHON_VERSION$` = Colab's published runtime
(`colab-runtime.json`, `colab-pins.txt`). The notebooks' own setup cells
then download `tests/utils.py` and install davos from
`github.com/OWNER/davos` at SHA, so SHA must be pushed first.

The session gets the test environment the local and Colab-like runs
have (tests/conftest.py, the `colab-like` CI job): before the first
notebook, `tests/kernel-requirements.txt` is installed on the VM
(`colab install -r`) and every `test_*.ipynb` beside the given notebooks
is uploaded to the kernel's working directory (/content), as the
notebooks sit in the working directory of a local run; the kernel gets
`DAVOS_TEST_KERNEL_PYTHON` (its own interpreter) and `GITHUB_WORKSPACE`
(/content); and each notebook gets its own `DAVOS_HOME`. A CLI session
has no browser front-end, so every notebook's Project is the fallback
Project (E9); with one davos home per notebook, notebooks don't see each
other's Projects, as locally, where each notebook has its own Project.
So the hosted run never exercises Colab's notebook lookup through the
browser front-end (the Colab-like job and Maintainer action 2 cover it),
and the kernel requirements replace some of Colab's own versions (tqdm
4.41.1 instead of Colab's tqdm), as in the Colab-like job.

The kernel runs with `DAVOS_TEST_RESULTS_STDOUT=1`, so `run_tests()`
prints one `DAVOS-RESULTS <json>` line (tests/utils.py); a notebook whose
output has no such line, or whose `colab exec` fails, counts as failed.
The session is always stopped (`colab stop -s NAME`), also after an
error or SIGTERM (a running `colab exec` is terminated first, so the stop
isn't held up). Then, in every case, prints a table of the notebooks run,
names the notebooks not run, and lists failed and skipped tests; exit
status 1 if any test or notebook failed or wasn't run.

`--auth` is passed to the Colab CLI (`colab --auth adc ...` uses
Application Default Credentials, e.g. `GOOGLE_APPLICATION_CREDENTIALS`);
without it the CLI's default (its OAuth login) is used. `--log-dir`
saves each notebook's full `colab exec` output there. The `colab`
command is taken from `$COLAB_CLI`, else from PATH.

This file uses only the standard library: it runs on a machine that has
only Python and the Colab CLI.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from types import FrameType
from typing import Optional, Sequence

HERE = Path(__file__).resolve().parent

#: start of the line `run_tests()` prints (tests/utils.py `RESULTS_PREFIX`)
RESULTS_PREFIX = "DAVOS-RESULTS "
#: seconds `colab exec` waits without output before failing
EXEC_TIMEOUT = 900
#: the kernel's working directory on a Colab VM
COLAB_WORKDIR = "/content"
#: parent of the per-notebook `DAVOS_HOME`s on the VM
COLAB_DAVOS_HOMES = "/root/davos-test-homes"
KERNEL_REQUIREMENTS = HERE.parent / "kernel-requirements.txt"
STATUSES = ("PASSED", "FAILED", "SKIPPED")

_ANSI_REGEX = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")

#: the script `colab exec` runs for one notebook: its code cells, in
#: order, each as its own IPython cell (so `smuggle` statements are
#: transformed as in a notebook); stops at the first failing cell
_SCRIPT = '''\
def _davos_hosted_run(name, cells):
    import json, os, sys
    # as tests/conftest.py sets it: the kernel's interpreter
    os.environ["DAVOS_TEST_KERNEL_PYTHON"] = sys.executable
    shell = get_ipython()
    for index, source in enumerate(json.loads(cells)):
        result = shell.run_cell(source, store_history=True)
        if not result.success:
            print(f"DAVOS-HOSTED code cell {index} of {name} failed; the remaining cells were not run", flush=True)
            return


_davos_hosted_run({name!r}, {cells!r})
del _davos_hosted_run
'''


class ResultsLineError(ValueError):
    """The output has a `DAVOS-RESULTS` line that can't be read."""


def parse_results(output: str) -> Optional[dict[str, tuple[str, str]]]:
    """The results in `output` (a notebook's `colab exec` output), or None if no `DAVOS-RESULTS` line.

    Maps each test's name to (status, detail): status is PASSED, FAILED or
    SKIPPED; detail is the traceback (FAILED), the reason (SKIPPED) or ""
    (PASSED). Raises `ResultsLineError` if a results line is not valid
    JSON of that shape, or if there is more than one.
    """
    lines = [
        line[len(RESULTS_PREFIX):]
        for line in (_ANSI_REGEX.sub("", raw).rstrip() for raw in output.splitlines())
        if line.startswith(RESULTS_PREFIX)
    ]
    if not lines:
        return None
    if len(lines) > 1:
        raise ResultsLineError(f"{len(lines)} {RESULTS_PREFIX.strip()} lines in the output; expected one")
    try:
        data = json.loads(lines[0])
    except json.JSONDecodeError as e:
        raise ResultsLineError(f"unreadable {RESULTS_PREFIX.strip()} line ({e})") from None
    if not isinstance(data, dict):
        raise ResultsLineError(f"{RESULTS_PREFIX.strip()} holds a {type(data).__name__}, not a mapping")
    results = {}
    for name, value in data.items():
        if not (
                isinstance(value, list) and len(value) == 2 and value[0] in STATUSES
                and isinstance(value[1], str)
        ):
            raise ResultsLineError(f"{RESULTS_PREFIX.strip()}: unexpected result for {name}: {value!r}")
        results[name] = (value[0], value[1])
    return results


@dataclass
class NotebookRun:
    """The outcome of one notebook."""

    name: str
    seconds: float
    returncode: int
    results: Optional[dict[str, tuple[str, str]]] = None
    problem: str = ""
    output: str = field(default="", repr=False)

    def count(self, status: str) -> int:
        return sum(1 for s, _ in (self.results or {}).values() if s == status)

    @property
    def failed(self) -> bool:
        """No results, a failed `colab exec`, or a failed test."""
        return bool(self.problem) or self.results is None or self.count("FAILED") > 0


def judge(name: str, output: str, returncode: int, seconds: float) -> NotebookRun:
    """The `NotebookRun` for a notebook whose `colab exec` printed `output` and exited with `returncode`."""
    run = NotebookRun(name=name, seconds=seconds, returncode=returncode, output=output)
    try:
        run.results = parse_results(output)
    except ResultsLineError as e:
        run.problem = str(e)
    else:
        if run.results is None:
            run.problem = f"no {RESULTS_PREFIX.strip()} line in the output (run_tests() was not reached)"
    if returncode != 0 and not run.problem:
        run.problem = f"colab exec exited with status {returncode}"
    return run


def colab_versions() -> tuple[str, str]:
    """(Python major.minor, IPython version) of Colab's published runtime (colab-runtime.json, colab-pins.txt)."""
    python = json.loads((HERE / "colab-runtime.json").read_text(encoding="utf-8"))["python"]
    major_minor = ".".join(python.split(".")[:2])
    for line in (HERE / "colab-pins.txt").read_text(encoding="utf-8").splitlines():
        if line.lower().startswith("ipython=="):
            return major_minor, line.split("==", 1)[1].strip()
    raise RuntimeError("colab-pins.txt pins no ipython version")


def template_values(ref: str, owner: str) -> dict[str, str]:
    """The notebooks' `$VAR$` placeholders and their values on hosted Colab."""
    python_version, ipython_version = colab_versions()
    return {
        "$NOTEBOOK_TYPE$": "colab",
        "$DAVOS_SOURCE$": "github",
        "$GITHUB_REF$": ref,
        "$GITHUB_USERNAME$": owner,
        "$PYTHON_VERSION$": python_version,
        "$IPYTHON_VERSION$": ipython_version,
    }


def notebook_script(notebook: Path, values: dict[str, str]) -> str:
    """The script that runs `notebook`'s code cells, with each `$VAR$` in `values` replaced."""
    nb = json.loads(notebook.read_text(encoding="utf-8"))
    cells = []
    for cell in nb["cells"]:
        if cell["cell_type"] != "code":
            continue
        source = cell["source"] if isinstance(cell["source"], str) else "".join(cell["source"])
        for placeholder, value in values.items():
            source = source.replace(placeholder, value)
        cells.append(source)
    return _SCRIPT.replace("{name!r}", repr(notebook.name)).replace("{cells!r}", repr(json.dumps(cells)))


#: seconds a terminated `colab exec` gets to exit before it is killed
TERMINATE_GRACE = 5


def stop_process(proc: "subprocess.Popen[str]") -> None:
    """Terminate `proc`; kill it if it hasn't exited after `TERMINATE_GRACE` seconds."""
    proc.terminate()
    try:
        proc.wait(timeout=TERMINATE_GRACE)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


class Colab:
    """The Colab CLI for one session."""

    def __init__(self, session: str, auth: Optional[str]) -> None:
        exe = os.environ.get("COLAB_CLI") or shutil.which("colab")
        if exe is None:
            raise SystemExit("the Colab CLI (`colab`) is not installed: pip/uv install google-colab-cli")
        self.base = [exe] + ([] if auth is None else ["--auth", auth])
        self.session = session

    def command(self, *args: str) -> list[str]:
        return [*self.base, *args]

    def check(self, subcommand: str, *args: str) -> None:
        """Run `colab SUBCOMMAND -s SESSION ARGS...`; raise if it fails."""
        cmd = self.command(subcommand, "-s", self.session, *args)
        print("+ colab", subcommand, "-s", self.session, *args, flush=True)
        subprocess.run(cmd, check=True, stdin=subprocess.DEVNULL)

    def exec_script(self, script: Path, env: dict[str, str]) -> tuple[str, int]:
        """Run `script` in the session's kernel; echo and return its output and the exit status."""
        cmd = self.command("exec", "-s", self.session, "--timeout", str(EXEC_TIMEOUT), "-f", str(script))
        for key, value in env.items():
            cmd += ["--env", f"{key}={value}"]
        lines = []
        with subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace",
        ) as proc:
            assert proc.stdout is not None
            try:
                for line in proc.stdout:
                    sys.stdout.write(line)
                    sys.stdout.flush()
                    lines.append(line)
            except BaseException:
                # SIGTERM (SystemExit), Ctrl-C, ...: end `colab exec` now, so
                # that `Popen.__exit__` (which waits for it) can't hold up
                # `colab stop`
                stop_process(proc)
                raise
        return "".join(lines), proc.returncode

    def stop(self) -> int:
        """Stop the session; return the CLI's exit status (never raises)."""
        cmd = self.command("stop", "-s", self.session)
        print("+ colab stop -s", self.session, flush=True)
        try:
            return subprocess.run(cmd, stdin=subprocess.DEVNULL, check=False).returncode
        except OSError as e:
            print(f"colab stop failed: {e}", file=sys.stderr)
            return 1


def run_notebooks(
        colab: Colab, notebooks: Sequence[Path], values: dict[str, str], log_dir: Optional[Path],
        runs: list[NotebookRun],
) -> None:
    """Prepare the (started) session and run each notebook in it, appending its outcome to `runs`."""
    colab.check("install", "-r", str(KERNEL_REQUIREMENTS))
    for sibling in sorted({nb for notebook in notebooks for nb in notebook.resolve().parent.glob("test_*.ipynb")}):
        colab.check("upload", str(sibling), f"{COLAB_WORKDIR}/{sibling.name}")
    with tempfile.TemporaryDirectory(prefix="davos-hosted-") as tmp:
        for notebook in notebooks:
            print(f"\n=== {notebook.name}", flush=True)
            start = time.monotonic()
            colab.check("restart-kernel")
            script = Path(tmp) / f"{notebook.stem}.py"
            script.write_text(notebook_script(notebook, values), encoding="utf-8")
            env = {
                "DAVOS_TEST_RESULTS_STDOUT": "1",
                "GITHUB_WORKSPACE": COLAB_WORKDIR,
                "DAVOS_HOME": f"{COLAB_DAVOS_HOMES}/{notebook.stem}",
            }
            output, returncode = colab.exec_script(script, env)
            seconds = time.monotonic() - start
            if log_dir is not None:
                log_dir.mkdir(parents=True, exist_ok=True)
                (log_dir / f"{notebook.stem}.out").write_text(output, encoding="utf-8")
            runs.append(judge(notebook.name, output, returncode, seconds))


def report(runs: Sequence[NotebookRun], not_run: Sequence[str] = ()) -> str:
    """The per-notebook table, the notebooks in `not_run`, then each failed test's detail and each skip."""
    rows = [("notebook", "result", "passed", "failed", "skipped", "seconds")]
    for run in runs:
        rows.append((
            run.name, "FAILED" if run.failed else "ok", str(run.count("PASSED")),
            str(run.count("FAILED")), str(run.count("SKIPPED")), f"{run.seconds:.0f}",
        ))
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    lines = ["  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip() for row in rows]
    if not_run:
        lines.append(f"\nnot run (count as failed): {', '.join(not_run)}")
    for run in runs:
        if run.problem:
            lines.append(f"\n{run.name}: {run.problem}")
        for test, (status, detail) in (run.results or {}).items():
            if status == "FAILED":
                lines.append(f"\n{run.name}::{test} FAILED\n{detail}")
            elif status == "SKIPPED":
                lines.append(f"{run.name}::{test} SKIPPED ({detail})")
    return "\n".join(lines)


def _raise_on_sigterm(signum: int, frame: Optional[FrameType]) -> None:
    raise SystemExit(f"stopped by signal {signum}")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0].strip())
    parser.add_argument("--session", required=True, help="Colab session name")
    parser.add_argument("--auth", choices=("oauth2", "adc"), help="the Colab CLI's --auth (default: its own)")
    parser.add_argument("--ref", required=True, help="the pushed commit (or branch/tag) of davos to test")
    parser.add_argument("--owner", required=True, help="GitHub owner of the davos repository to install from")
    parser.add_argument("--log-dir", type=Path, help="save each notebook's output here")
    parser.add_argument("notebooks", nargs="+", type=Path, metavar="NOTEBOOK")
    args = parser.parse_args(argv)
    missing = [str(nb) for nb in args.notebooks if not nb.is_file()]
    if missing:
        parser.error(f"no such notebook: {', '.join(missing)}")

    values = template_values(args.ref, args.owner)
    colab = Colab(args.session, args.auth)
    signal.signal(signal.SIGTERM, _raise_on_sigterm)
    runs: list[NotebookRun] = []
    started = time.monotonic()
    try:
        colab.check("new")
        run_notebooks(colab, args.notebooks, values, args.log_dir, runs)
    except subprocess.CalledProcessError as e:
        # a failed `colab new`/`install`/`upload`/`restart-kernel`: the
        # notebooks not run count as failed
        print(f"\nstopping early: {' '.join(e.cmd[1:])} exited with status {e.returncode}", file=sys.stderr)
    finally:
        # also when another error or a signal ends the run: the session is
        # stopped and the notebooks run so far are reported; a second
        # SIGTERM can't interrupt the stop
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        stopped = colab.stop()
        not_run = [notebook.name for notebook in args.notebooks[len(runs):]]
        print(f"\nhosted Colab: {len(runs)} of {len(args.notebooks)} notebooks in {time.monotonic() - started:.0f} s")
        print(report(runs, not_run), flush=True)
        if stopped != 0:
            print(f"colab stop -s {args.session} exited with status {stopped}", file=sys.stderr)
    return 1 if not_run or any(run.failed for run in runs) or stopped != 0 else 0


if __name__ == "__main__":
    sys.exit(main())
