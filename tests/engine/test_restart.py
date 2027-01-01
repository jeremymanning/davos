"""
The restart decision for an imported-package conflict (spec §5.4, §7; D4).

Real kernels with a real notebook Project (`nb_env`). The kernels have no
front-end, so davos's JavaScript never runs: a restart requested from the
kernel never happens, which is exactly the "front-end can't restart" case
of Review Focus 3. Where a test needs the restart a front-end would do, it
restarts the kernel itself, the way Jupyter does (`restart_kernel`, which
keeps the kernel id), or interrupts it (`interrupt_kernel`, the Stop
button). Review Focus 4 (the rerun recreates the conflict) is covered by
the restart marker.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import secrets
import shutil
import signal
import subprocess
import time
from collections.abc import Iterator, Sequence
from pathlib import Path

import pytest

from .helpers import (
    IDE_ENV_VARS,
    Kernel,
    _run_cells,
    ipython_script,
    make_notebook,
    open_session,
    require_or_skip,
    run_in_kernel,
    run_in_session_kernel,
    start_jupyter_server,
)

MARKER_GLOB = ".davos-restart*.json"


def manual_note(ide: str | None = None, dist: str = "termcolor") -> str:
    """The note for restarting by hand: run the smuggle first (10b), not "run the cells again"; before any code that
    imports the package, which can be an earlier line of the smuggle's own cell (review 11, M1)."""
    where = f" (in {ide}: the notebook toolbar's Restart button)" if ide is not None else ""
    return f"Restart the kernel{where}, then run this smuggle before any code that imports {dist}."


MANUAL_NOTE = manual_note()


def stopped_waiting_note(dist: str = "termcolor") -> str:
    """davos's wait was interrupted: by the user, or because the kernel is being restarted (Jupyter interrupts it
    first). The cell can show this note after the restart, so it is true then too (wave 14)."""
    return f"Unless the kernel has just been restarted, restart it. Then run this smuggle before any code that imports {dist}."


# review 11, M1: the code that imports the old version again can be a cell above or an earlier line of the smuggle's
# own cell
LOOP_NOTE = (
    "Restarting the kernel did not resolve this conflict: code that runs before this smuggle (in a cell above, or "
    "earlier in this cell) imports the old version again. Change that code so this smuggle runs first, then restart "
    "the kernel and run the cells again."
)
# what Jupyter's auto_restart_rerun prints just before it waits
WAITING = "davos asked the notebook to restart the kernel and rerun the cells"


def timeout_note(timeout: float, dist: str = "termcolor") -> str:
    """10c: the timeout note says to run the smuggle first; the menu item that reruns the cells does that only if no
    code before the smuggle imports the package. Review 11, M3: the note is also given in the classic Notebook (and
    the kernel can't tell which front-end it is in), whose Kernel menu has no such item, so the hint names the
    front-ends that have it. Review 13, I1: it names no cause (the kernel can't know it): the restart dialog may
    still be open, or was cancelled, the front-end may not run davos's JavaScript, or a restart may still come."""
    return (
        f"davos asked the notebook to restart the kernel and rerun the cells up to this one, but the kernel was "
        f"not restarted within {timeout:g} s. If the notebook is still asking whether to restart the kernel, you can "
        f"answer it now. Otherwise, restart the kernel yourself, then run this smuggle before any code that imports "
        f"{dist} (in JupyterLab and Notebook 7, Kernel > Restart Kernel and Run up to Selected Cell does that if no "
        f"code before this smuggle imports {dist})."
    )


# review 11, M4: the unwritable-marker warning names what the failure changes on each path
NO_MARKER_WARNING_START = "davos could not write its restart marker in its Project folder (PermissionError"
NO_MARKER_AUTO_RERUN = (
    "so it did not ask the notebook to restart the kernel, and it will not notice if a restart brings this "
    "conflict back."
)
NO_MARKER_BUTTON = (
    "so it displays no restart button in the classic Notebook, and it will not notice if a restart brings this "
    "conflict back."
)


def ide_note(ide: str) -> str:
    return manual_note(ide)


# the conflict cell's message when a note follows it: the note carries the
# restart advice, so the message only names the alternative (R1)
DEFERRED_MESSAGE = (
    "termcolor 2.4.0 is already imported; smuggling termcolor would change it to 2.3.0 "
    "(running this smuggle before termcolor is imported avoids this)."
)


# the same conflict where no note is added (an IPython shell without a kernel): the message keeps its own advice
UNDEFERRED_MESSAGE = (
    "termcolor 2.4.0 is already imported; smuggling termcolor would change it to 2.3.0. "
    "Restart the interpreter, or smuggle this before importing termcolor."
)


def assert_restart_advice_once(res: dict[str, object], note: str) -> None:
    """The message carries no restart advice (the note does), so the advice appears exactly once."""
    notes = res["notes"]
    assert isinstance(notes, list) and notes == [note], res
    message = str(res["msg"])
    # (IPython < 8.14 appends the notes to str(error): the first line is the message itself)
    assert message.splitlines()[0] == DEFERRED_MESSAGE, res
    assert "Restart the interpreter" not in message, res
    # the advice is in the note alone: the message line has no "restart" in it
    assert "estart" not in message.splitlines()[0], res


# "No wait": the tests that must not wait set restart_timeout to 30 s or more,
# so a wait would take at least that long. The time measured includes the
# installer's dry run (0.6 s locally, up to 2.6 s on CI's macOS runners), so
# the bound is well above that and well below the timeout.
NO_WAIT = 10

SMUGGLE_240 = "smuggle termcolor  # pip: termcolor==2.4.0"


def conflict_cell(version: str = "2.3.0", before: str = "", after: str = "") -> str:
    """Smuggle termcolor `version`; print what the conflict error carried (and davos's restart warnings) as JSON."""
    return (
        before
        + "t = time.monotonic()\n"
        "with warnings.catch_warnings(record=True) as rec:\n"
        "    warnings.simplefilter('always')\n"
        "    try:\n"
        f"        smuggle termcolor  # pip: termcolor=={version}\n"
        "    except davos.core.exceptions.ImportedPackageConflictError as e:\n"
        "        err = e\n"
        "    else:\n"
        "        err = None\n"
        "elapsed = time.monotonic() - t\n"
        + after
        + "print(json.dumps({'elapsed': elapsed, 'notes': getattr(err, '__notes__', []), 'msg': str(err),\n"
        "                  'warnings': [str(w.message) for w in rec if 'restart' in str(w.message)]}))"
    )


def first_cell(setup: str = "", before: str = "") -> str:
    """Import davos (after `before`), run `setup`, print the active Project's folder."""
    return before + "import davos, json, time, warnings\n" + setup + "\nprint(davos.config.project.project_dir)"


def conflict_cells(setup: str, before: str = "") -> list[str]:
    """Cell 1 imports davos and runs `setup`; then termcolor 2.4.0; then 2.3.0 (the conflict)."""
    return [first_cell(setup, before), SMUGGLE_240, conflict_cell()]


def run_conflict(cells: Sequence[str], env: dict[str, str]) -> tuple[Path, dict[str, object]]:
    """(the Project folder, the conflict cell's JSON)."""
    lines = run_in_kernel(cells, env).splitlines()
    return Path(lines[0]), json.loads(lines[-1])


def markers(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.glob(MARKER_GLOB))


@pytest.fixture
def kernels() -> Iterator[list[Kernel]]:
    """Start kernels with `kernels.append(Kernel(env))`; all are shut down afterwards."""
    started: list[Kernel] = []
    try:
        yield started
    finally:
        for kernel in started:
            kernel.close()


# the kernel process writes to its own stderr (fd 2), as ipykernel's and debugpy's logs do
KERNEL_FD_STDERR = "import sys\nsys.__stderr__.write('kernel-process-stderr\\n')\nsys.__stderr__.flush()\nprint('ran')"


def test_kernel_stderr_stays_off_the_terminal_across_restarts(nb_env, kernels, capfd):
    """F10: `Kernel`'s process log (before and after a restart) goes to a file, not the test output."""
    kernels.append(k := Kernel(nb_env))
    assert k.run([KERNEL_FD_STDERR]) == "ran\n"
    k.restart()
    assert k.run([KERNEL_FD_STDERR]) == "ran\n"
    captured = capfd.readouterr()
    assert "kernel-process-stderr" not in captured.out + captured.err
    assert "IPKernelApp" not in captured.out + captured.err


def test_kernel_stderr_is_attached_to_errors(nb_env, kernels, capfd):
    """F10: an error from `Kernel` carries the kernel process's log (both runs, across the restart)."""
    kernels.append(k := Kernel(nb_env))
    k.run([KERNEL_FD_STDERR])
    k.restart()
    with pytest.raises(ValueError, match="deliberate") as excinfo:
        k.run([KERNEL_FD_STDERR, "raise ValueError('deliberate')"])
    (note,) = excinfo.value.__notes__
    assert note.startswith("kernel log (stderr of the kernel process):\n")
    assert note.count("kernel-process-stderr") == 2, note
    with pytest.raises(AssertionError, match="deliberate") as excinfo:
        k.read(k.start("raise KeyError('deliberate')"))
    assert excinfo.value.__notes__[0].startswith("kernel log (stderr of the kernel process):\n")
    assert "kernel-process-stderr" not in capfd.readouterr().err


@pytest.mark.skipif(not hasattr(os, "fork"), reason="the stand-in for the old kernel's leftover process forks")
def test_kernel_restart_works_while_the_old_ports_are_still_held(nb_env, kernels):
    """Flake investigation, F1: jupyter_client starts the restarted kernel even when the old one is still there 5 s
    after its SIGKILL (seen once, under heavy system load), and on the old ports the new kernel can't bind
    (EADDRINUSE). The stand-in for that old process: a child the kernel forks into its own session, which keeps the
    kernel's listening sockets after the kernel has exited. `Kernel.restart` asks for fresh ports, so the restarted
    kernel starts and runs a cell."""
    kernels.append(k := Kernel(nb_env))
    holder = int(k.run([
        "import os, time\n"
        "pid = os.fork()\n"
        "if pid == 0:\n"
        "    os.setsid()\n"
        "    time.sleep(60)\n"
        "    os._exit(0)\n"
        "print(pid)"
    ]).split()[0])
    try:
        k.restart()
        assert k.run(["print('after', 1)"]) == "after 1\n"
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(holder, signal.SIGKILL)


def restart_during_wait(kernel: Kernel, setup: str = "") -> Path:
    """
    Session 1: termcolor 2.4.0, then 2.3.0 with auto_rerun; while davos waits,
    restart the kernel as the front-end would. The Project folder.
    """
    project_dir = Path(kernel.run([first_cell("davos.auto_rerun = True; davos.restart_timeout = 120\n" + setup)])
                       .splitlines()[-1])
    kernel.run([SMUGGLE_240])
    kernel.read(kernel.start(conflict_cell("2.3.0")), until=WAITING)
    assert markers(project_dir) == [kernel.marker_name]
    kernel.restart()
    # the restart ended the wait; the marker is there for the next session
    assert markers(project_dir) == [kernel.marker_name]
    return project_dir


def last_json(out: str) -> dict[str, object]:
    return json.loads(out.splitlines()[-1])


# ---------------------------------------------------------------------------
# Review Focus 3: a restart the front-end can't perform
# ---------------------------------------------------------------------------
def test_auto_rerun_without_frontend_times_out(nb_env):  # Review Focus 3 (headless kernel: the JS never runs)
    project_dir, res = run_conflict(conflict_cells("davos.auto_rerun = True; davos.restart_timeout = 3"), nb_env)
    assert 3 <= res["elapsed"] < 3 + 5, res
    assert res["notes"] == [timeout_note(3)], res
    assert res["warnings"] == [], res
    # review 13, I1: the request may still restart the kernel, so the marker stays
    assert len(markers(project_dir)) == 1, markers(project_dir)


# ---------------------------------------------------------------------------
# Review Focus 4: the loop guard
# ---------------------------------------------------------------------------
def test_restart_marker_stops_a_second_restart(nb_env, kernels):  # Review Focus 4
    """The rerun after a restart davos asked for recreates the same conflict: no second restart, a note says so."""
    kernels.append(k := Kernel(nb_env))
    project_dir = restart_during_wait(k)
    out = k.run(conflict_cells("davos.auto_rerun = True; davos.restart_timeout = 120"))
    res = last_json(out)
    assert res["elapsed"] < NO_WAIT, res
    assert_restart_advice_once(res, LOOP_NOTE)
    assert markers(project_dir) == []


def test_loop_note_is_given_once_per_restart(nb_env, kernels):  # Task 6 re-review (fix round 2, item 4)
    """After the loop note, the same conflict (e.g. once the cell above is fixed) gets a restart request again."""
    kernels.append(k := Kernel(nb_env))
    project_dir = restart_during_wait(k)
    res = last_json(k.run(conflict_cells("davos.auto_rerun = True; davos.restart_timeout = 120")))
    assert res["notes"] == [LOOP_NOTE], res
    res = last_json(k.run(["davos.restart_timeout = 2", conflict_cell()]))
    assert res["notes"] == [timeout_note(2)], res
    # review 13, I1: the request may still restart the kernel, so the marker stays
    assert markers(project_dir) == [k.marker_name]


def test_loop_guard_lasts_until_the_cell_ends(nb_env, kernels):  # Task 6 re-review 2, N1
    """
    A cell that catches the conflict error and smuggles the same version again
    gets the loop note both times, without a restart; the next run gets a
    restart request again.
    """
    kernels.append(k := Kernel(nb_env))
    project_dir = restart_during_wait(k)
    retry_cell = (
        "results = []\n"
        "for attempt in range(2):\n"
        "    t = time.monotonic()\n"
        "    try:\n"
        "        smuggle termcolor  # pip: termcolor==2.3.0\n"
        "    except davos.core.exceptions.ImportedPackageConflictError as e:\n"
        "        results.append({'elapsed': time.monotonic() - t, 'notes': getattr(e, '__notes__', [])})\n"
        "print(json.dumps(results))"
    )
    out = k.run([first_cell("davos.auto_rerun = True; davos.restart_timeout = 30"), SMUGGLE_240, retry_cell])
    results = json.loads(out.splitlines()[-1])
    assert [r["notes"] for r in results] == [[LOOP_NOTE], [LOOP_NOTE]], results
    assert all(r["elapsed"] < NO_WAIT for r in results), results
    assert markers(project_dir) == []
    res = last_json(k.run(["davos.restart_timeout = 2", conflict_cell()]))
    assert res["notes"] == [timeout_note(2)], res
    # review 13, I1: the request may still restart the kernel, so the marker stays
    assert markers(project_dir) == [k.marker_name]


def test_marker_of_another_process_with_the_same_pid_counts(nb_env, kernels):  # fix round 2, item 1
    """
    A restarted kernel can get the old kernel's pid (e.g. a fresh container):
    a marker from another process is a restart even when its pid is this one.
    """
    kernels.append(k := Kernel(nb_env))
    project_dir = Path(k.run([first_cell("davos.auto_rerun = True; davos.restart_timeout = 30")]).splitlines()[-1])
    pid = int(k.run(["import os; print(os.getpid())"]).splitlines()[-1])
    k.run([SMUGGLE_240])
    # what the previous kernel process (same pid, its own token) wrote before the restart
    (project_dir / k.marker_name).write_text(json.dumps({
        "conflicts": [["termcolor", "2.3.0"]], "pid": pid, "token": secrets.token_hex(16), "time": time.time(),
    }))
    res = last_json(k.run([conflict_cell()]))
    assert res["notes"] == [LOOP_NOTE], res
    assert res["elapsed"] < NO_WAIT, res
    assert markers(project_dir) == []


def test_loop_guard_keys_on_the_version_restarted_for(nb_env, kernels):  # Task 6 review I2
    """After a restart for 2.4.0 -> 2.3.0, a later change 2.3.0 -> 2.2.0 gets a restart as usual."""
    kernels.append(k := Kernel(nb_env))
    project_dir = restart_during_wait(k)
    # the rerun: cell 2 now smuggles 2.3.0 (fine after the restart); later the pin changes again
    out = k.run([first_cell("davos.auto_rerun = True; davos.restart_timeout = 3"),
                 "smuggle termcolor  # pip: termcolor==2.3.0",
                 conflict_cell("2.2.0")])
    res = last_json(out)
    assert 3 <= res["elapsed"] < 3 + 5, res
    assert res["notes"] == [timeout_note(3)], res
    # review 13, I1: the request may still restart the kernel, so the marker stays
    assert markers(project_dir) == [k.marker_name]


def test_project_set_after_import_keeps_the_loop_guard(nb_env, kernels):  # Task 6 review M5 (c)
    """A Project activated after `import davos`: its marker is read at the conflict."""
    kernels.append(k := Kernel(nb_env))
    project_dir = restart_during_wait(k, setup="davos.project = 'named-project'")
    assert project_dir.name == "named-project"
    out = k.run(conflict_cells("davos.project = 'named-project'; davos.auto_rerun = True; davos.restart_timeout = 120"))
    res = last_json(out)
    assert res["notes"] == [LOOP_NOTE], res
    assert res["elapsed"] < NO_WAIT, res
    assert markers(project_dir) == []


def test_two_kernels_on_one_project_keep_their_own_markers(nb_env, kernels):  # Task 6 review M4
    """Kernel B's conflict doesn't consume kernel A's marker (A is waiting for its restart)."""
    kernels.append(a := Kernel(nb_env))
    kernels.append(b := Kernel(nb_env))
    shared = "davos.project = 'shared-project'; "
    project_dir = Path(a.run([first_cell(shared + "davos.auto_rerun = True; davos.restart_timeout = 120")])
                       .splitlines()[-1])
    a.run([SMUGGLE_240])
    a.read(a.start(conflict_cell("2.3.0")), until=WAITING)
    assert markers(project_dir) == [a.marker_name]
    # B: same Project, same conflict, while A waits
    res = last_json(b.run(conflict_cells(shared + "davos.auto_rerun = True; davos.restart_timeout = 2")))
    assert res["notes"] == [timeout_note(2)], res
    # review 13, I1: B's request may still restart B, so B's marker stays too
    assert markers(project_dir) == sorted([a.marker_name, b.marker_name])
    # A restarts and reruns: its own marker stops a second restart
    a.restart()
    res = last_json(a.run(conflict_cells(shared + "davos.auto_rerun = True; davos.restart_timeout = 120")))
    assert res["notes"] == [LOOP_NOTE], res
    assert markers(project_dir) == [b.marker_name]


def test_stale_markers_are_ignored_and_cleaned(nb_env, kernels):
    """
    This kernel's marker older than a day doesn't count as a restart; other
    kernels' markers older than a day are deleted, newer ones are left alone.
    """
    kernels.append(k := Kernel(nb_env))
    project_dir = Path(k.run([first_cell()]).splitlines()[-1])
    two_days_ago = time.time() - 2 * 86400
    (project_dir / k.marker_name).write_text(
        json.dumps({"conflicts": [["termcolor", "2.3.0"]], "time": two_days_ago}))
    old_other = project_dir / ".davos-restart-other-old.json"
    new_other = project_dir / ".davos-restart-other-new.json"
    for path in (old_other, new_other):
        path.write_text(json.dumps({"conflicts": [["termcolor", "2.3.0"]], "time": time.time()}))
    os.utime(old_other, (two_days_ago, two_days_ago))
    k.restart()
    res = last_json(k.run(conflict_cells("davos.auto_rerun = True; davos.restart_timeout = 1")))
    assert 1 <= res["elapsed"] < 1 + 5, res
    assert res["notes"] == [timeout_note(1)], res
    # (this kernel's own marker is the new request's: review 13, I1)
    assert markers(project_dir) == sorted([k.marker_name, new_other.name])


@pytest.mark.parametrize("corruption", ["huge-time", "deep-json", "not-json", "directory"])
def test_corrupt_marker_does_not_break_import(nb_env, kernels, corruption):  # Task 6 review I1
    """`import davos` never raises: an unusable marker is ignored (deleted if it's a file) with one warning."""
    kernels.append(k := Kernel(nb_env))
    project_dir = Path(k.run([first_cell()]).splitlines()[-1])
    path = project_dir / k.marker_name
    if corruption == "huge-time":
        path.write_text('{"conflicts": [["termcolor", "2.3.0"]], "time": 1' + "0" * 400 + "}")
    elif corruption == "deep-json":
        path.write_text("[" * 100_000 + "]" * 100_000)
    elif corruption == "not-json":
        path.write_bytes(b"\xff\xfe not json")
    else:
        path.mkdir()
    k.restart()
    out = k.run([
        "import json, warnings\n"
        "with warnings.catch_warnings(record=True) as rec:\n"
        "    warnings.simplefilter('always')\n"
        "    import davos\n"
        "print(json.dumps([str(w.message) for w in rec if 'restart marker' in str(w.message)]))"
    ])
    found = json.loads(out.splitlines()[-1])
    assert len(found) == 1 and found[0].startswith(f"davos ignored an unusable restart marker {k.marker_name}"), found
    assert path.is_dir() if corruption == "directory" else not path.exists()


# ---------------------------------------------------------------------------
# where the marker can't (or mustn't) be written
# ---------------------------------------------------------------------------
@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root ignores directory permissions")
def test_unwritable_project_folder_gets_a_warning_and_no_restart_request(nb_env, kernels):  # review M3, M5 (d)
    kernels.append(k := Kernel(nb_env))
    project_dir = Path(k.run([first_cell("davos.auto_rerun = True; davos.restart_timeout = 30")]).splitlines()[-1])
    k.run([SMUGGLE_240])
    project_dir.chmod(0o555)
    try:
        res = last_json(k.run([conflict_cell()]))
    finally:
        project_dir.chmod(0o755)
    assert res["elapsed"] < NO_WAIT, res
    assert res["notes"] == [MANUAL_NOTE], res
    assert len(res["warnings"]) == 1, res
    assert res["warnings"][0].startswith(NO_MARKER_WARNING_START), res
    assert res["warnings"][0].endswith(NO_MARKER_AUTO_RERUN), res
    assert markers(project_dir) == []


def test_marker_symlink_is_not_followed(nb_env, kernels, tmp_path):  # review M5
    """A symbolic link at the marker's path is neither read nor written through."""
    kernels.append(k := Kernel(nb_env))
    project_dir = Path(k.run([first_cell("davos.auto_rerun = True; davos.restart_timeout = 3")]).splitlines()[-1])
    k.run([SMUGGLE_240])
    outside = tmp_path / "outside.json"
    content = json.dumps({"conflicts": [["termcolor", "2.3.0"]], "time": time.time()})
    outside.write_text(content)
    (project_dir / k.marker_name).symlink_to(outside)
    res = last_json(k.run([conflict_cell()]))
    # not read: a restart is asked for (no loop note); not written: the outside file is unchanged
    assert res["notes"] == [timeout_note(3)], res
    assert len(res["warnings"]) == 1 and "davos ignored an unusable restart marker" in res["warnings"][0], res
    assert outside.read_text() == content
    # the link was removed; the marker is a new regular file, for the restart asked for (review 13, I1)
    assert markers(project_dir) == [k.marker_name] and not (project_dir / k.marker_name).is_symlink()


def test_symlinked_project_folder_gets_no_marker(nb_env, kernels, tmp_path):  # review M5
    """A Project folder replaced by a symbolic link is refused before any restart logic: nothing is written there."""
    kernels.append(k := Kernel(nb_env))
    project_dir = Path(k.run([first_cell("davos.auto_rerun = True; davos.restart_timeout = 30")]).splitlines()[-1])
    k.run([SMUGGLE_240])
    moved = tmp_path / "moved"
    project_dir.rename(moved)
    project_dir.symlink_to(moved, target_is_directory=True)
    out = k.run([
        "try:\n"
        "    smuggle termcolor  # pip: termcolor==2.3.0\n"
        "except Exception as e:\n"
        "    print(type(e).__name__)"
    ])
    assert out.splitlines()[-1] == "ProjectEnvironmentError", out
    assert markers(moved) == []


STDOUT_CLOSED = "import io, sys\n_stdout = sys.stdout\nsys.stdout = io.StringIO()\nsys.stdout.close()\n"


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root ignores directory permissions")
@pytest.mark.parametrize("failure", ["unwritable-folder", "closed-stdout"])
def test_warnings_as_errors_cannot_replace_the_conflict_error(nb_env, kernels, failure):  # fix round 2, item 2
    """
    With warnings as errors, davos's restart warnings go to stderr; the conflict error is raised.

    `-W error::RuntimeWarning` (PYTHONWARNINGS): davos's warnings are
    RuntimeWarnings, so for davos this is `-W error`; a plain `error` also
    turns jupyter_client 7.4.9's own DeprecationWarnings (Colab's pin) into
    errors, and that kernel then dies at startup.
    """
    nb_env["PYTHONWARNINGS"] = "error::RuntimeWarning"
    kernels.append(k := Kernel(nb_env))
    project_dir = Path(k.run([first_cell("davos.auto_rerun = True; davos.restart_timeout = 30")]).splitlines()[-1])
    assert k.run(["import sys; print(sys.warnoptions)"]).strip() == "['error::RuntimeWarning']"
    k.run([SMUGGLE_240])
    cell = (
        "try:\n"
        "    smuggle termcolor  # pip: termcolor==2.3.0\n"
        "except davos.core.exceptions.ImportedPackageConflictError as e:\n"
        "    err = e\n"
    )
    if failure == "closed-stdout":
        cell = STDOUT_CLOSED + cell + "sys.stdout = _stdout\n"
    cell += "print(json.dumps({'type': type(err).__name__, 'notes': getattr(err, '__notes__', [])}))"
    if failure == "unwritable-folder":
        project_dir.chmod(0o555)
    try:
        out = _run_cells(k.client, [cell], 300, include_stderr=True)
    finally:
        project_dir.chmod(0o755)
    res = json.loads(next(line for line in out.splitlines() if line.startswith("{")))
    assert res["type"] == "ImportedPackageConflictError", out
    if failure == "unwritable-folder":
        assert res["notes"] == [MANUAL_NOTE], out
        assert "RuntimeWarning: davos could not write its restart marker" in out, out
    else:
        assert res["notes"] == [], out
        assert "RuntimeWarning: davos could not offer a kernel restart for this conflict (ValueError" in out, out
    assert markers(project_dir) == []


def test_restart_failure_is_reported_as_a_warning(nb_env, kernels):  # review M3
    """Something failing inside the restart logic: the conflict error still arrives, a warning names the failure."""
    kernels.append(k := Kernel(nb_env))
    project_dir = Path(k.run([first_cell("davos.auto_rerun = True; davos.restart_timeout = 30")]).splitlines()[-1])
    k.run([SMUGGLE_240])
    # a closed stdout: auto_restart_rerun's message can't be printed
    res = last_json(k.run([conflict_cell(
        before=STDOUT_CLOSED,
        after="sys.stdout = _stdout\n",
    )]))
    assert res["msg"].startswith("termcolor 2.4.0 is already imported"), res
    # no note follows, so the message keeps its own restart advice
    assert "Restart the interpreter, or smuggle this before importing termcolor." in res["msg"], res
    assert res["notes"] == [], res
    assert res["warnings"] == [
        "davos could not offer a kernel restart for this conflict (ValueError: I/O operation on closed file)."
    ], res
    assert res["elapsed"] < NO_WAIT, res
    assert markers(project_dir) == []


# ---------------------------------------------------------------------------
# the user stops the wait
# ---------------------------------------------------------------------------
def test_interrupting_the_wait_gives_a_note(nb_env, kernels):  # review M5 (Ctrl-C / Stop button)
    kernels.append(k := Kernel(nb_env))
    project_dir = Path(k.run([first_cell("davos.auto_rerun = True; davos.restart_timeout = 120")]).splitlines()[-1])
    k.run([SMUGGLE_240])
    msg_id = k.start(conflict_cell())
    k.read(msg_id, until=WAITING)
    k.wait_for_display(msg_id)  # the wait follows (IPython can swallow an interrupt during the display)
    k.manager.interrupt_kernel()
    res = last_json(k.read(msg_id))
    assert_restart_advice_once(res, stopped_waiting_note())
    assert res["elapsed"] < 60, res
    # the marker stays (Jupyter interrupts the kernel before a restart too) ...
    assert markers(project_dir) == [k.marker_name]
    # ... but in this process it is no sign of a restart: the same conflict gets a restart request again
    res = last_json(k.run(["davos.restart_timeout = 2", conflict_cell()]))
    assert res["notes"] == [timeout_note(2)], res
    # review 13, I1: the request may still restart the kernel, so the marker stays
    assert markers(project_dir) == [k.marker_name]


# ---------------------------------------------------------------------------
# who gets which note
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("ide", ["VS Code", "PyCharm"])
def test_vscode_and_pycharm_get_manual_messages(nb_env, ide):
    """IDE markers as the IDEs provide them (U3): VS Code's user-namespace name, PyCharm's environment variable."""
    setup = "davos.auto_rerun = True; davos.restart_timeout = 30\n"
    if ide == "VS Code":
        setup += "get_ipython().user_ns['__vsc_ipynb_file__'] = davos.config.project.name\n"
    else:
        nb_env["PYCHARM_HOSTED"] = "1"
    project_dir, res = run_conflict(conflict_cells(setup), nb_env)
    assert res["elapsed"] < NO_WAIT, res
    assert res["notes"] == [ide_note(ide)], res
    assert_restart_advice_once(res, ide_note(ide))
    assert markers(project_dir) == []


# F5: what an IDE's terminal passes on to a `jupyter lab` started in it, and so
# to the kernels of the notebooks open in the browser. VS Code sets VSCODE_PID
# in its main process (`process.env.VSCODE_PID=String(process.pid)` in its
# out/main.js), so every process it starts has it; a JetBrains terminal sets
# TERMINAL_EMULATOR=JetBrains-JediTerm.
INHERITED_IDE_VARS = {
    "vscode-terminal": {"VSCODE_PID": "4242"},
    "jetbrains-terminal": {"PYCHARM_HOSTED": "1", "TERMINAL_EMULATOR": "JetBrains-JediTerm"},
}


@pytest.mark.parametrize("auto_rerun", [False, True], ids=["no-auto-rerun", "auto-rerun"])
@pytest.mark.parametrize("terminal", sorted(INHERITED_IDE_VARS))
def test_browser_notebook_of_a_server_started_in_an_ide_terminal_is_no_ide(tmp_path, terminal, auto_rerun):
    """F5: IDE variables a browser notebook's kernel inherited from the server's terminal don't make it an IDE notebook.

    A real JupyterLab server started with the terminal's variables, and a
    notebook session it runs (as a browser would open it): davos asks for the
    restart as in any Jupyter notebook. No front-end runs davos's
    JavaScript here, so with `auto_rerun` the wait runs out (2 s).
    """
    missing = [m for m in ("jupyter_server", "jupyterlab") if importlib.util.find_spec(m) is None]
    if missing:
        require_or_skip("jupyter-servers", f"{', '.join(missing)} not importable: no real server to run")
    make_notebook(tmp_path / "root" / "nb.ipynb")
    # (the other markers davos reads are cleared, in case this test runs in an IDE)
    env = {"DAVOS_HOME": str(tmp_path / "home"), **dict.fromkeys(IDE_ENV_VARS, ""), **INHERITED_IDE_VARS[terminal]}
    setup = f"davos.auto_rerun = {auto_rerun}; davos.restart_timeout = {2 if auto_rerun else 30}"
    with start_jupyter_server("lab", tmp_path / "root", env) as server:
        kid = open_session(server, "nb.ipynb")
        out = run_in_session_kernel(server, kid, [*conflict_cells(setup), "import os; print(json.dumps(dict(os.environ)))"],
                                    timeout=600)
    *_, conflict, kernel_env = out.splitlines()
    kernel_env = json.loads(kernel_env)
    # the kernel really inherited the terminal's variables
    assert {k: kernel_env.get(k) for k in INHERITED_IDE_VARS[terminal]} == INHERITED_IDE_VARS[terminal]
    res = json.loads(conflict)
    assert res["notes"] == [timeout_note(2) if auto_rerun else MANUAL_NOTE], res
    assert_restart_advice_once(res, timeout_note(2) if auto_rerun else MANUAL_NOTE)


def test_ipython_shell_with_ide_variables_gets_no_note(run_script):
    """F5: an IPython shell without a kernel (e.g. in an IDE's terminal or run window) runs no IDE notebook."""
    epilogue = (
        "sh.run_cell('try:\\n    smuggle termcolor  # pip: termcolor==2.3.0\\n'\n"
        "            'except davos.core.exceptions.ImportedPackageConflictError as e:\\n'\n"
        "            '    print(\"NOTES\", getattr(e, \"__notes__\", []))\\n    print(\"MSG\", str(e))')\n"
    )
    r = run_script(ipython_script(SMUGGLE_240, epilogue=epilogue), env={"VSCODE_PID": "4242", "PYCHARM_HOSTED": "1"})
    assert r.returncode == 0, r.stderr
    # T2: no kernel, so no note (there is no kernel to restart and there are no cells): the message keeps its advice
    assert "NOTES []" in r.stdout, r.stdout
    assert f"MSG {UNDEFERRED_MESSAGE}" in r.stdout, r.stdout


def test_conflict_without_auto_rerun_gets_manual_note(nb_env):
    """Jupyter without auto_rerun: the restart prompt is displayed without waiting; the note says how to restart.
    10c: the restart marker is written for the button's rerun (the loop guard), as for auto_rerun."""
    project_dir, res = run_conflict(conflict_cells("davos.restart_timeout = 30"), nb_env)
    assert res["elapsed"] < NO_WAIT, res
    assert res["notes"] == [MANUAL_NOTE], res
    assert_restart_advice_once(res, MANUAL_NOTE)
    assert len(markers(project_dir)) == 1, markers(project_dir)


def _parent_termcolor(nb_env: dict[str, str], tmp_path: Path) -> None:
    """termcolor 2.4.0 in a folder on the kernel's PYTHONPATH: a package the environment ships (outside the dev venv)."""
    uv = shutil.which("uv")
    if uv is None:
        require_or_skip("uv", "the parent copy of termcolor is installed with `uv pip install --target`")
    parent = tmp_path / "parent"
    # F8: the "parent" termcolor is outside the dev environment (pip-freeze gate)
    subprocess.run(
        [uv, "pip", "install", "--quiet", "--target", str(parent), "termcolor==2.4.0"],
        check=True, capture_output=True, text=True,
    )
    nb_env["PYTHONPATH"] = os.pathsep.join(p for p in (str(parent), nb_env.get("PYTHONPATH", "")) if p)


@pytest.mark.parametrize("path", ["Jupyter", "VS Code", "PyCharm"])
def test_conflict_with_a_package_a_cell_imported_says_to_smuggle_it_first(nb_env, kernels, tmp_path, path):
    """10b: the environment ships termcolor 2.4.0; a cell imports it after `import davos`, and a later cell smuggles
    2.3.0. Nothing is installed (the conflict is found before installing), so rerunning the cells in the same order
    would raise the same error again: the note says to restart the kernel and run the smuggle before the cell that
    imports termcolor (with the IDE's Restart button in VS Code and PyCharm), not to run the cells again. "Jupyter":
    without auto_rerun. Followed after a restart, the note's advice loads 2.3.0 from the Project, also in the cell
    that imports termcolor after the smuggle."""
    _parent_termcolor(nb_env, tmp_path)
    setup = "davos.restart_timeout = 30\n"
    ide = None
    if path == "VS Code":
        ide = path
        setup = "davos.auto_rerun = True; " + setup + "get_ipython().user_ns['__vsc_ipynb_file__'] = davos.config.project.name\n"
    elif path == "PyCharm":
        ide = path
        setup = "davos.auto_rerun = True; " + setup
        nb_env["PYCHARM_HOSTED"] = "1"
    kernels.append(k := Kernel(nb_env))
    project_dir = Path(k.run([first_cell(setup)]).splitlines()[-1])
    k.run(["import termcolor\nprint(termcolor.__file__)"])
    res = last_json(k.run([conflict_cell()]))
    assert res["elapsed"] < NO_WAIT, res
    assert_restart_advice_once(res, manual_note(ide))
    assert "run the cells again" not in str(res["notes"]), res
    # 10c: in Jupyter the restart marker is written for the classic Notebook's button (the loop guard); IDEs get none
    assert markers(project_dir) == ([] if ide else [k.marker_name])
    # follow the note: restart, then the smuggle before the cell that imports termcolor
    k.restart()
    k.run([first_cell(setup), "smuggle termcolor  # pip: termcolor==2.3.0"])
    # the restarted kernel read (and deleted) the marker; the smuggle had no conflict
    assert markers(project_dir) == []
    out = k.run(["import importlib.metadata, termcolor\n"
                 "print(importlib.metadata.version('termcolor'), termcolor.__file__)"])
    version, where = out.split()
    assert version == "2.3.0", out
    assert Path(where).is_relative_to(project_dir), (out, project_dir)


# what `prompt_restart_rerun_buttons` displays in Jupyter (the classic Notebook's button; a no-op elsewhere)
BUTTON_JS = "displayButtonPrompt("


def run_collecting_displays(k: Kernel, cell: str) -> tuple[str, list[str]]:
    """Run `cell`; (its stdout, the JavaScript of each display_data it published)."""
    msg_id = k.start(cell)
    out: list[str] = []
    shown: list[str] = []
    deadline = time.monotonic() + 300
    while True:
        msg = k.client.get_iopub_msg(timeout=max(0.1, deadline - time.monotonic()))
        if msg["parent_header"].get("msg_id") != msg_id:
            continue
        kind, content = msg["msg_type"], msg["content"]
        if kind == "stream" and content["name"] == "stdout":
            out.append(content["text"])
        elif kind == "display_data":
            shown.append(str(content["data"].get("application/javascript", "")))
        elif kind == "error":
            raise AssertionError("\n".join(content["traceback"]))
        elif kind == "status" and content["execution_state"] == "idle":
            return "".join(out), shown


def test_button_rerun_that_recreates_conflict_gets_the_loop_note(nb_env, kernels, tmp_path):
    """10c: Jupyter without auto_rerun displays the classic Notebook's "Restart Kernel and Rerun Cells" button, a
    rerun davos asks for: it gets the same restart marker as auto_rerun. A cell above imports the shipped termcolor
    2.4.0; the conflict cell displays the button and gives the manual note. The button restarts the kernel (same
    kernel id) and reruns the cells up to the conflict cell (done here as the button's JavaScript does it): the same
    conflict comes back, so davos displays no second button and gives the loop note."""
    _parent_termcolor(nb_env, tmp_path)
    kernels.append(k := Kernel(nb_env))
    cells = [first_cell("davos.restart_timeout = 30"), "import termcolor\nprint(termcolor.__file__)"]
    project_dir = Path(k.run(cells[:1]).splitlines()[-1])
    k.run(cells[1:])
    out, shown = run_collecting_displays(k, conflict_cell())
    res = last_json(out)
    assert res["elapsed"] < NO_WAIT, res
    assert_restart_advice_once(res, MANUAL_NOTE)
    assert sum(BUTTON_JS in js for js in shown) == 1, shown
    assert markers(project_dir) == [k.marker_name]
    # the button: restart, then rerun the cells up to and including the conflict cell
    k.restart()
    k.run(cells)
    out, shown = run_collecting_displays(k, conflict_cell())
    res = last_json(out)
    assert_restart_advice_once(res, LOOP_NOTE)
    assert not [js for js in shown if BUTTON_JS in js], shown
    assert markers(project_dir) == []


@pytest.mark.parametrize("project", ["none", "unwritable-folder"])
def test_button_needs_the_restart_marker(nb_env, kernels, project):
    """10c: without a Project, or when the marker can't be written in the Project's folder, there is no loop guard,
    so davos displays no button (as auto_rerun then asks for no restart); the manual note is given."""
    if project == "unwritable-folder" and hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("root ignores directory permissions")
    kernels.append(k := Kernel(nb_env))
    project_dir = Path(k.run([first_cell("davos.restart_timeout = 30")]).splitlines()[-1])
    k.run([SMUGGLE_240])
    if project == "none":
        # Projects off (installing outside a Project allowed, so the dry run finds the conflict)
        k.run(["davos.config.allow_outside_project = True\ndavos.project = None"])
    else:
        project_dir.chmod(0o555)
    try:
        out, shown = run_collecting_displays(k, conflict_cell())
    finally:
        project_dir.chmod(0o755)
    res = last_json(out)
    assert res["notes"] == [MANUAL_NOTE], res
    assert not [js for js in shown if BUTTON_JS in js], shown
    assert markers(project_dir) == []
    if project == "unwritable-folder":
        assert len(res["warnings"]) == 1, res
        assert res["warnings"][0].startswith(NO_MARKER_WARNING_START), res
        assert res["warnings"][0].endswith(NO_MARKER_BUTTON), res
    else:
        assert res["warnings"] == [], res


@pytest.mark.parametrize("auto_rerun", [False, True], ids=["without-auto_rerun", "auto_rerun"])
def test_import_earlier_in_the_smuggles_cell_gets_a_true_loop_note(nb_env, kernels, tmp_path, auto_rerun):
    """Review 11, M1: a common layout, the notebook's imports in one cell with a plain `import termcolor` before
    `smuggle termcolor` (the environment ships termcolor 2.4.0; no cell above imports it). The first note says to run
    the smuggle before any code that imports termcolor. After a restart (by hand or by the button without auto_rerun;
    asked for by davos with it), the rerun recreates the conflict: the loop note names code that runs before the
    smuggle, in the smuggle's own cell too, not only "a cell above". Followed, the loop note's advice (change the
    cell so the smuggle runs first, restart, run the cells again) loads 2.3.0 from the Project."""
    _parent_termcolor(nb_env, tmp_path)
    setup = f"davos.auto_rerun = {auto_rerun}; davos.restart_timeout = 120"
    cell = conflict_cell(before="import termcolor\n")
    kernels.append(k := Kernel(nb_env))
    project_dir = Path(k.run([first_cell(setup)]).splitlines()[-1])
    if auto_rerun:
        # davos asks for the restart and waits; the front-end restarts the kernel (done here as Jupyter does)
        k.read(k.start(cell), until=WAITING)
    else:
        res = last_json(k.run([cell]))
        assert res["elapsed"] < NO_WAIT, res
        assert_restart_advice_once(res, MANUAL_NOTE)
    assert markers(project_dir) == [k.marker_name]
    k.restart()
    # the rerun of the same cells: the cell's own `import termcolor` imports 2.4.0 again before the smuggle
    res = last_json(k.run([first_cell(setup), cell]))
    assert res["elapsed"] < NO_WAIT, res
    assert_restart_advice_once(res, LOOP_NOTE)
    assert markers(project_dir) == []
    # follow the loop note: the smuggle now runs first in that cell; restart and run the cells again
    k.restart()
    k.run([first_cell(setup), "smuggle termcolor  # pip: termcolor==2.3.0\nimport termcolor"])
    out = k.run(["import importlib.metadata, termcolor\n"
                 "print(importlib.metadata.version('termcolor'), termcolor.__file__)"])
    version, where = out.split()
    assert version == "2.3.0", out
    assert Path(where).is_relative_to(project_dir), (out, project_dir)
    assert markers(project_dir) == []


def _parent_termcolor_and_tabulate(nb_env: dict[str, str], tmp_path: Path) -> None:
    """termcolor 2.4.0 and tabulate 0.9.0 in a folder on the kernel's PYTHONPATH: two packages the environment ships
    (outside the dev venv)."""
    uv = shutil.which("uv")
    if uv is None:
        require_or_skip("uv", "the parent copies are installed with `uv pip install --target`")
    parent = tmp_path / "parent"
    subprocess.run(
        [uv, "pip", "install", "--quiet", "--target", str(parent), "termcolor==2.4.0", "tabulate==0.9.0"],
        check=True, capture_output=True, text=True,
    )
    nb_env["PYTHONPATH"] = os.pathsep.join(p for p in (str(parent), nb_env.get("PYTHONPATH", "")) if p)


IMPORT_BOTH = "import termcolor, tabulate\nprint(termcolor.__file__, tabulate.__file__)"
CATCH_TERMCOLOR = (
    "try:\n"
    "    smuggle termcolor  # pip: termcolor==2.3.0\n"
    "except Exception as e:\n"
    "    notes['termcolor'] = getattr(e, '__notes__', [])\n"
)
CATCH_TABULATE = (
    "try:\n"
    "    smuggle tabulate  # pip: tabulate==0.8.10\n"
    "except Exception as e:\n"
    "    notes['tabulate'] = getattr(e, '__notes__', [])\n"
)


def caught_conflicts_cell(*catches: str) -> str:
    """Review 12, I1: a cell that catches the conflict error around each smuggle (`catches`) and goes on; print the
    notes each error carried, and the time the cell took, as JSON."""
    return (
        "notes = {}\nt = time.monotonic()\n"
        + "".join(catches)
        + "print(json.dumps({'elapsed': time.monotonic() - t, 'notes': notes}))"
    )


def manual_note_for(dist: str) -> str:
    return manual_note(dist=dist)


@pytest.mark.parametrize("auto_rerun", [False, True], ids=["button", "auto_rerun"])
def test_two_caught_conflicts_in_one_cell_restart_once(nb_env, kernels, tmp_path, auto_rerun):
    """Review 12, I1 (the reviewer's scenario): a cell above imports termcolor and tabulate (both shipped); the next
    cell catches the error around `smuggle termcolor` (2.3.0) and around `smuggle tabulate` (0.8.10). One restart
    (asked for by davos with auto_rerun, the classic Notebook's button without), then the rerun of the same cells gets
    the loop note for both conflicts and no second restart request or button. Before the fix, each marker held only
    the newest conflict and a marker the process wrote itself was deleted at its next conflict, so every rerun asked
    for a restart again, without end.

    With auto_rerun, Jupyter's restart interrupts the waiting cell first (done here as Jupyter does: the interrupt,
    then the restart); the cell catches the error and goes on to tabulate's conflict, which asks too, and the kernel
    is shut down while davos waits for it."""
    _parent_termcolor_and_tabulate(nb_env, tmp_path)
    setup = f"davos.auto_rerun = {auto_rerun}; davos.restart_timeout = 30"
    cell = caught_conflicts_cell(CATCH_TERMCOLOR, CATCH_TABULATE)
    kernels.append(k := Kernel(nb_env))
    project_dir = Path(k.run([first_cell(setup)]).splitlines()[-1])
    k.run([IMPORT_BOTH])
    if auto_rerun:
        msg_id = k.start(cell)
        k.read(msg_id, until=WAITING)  # termcolor's request
        k.wait_for_display(msg_id)  # the wait follows (IPython can swallow an interrupt during the display)
        k.manager.interrupt_kernel()
        k.read(msg_id, until=WAITING)  # tabulate's request, after the interrupt
    else:
        out, shown = run_collecting_displays(k, cell)
        res = last_json(out)
        assert res["notes"] == {"termcolor": [manual_note_for("termcolor")],
                                "tabulate": [manual_note_for("tabulate")]}, res
        assert sum(BUTTON_JS in js for js in shown) == 2, shown
    assert markers(project_dir) == [k.marker_name]
    # the restart (the button's, or the one davos asked for), then the rerun of the cells up to the smuggles' cell
    k.restart()
    k.run([first_cell(setup), IMPORT_BOTH])
    out, shown = run_collecting_displays(k, cell)
    res = last_json(out)
    assert res["notes"] == {"termcolor": [LOOP_NOTE], "tabulate": [LOOP_NOTE]}, res
    assert res["elapsed"] < 2 * NO_WAIT, res
    assert WAITING not in out, out
    assert not [js for js in shown if BUTTON_JS in js or "davosRequestRestart" in js], shown
    assert markers(project_dir) == []


@pytest.mark.parametrize("order", ["loop-note-first", "new-conflict-first"])
def test_loop_note_and_a_new_conflict_in_one_cell_restart_once(nb_env, kernels, tmp_path, order):
    """Review 12, I1: after a restart for termcolor, the rerun cell catches termcolor's loop note and a new conflict
    (tabulate), which asks for a restart (in either order; with the new conflict first, Jupyter's interrupt lets the
    cell go on to termcolor's loop note). The next rerun gets the loop note for both: the marker carries the
    conflict that got the loop note, as well as the one the restart was asked for, and the process's own marker is
    not lost to its next conflict. Before the fix, the two conflicts took turns asking for a restart."""
    _parent_termcolor_and_tabulate(nb_env, tmp_path)
    setup = "davos.auto_rerun = True; davos.restart_timeout = 30"
    kernels.append(k := Kernel(nb_env))
    project_dir = Path(k.run([first_cell(setup)]).splitlines()[-1])
    k.run([IMPORT_BOTH])
    # session 1: termcolor alone asks for a restart
    k.read(k.start(caught_conflicts_cell(CATCH_TERMCOLOR)), until=WAITING)
    k.restart()
    catches = (CATCH_TERMCOLOR, CATCH_TABULATE) if order == "loop-note-first" else (CATCH_TABULATE, CATCH_TERMCOLOR)
    cell = caught_conflicts_cell(*catches)
    # session 2: termcolor's loop note, tabulate's request
    k.run([first_cell(setup), IMPORT_BOTH])
    msg_id = k.start(cell)
    k.read(msg_id, until=WAITING)
    k.wait_for_display(msg_id)  # the wait follows (IPython can swallow an interrupt during the display)
    if order == "new-conflict-first":
        k.manager.interrupt_kernel()
        res = last_json(k.read(msg_id))
        assert res["notes"] == {"tabulate": [stopped_waiting_note("tabulate")], "termcolor": [LOOP_NOTE]}, res
    assert markers(project_dir) == [k.marker_name]
    k.restart()
    # session 3: the loop note for both, no request
    k.run([first_cell(setup), IMPORT_BOTH])
    out = k.read(k.start(cell))
    res = last_json(out)
    assert res["notes"] == {"termcolor": [LOOP_NOTE], "tabulate": [LOOP_NOTE]}, res
    assert WAITING not in out, out
    assert markers(project_dir) == []


def test_conflict_caught_in_one_cell_and_smuggled_again_in_a_later_one_restarts_once(nb_env, kernels, tmp_path):
    """Review 12, I1 (the same conflict in two cells): a cell above imports termcolor (shipped); cell A catches the
    error around `smuggle termcolor` (2.3.0), and cell B, below it, smuggles the same version. A asks for a restart
    (rerun up to A): A gets the loop note. The user then runs B, which asks for a restart again (a later run, as
    after the cell above is fixed), and the rerun goes up to B: A gets the loop note, and B too, with no third
    restart. Before the fix, A's loop guard ended with A, so B asked for a restart in every rerun, without end."""
    _parent_termcolor_and_tabulate(nb_env, tmp_path)
    setup = "davos.auto_rerun = True; davos.restart_timeout = 30"
    cell_a = caught_conflicts_cell(CATCH_TERMCOLOR)
    cell_b = conflict_cell()
    kernels.append(k := Kernel(nb_env))
    project_dir = Path(k.run([first_cell(setup)]).splitlines()[-1])
    k.run([IMPORT_BOTH])
    # session 1: A asks for a restart; the rerun (up to A) gives A the loop note
    k.read(k.start(cell_a), until=WAITING)
    k.restart()
    res = last_json(k.run([first_cell(setup), IMPORT_BOTH, cell_a]))
    assert res["notes"] == {"termcolor": [LOOP_NOTE]}, res
    # session 2: the user runs B, which asks for a restart; the rerun goes up to B
    k.read(k.start(cell_b), until=WAITING)
    assert markers(project_dir) == [k.marker_name]
    k.restart()
    # session 3: the loop note in A and in B, no request
    k.run([first_cell(setup), IMPORT_BOTH])
    out_a = k.read(k.start(cell_a))
    assert last_json(out_a)["notes"] == {"termcolor": [LOOP_NOTE]}, out_a
    out_b = k.read(k.start(cell_b))
    res = last_json(out_b)
    assert res["notes"] == [LOOP_NOTE], res
    assert res["elapsed"] < NO_WAIT, res
    assert WAITING not in out_a + out_b, (out_a, out_b)
    assert markers(project_dir) == []


# ---------------------------------------------------------------------------
# Review 13, I1: a restart request can outlive davos's wait for it
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("auto_rerun", [True, False], ids=["auto_rerun", "auto_rerun-off-in-the-rerun"])
def test_restart_after_a_timeout_gives_the_loop_note(nb_env, kernels, tmp_path, auto_rerun):
    """A cell above imports termcolor 2.4.0; the smuggle asks for a restart and the wait times out. The restart comes
    after that (a late click on Restart in the dialog, JavaScript slower than the wait, or by hand), and the rerun
    recreates the conflict: the loop note, no second request or button. Before the fix the timeout deleted the marker,
    so the rerun asked again: with a restart that comes just after each timeout, without end."""
    _parent_termcolor(nb_env, tmp_path)
    cells = ["import termcolor\nprint(termcolor.__file__)", conflict_cell()]
    kernels.append(k := Kernel(nb_env))
    out = k.run([first_cell("davos.auto_rerun = True; davos.restart_timeout = 2"), *cells])
    project_dir = Path(out.splitlines()[0])
    res = last_json(out)
    assert_restart_advice_once(res, timeout_note(2))
    assert markers(project_dir) == [k.marker_name]
    k.restart()
    k.run([first_cell(f"davos.auto_rerun = {auto_rerun}; davos.restart_timeout = 30"), cells[0]])
    out, shown = run_collecting_displays(k, cells[1])
    res = last_json(out)
    assert_restart_advice_once(res, LOOP_NOTE)
    assert res["elapsed"] < NO_WAIT, res
    assert WAITING not in out, out
    assert not [js for js in shown if BUTTON_JS in js or "davosRequestRestart" in js], shown
    assert markers(project_dir) == []


def test_rerun_after_a_timeout_in_the_same_process_asks_again(nb_env, kernels):
    """No restart happened (e.g. the dialog was cancelled): running the cell again asks for a restart again, each
    time; the process's own marker is no sign of a restart. A restart after that has its loop guard."""
    kernels.append(k := Kernel(nb_env))
    project_dir = Path(k.run([first_cell("davos.auto_rerun = True; davos.restart_timeout = 2")]).splitlines()[-1])
    k.run([SMUGGLE_240])
    for _ in range(3):
        out, shown = run_collecting_displays(k, conflict_cell())
        res = last_json(out)
        assert res["notes"] == [timeout_note(2)], res
        assert res["elapsed"] >= 2, res
        assert WAITING in out, out
        assert sum("davosRequestRestart(element," in js for js in shown) == 1, shown
        assert markers(project_dir) == [k.marker_name]
    k.restart()
    res = last_json(k.run(conflict_cells("davos.auto_rerun = True; davos.restart_timeout = 30")))
    assert res["notes"] == [LOOP_NOTE], res
    assert res["elapsed"] < NO_WAIT, res


# a time limit for a cell, as users write them: a signal handler that raises (here for a signal the test sends)
CELL_TIME_LIMIT = (
    "import os, signal\n"
    "def _limit(signum, frame):\n"
    "    raise TimeoutError('cell time limit')\n"
    "signal.signal(signal.SIGUSR1, _limit)\n"
    "print(os.getpid())"
)


@pytest.mark.skipif(not hasattr(signal, "SIGUSR1"), reason="no SIGUSR1 on this platform")
def test_error_during_the_wait_keeps_the_loop_guard(nb_env, kernels):
    """An exception raised in davos's wait (a user's signal handler) comes after the request was sent to the page, which
    can still restart the kernel: the marker stays, the warning says davos stopped waiting (not that it asked for
    nothing), and a restart after it gets the loop note."""
    kernels.append(k := Kernel(nb_env))
    project_dir = Path(k.run([first_cell("davos.auto_rerun = True; davos.restart_timeout = 120")]).splitlines()[-1])
    k.run([SMUGGLE_240])
    pid = int(k.run([CELL_TIME_LIMIT]))
    msg_id = k.start(conflict_cell())
    k.read(msg_id, until=WAITING)
    time.sleep(1)  # the request is displayed right after that text; davos now waits
    os.kill(pid, signal.SIGUSR1)
    res = last_json(k.read(msg_id))
    assert_restart_advice_once(res, stopped_waiting_note())
    assert res["warnings"] == [
        "davos stopped waiting for the kernel restart it asked the notebook for (TimeoutError: cell time limit)."
    ], res
    assert res["elapsed"] < 60, res
    assert markers(project_dir) == [k.marker_name]
    k.restart()
    res = last_json(k.run(conflict_cells("davos.auto_rerun = True; davos.restart_timeout = 30")))
    assert res["notes"] == [LOOP_NOTE], res


def test_failed_request_leaves_an_earlier_request_guarded(nb_env, kernels, tmp_path):
    """termcolor's request times out (its restart can still come); then tabulate's request fails before anything is
    sent (closed stdout). Only tabulate's is withdrawn: after a restart, termcolor gets the loop note, and tabulate,
    for which davos never asked, a restart request."""
    _parent_termcolor_and_tabulate(nb_env, tmp_path)
    setup = "davos.auto_rerun = True; davos.restart_timeout = 2"
    kernels.append(k := Kernel(nb_env))
    project_dir = Path(k.run([first_cell(setup)]).splitlines()[-1])
    k.run([IMPORT_BOTH])
    res = last_json(k.run([caught_conflicts_cell(CATCH_TERMCOLOR)]))
    assert res["notes"] == {"termcolor": [timeout_note(2)]}, res
    out = k.run(["notes = {}\n" + STDOUT_CLOSED + CATCH_TABULATE + "sys.stdout = _stdout\nprint(json.dumps(notes))"])
    assert last_json(out) == {"tabulate": []}, out
    assert json.loads((project_dir / k.marker_name).read_text())["conflicts"] == [["termcolor", "2.3.0"]]
    k.restart()
    k.run([first_cell(setup), IMPORT_BOTH])
    res = last_json(k.run([caught_conflicts_cell(CATCH_TERMCOLOR, CATCH_TABULATE)]))
    assert res["notes"] == {"termcolor": [LOOP_NOTE], "tabulate": [timeout_note(2, "tabulate")]}, res


def test_startup_import_does_not_offer_restart(nb_env, tmp_path):
    """termcolor imported before davos: a restart can't help, so no wait, no marker, no note; the advice says so."""
    uv = shutil.which("uv")
    if uv is None:
        require_or_skip("uv", "the parent copy of termcolor is installed with `uv pip install --target`")
    parent = tmp_path / "parent"
    # F8: the "parent" termcolor is outside the dev environment (pip-freeze gate)
    subprocess.run(
        [uv, "pip", "install", "--quiet", "--target", str(parent), "termcolor==2.4.0"],
        check=True, capture_output=True, text=True,
    )
    nb_env["PYTHONPATH"] = os.pathsep.join(p for p in (str(parent), nb_env.get("PYTHONPATH", "")) if p)
    cells = conflict_cells("davos.auto_rerun = True; davos.restart_timeout = 30", before="import termcolor\n")
    project_dir, res = run_conflict(cells, nb_env)
    assert res["elapsed"] < NO_WAIT, res
    assert res["notes"] == [], res
    assert "termcolor was imported before davos was" in res["msg"], res
    assert res["msg"].endswith(
        " If this code imports termcolor itself before importing davos, import davos first and smuggle termcolor instead."
    ), res
    assert markers(project_dir) == []


def test_restart_timeout_validation(nb_env):
    """Review 12, M2: also an int too large for a float (10**400, either sign) and a value `time.sleep` can't wait
    for (above 1e9 s) raise DavosConfigError with the valid range, never OverflowError; 1e9 itself is accepted."""
    cell = (
        "import davos, json, math\n"
        "from davos.core.exceptions import DavosConfigError\n"
        "default = davos.config.restart_timeout\n"
        "rejected = []\n"
        "messages = set()\n"
        "for value in (0, -1, 'x', True, None, math.nan, math.inf, -math.inf, 10**400, -10**400, 10**10, 9.3e9,\n"
        "              1e300, 10**9 + 1):\n"
        "    try:\n"
        "        davos.restart_timeout = value\n"
        "    except DavosConfigError as e:\n"
        "        rejected.append(e.field)\n"
        "        messages.add(str(e))\n"
        "    except Exception as e:\n"
        "        rejected.append(type(e).__name__)\n"
        "davos.restart_timeout = 10**9\n"
        "at_max = davos.restart_timeout\n"
        "davos.configure(restart_timeout=5)\n"
        "after_int = davos.restart_timeout\n"
        "davos.config.restart_timeout = 2.5\n"
        "try:\n"
        "    davos.configure(restart_timeout=7, suppress_stdout='bad')\n"
        "except DavosConfigError:\n"
        "    pass\n"
        "print(json.dumps([default, rejected, sorted(messages), at_max, after_int, davos.restart_timeout,\n"
        "                  'restart_timeout=2.5' in repr(davos.config)]))"
    )
    out = run_in_kernel([cell], nb_env)
    default, rejected, messages, at_max, after_int, after_failed, in_repr = json.loads(out.splitlines()[-1])
    assert default == 30.0
    assert rejected == ["restart_timeout"] * 14
    assert messages == [
        "'davos.config.restart_timeout': field may be a number of seconds greater than 0 and at most 1,000,000,000 "
        "(an int or a float)"
    ]
    assert at_max == 1e9
    assert after_int == 5
    assert after_failed == 2.5  # a failed configure() leaves every field as it was
    assert in_repr


def test_plain_python_conflict_gets_no_restart_note(run_script):
    """Plain Python: no notebook to restart, so the conflict error carries no restart note."""
    r = run_script(
        "import davos\n"
        "from davos.core.exceptions import ImportedPackageConflictError\n"
        "davos.smuggle('termcolor', 'pip: termcolor==2.4.0')\n"
        "try:\n"
        "    davos.smuggle('termcolor', 'pip: termcolor==2.3.0')\n"
        "except ImportedPackageConflictError as e:\n"
        "    print('NOTES', getattr(e, '__notes__', []))\n",
        env={"VSCODE_PID": "1", "PYCHARM_HOSTED": "1"},
    )
    assert r.returncode == 0, r.stderr
    assert "NOTES []" in r.stdout, r.stdout


@pytest.mark.parametrize("auto_rerun", [False, True])
def test_ipython_shell_without_kernel_gets_no_note(run_script, auto_rerun):  # review M2
    """An IPython shell without a kernel (terminal, embedded): no button, no restart request, no wait."""
    epilogue = (
        "import time\n"
        f"sh.user_ns['davos'].auto_rerun = {auto_rerun}\n"
        "sh.user_ns['davos'].restart_timeout = 30\n"
        "t = time.monotonic()\n"
        "sh.run_cell('try:\\n    smuggle termcolor  # pip: termcolor==2.3.0\\n'\n"
        "            'except davos.core.exceptions.ImportedPackageConflictError as e:\\n'\n"
        "            '    print(\"NOTES\", getattr(e, \"__notes__\", []))\\n    print(\"MSG\", str(e))')\n"
        "print('ELAPSED', time.monotonic() - t)\n"
    )
    r = run_script(ipython_script(SMUGGLE_240, epilogue=epilogue))
    assert r.returncode == 0, r.stderr
    # T2: no kernel, so no note (there is no kernel to restart and there are no cells): the message keeps its advice
    assert "NOTES []" in r.stdout, r.stdout
    assert f"MSG {UNDEFERRED_MESSAGE}" in r.stdout, r.stdout
    assert "Javascript" not in r.stdout and WAITING not in r.stdout, r.stdout
    elapsed = float(r.stdout.split("ELAPSED")[-1])
    assert elapsed < NO_WAIT, r.stdout
