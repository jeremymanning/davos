"""
What davos does when smuggling would change an imported package
(spec §5.4, §7).

An imported package can't be replaced in a running interpreter, so the
smuggle raises `ImportedPackageConflictError` (and installs nothing). In
a notebook, restarting the kernel resolves the conflict if the smuggle
then runs before the package is imported again (code that imports it
before the smuggle, in a cell above or earlier in the smuggle's cell,
makes rerunning the cells in order fail the same way), unless the
package was already imported when `import davos` finished (a restart
imports it again first). `handle_conflict` decides what can be done and
adds a note to the error saying what happened or what to do:

- VS Code and PyCharm notebooks: restart by hand (davos's JavaScript
  can't restart their kernels).
- Colab: Colab's restart button, and restart by hand.
- An IPython shell without a kernel (terminal, embedded): no note (no
  front-end can restart it, and there are no cells); the message keeps
  its own advice, as in plain Python.
- Jupyter with `auto_rerun` and a Project: the notebook is asked to
  restart the kernel and rerun the cells up to the running one; if the
  kernel isn't restarted within `restart_timeout` seconds, the error is
  raised with a note. The kernel never restarts itself: a timeout can't
  tell a cancelled restart from an unanswered dialog or a front-end that
  can't run davos's JavaScript, and a restart the kernel requests leaves
  the running cell unfinished in the front-end.
- Other notebooks (Jupyter without `auto_rerun`): with a Project, the
  restart marker is written as for `auto_rerun` and a restart button is
  displayed (the classic Notebook's "Restart Kernel and Rerun Cells";
  nothing waits for it), and restart by hand; without a Project or a
  marker, no button.

A note that says to restart by hand (or Colab's) says to run the smuggle
before any code that imports the package, not to run the cells again:
code imported it after davos, and in the same order it would import the
old version again before the smuggle.

Loop guard: before asking for a restart (or offering the button), davos
writes the conflicts it asks the restart for (distribution, new version)
to a restart marker in the active Project's folder, one per kernel
(`.davos-restart-<kernel id>.json`; a Jupyter restart keeps the kernel
id), or `RESTART_MARKER` where there is no kernel id. The next kernel
session reads (and deletes) it at `import davos`, and again at a
conflict (for a Project activated after `import davos`). If the rerun
cells recreate the same conflicts (e.g. a cell above, or an earlier line
of the smuggle's cell, imports the old version again), davos doesn't ask
for another restart, and says so; a different change of the same package
gets a restart as usual. A marker written by the reading process itself
is no sign of a restart (e.g. the user stopped the wait), so it doesn't
count, and it stays for the next session; a process is recognized by a
random token, not its pid (a restarted kernel can get the old pid, e.g.
in a fresh container). It also stays when the wait times out: the
request can outlive the wait (JupyterLab's dialog stays open until it is
answered, and the JavaScript takes a moment), so any later restart that
brings the conflict back gets the loop note. Each marker a process
writes holds every conflict that process has asked a restart for (except
one whose request failed before it was sent to the page) and every
conflict that got the loop note in it, so the conflicts of a kernel's
restarts carry over to the next session: a cell that catches the error
around two different conflicts asks for one restart, and the rerun gives
the loop note for both, never another restart. The loop guard for a
conflict ends with the cell that got the loop note (IPython's
`post_run_cell`): the same conflict later in that cell (a retry after
catching the error) gets the loop note again, and a later run of a cell
gets a restart request again (e.g. once the code before the smuggle is
fixed). A conflict that had already got the loop note in the session
before the restart (the marker lists it under "looped") keeps its loop
guard for the whole session, so a rerun whose cells give it the loop
note in one cell and ask for it again in a later one (e.g. one cell
catches the error, and a later one smuggles the same version) can't
restart the kernel over and over.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import threading
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Final

from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from davos.core.exceptions import ImportedPackageConflictError, warn_safely
from davos.core.installers.base import PlannedChange

__all__ = [
    "RESTART_MARKER",
    "consume_restart_marker",
    "handle_conflict",
    "ide_name",
    "restart_can_help",
]

# the marker's name where there is no kernel id; with one, it is
# `.davos-restart-<kernel id>.json`. Either is in the active Project's
# folder: {"conflicts": [[<dist>, <new version or null>], ...],
# "looped": [<those of the conflicts that got the loop note>],
# "pid": <the writing process>, "token": <the writing process's token>,
# "time": <epoch seconds>}
RESTART_MARKER: Final = ".davos-restart.json"
_MARKER_PREFIX: Final = ".davos-restart-"
_MARKER_GLOB: Final = ".davos-restart-*.json"
# a marker older than this is from some earlier session, not a restart
_MARKER_MAX_AGE: Final = 24 * 60 * 60.0
_KERNEL_ID_RE: Final = re.compile(r"[A-Za-z0-9_-]{1,64}")

# the code that imports the old version again can be a cell above or an
# earlier line of the smuggle's own cell (or anything else that runs first)
_LOOP_NOTE: Final = (
    "Restarting the kernel did not resolve this conflict: code that runs before this smuggle "
    "(in a cell above, or earlier in this cell) imports the old version again. Change that "
    "code so this smuggle runs first, then restart the kernel and run the cells again."
)
# identifies this process in the markers it writes
_PROCESS_TOKEN: Final = secrets.token_hex(16)

# the conflicts (distribution, new version) of the restart davos asked
# for before this kernel session started (read from restart markers)
_restarted_for: frozenset[tuple[str, str | None]] = frozenset()
# those that had already got the loop note in the session before: their
# loop guard lasts for this whole session
_restarted_again: frozenset[tuple[str, str | None]] = frozenset()
# whether an unusable marker was reported in this session (at most once;
# session state, not a constant)
_warned_marker = False  # pylint: disable=invalid-name
# loop-guard entries to drop when the running cell finishes
_forget_pending: set[tuple[str, str | None]] = set()
# the conflicts this process has asked a restart for (or offered the
# button for): its marker holds them
_asked: set[tuple[str, str | None]] = set()
# the conflicts that got the loop note in this process: every marker it
# writes holds them too (a restart for another conflict reruns them)
_looped: set[tuple[str, str | None]] = set()


def _smuggle_first(dists: list[str]) -> str:
    """
    What to do after a restart for a conflict with `dists`: run the smuggle first.

    A note is given only for packages that code imported after davos was
    (`restart_can_help`). Nothing was installed (the conflict is found
    before installing), so rerunning the cells in the same order would
    import the old version again before the smuggle: the note doesn't
    say to run the cells again. It says "code", not "cell": the import
    can be an earlier line of the smuggle's own cell.
    """
    return f"run this smuggle before any code that imports {_names(dists)}."


def _names(dists: list[str]) -> str:
    """`dists` in a sentence: "a", "a or b", "a, b or c"."""
    if len(dists) == 1:
        return dists[0]
    return f"{', '.join(dists[:-1])} or {dists[-1]}"


def _manual_note(ide: str | None, dists: list[str]) -> str:
    """The note for restarting by hand (`ide`: the IDE whose button restarts the kernel)."""
    where = f" (in {ide}: the notebook toolbar's Restart button)" if ide is not None else ""
    return f"Restart the kernel{where}, then {_smuggle_first(dists)}"


def _stopped_waiting_note(dists: list[str]) -> str:
    """
    The note when davos's wait for a restart was interrupted.

    The user stopped it, or the kernel is being restarted (Jupyter
    interrupts it first): this note can be what a cell shows after the
    restart (where its cells aren't rerun), so it doesn't just say to
    restart.
    """
    return f"Unless the kernel has just been restarted, restart it. Then {_smuggle_first(dists)}"


def _colab_note(dists: list[str]) -> str:
    """
    Colab's note for a conflict with `dists` (see `_smuggle_first`).

    Colab calls it a session (its button and menu say "Restart
    session"). (A package that Colab's kernel imports when it starts
    gets no note: no restart can help, and the message says so.)
    """
    return f"Restart the session (Runtime > Restart session), then {_smuggle_first(dists)}"


def _timeout_note(timeout: float, dists: list[str]) -> str:
    """
    The note when the restart davos asked for didn't happen in time.

    It names no cause, as the kernel can't know it: JupyterLab's restart
    dialog may still be open (answering it still restarts the kernel and
    reruns the cells) or was cancelled, the front-end may not run
    davos's JavaScript, or a restart may be about to happen.

    It says to restart by hand and run the smuggle first (see
    `_smuggle_first`); the menu item that reruns the cells does that
    only if no code before the smuggle imports the package. The note is
    given in any Jupyter front-end (also the classic Notebook, whose
    Kernel menu has no such item, and the kernel can't tell them apart),
    so it names the front-ends that have the menu item.
    """
    names = _names(dists)
    return (
        "davos asked the notebook to restart the kernel and rerun the cells up to this one, "
        f"but the kernel was not restarted within {timeout:g} s. If the notebook is still asking "
        "whether to restart the kernel, you can answer it now. Otherwise, restart the kernel "
        f"yourself, then run this smuggle before any code that imports {names} (in JupyterLab and "
        "Notebook 7, Kernel > Restart Kernel and Run up to Selected Cell does that if no code "
        f"before this smuggle imports {names})."
    )


def _version_key(version: str | None) -> str | None:
    """`version` in its PEP 440 normal form (as given if it isn't one)."""
    if version is None:
        return None
    try:
        return str(Version(version))
    except InvalidVersion:
        return version


def _conflict_keys(conflicts: Iterable[PlannedChange]) -> set[tuple[str, str | None]]:
    """What a restart is asked for: (canonical distribution, new version) per conflict."""
    return {(canonicalize_name(c.name), _version_key(c.new_version)) for c in conflicts}


def restart_can_help(conflicts: tuple[PlannedChange, ...]) -> bool:
    """
    Whether restarting the interpreter can resolve `conflicts`: none of
    the conflicting distributions was imported by the time `import
    davos` finished (a restart would import it again before davos).
    """
    from davos.core.engine import imported_at_startup

    return not any(imported_at_startup(c.name) for c in conflicts)


def ide_name() -> str | None:
    """
    The IDE whose notebook runs this kernel: `"VS Code"`, `"PyCharm"`,
    or `None` (also without a kernel: an IDE's notebook runs one).

    An environment variable is inherited by every process started
    under the one it was set for, so a variable is no proof that this
    kernel's notebook is in an IDE: `jupyter lab` started in an IDE's
    terminal passes it to the kernels of notebooks open in a browser.

    - VS Code: its Jupyter extension defines `__vsc_ipynb_file__` in
      the kernel's user namespace (as the notebook lookup relies on).
      `VSCODE_PID` is not read: VS Code sets it in every process it
      starts, its terminals included.
    - PyCharm: `PYCHARM_HOSTED=1`, unless the process tree passed
      through a JetBrains terminal (`TERMINAL_EMULATOR=
      JetBrains-JediTerm`), whose kernels are started by a server the
      user ran there.
    """
    from davos import config

    shell = config.ipython_shell
    if getattr(shell, "kernel", None) is None:
        return None
    user_ns = getattr(shell, "user_ns", None) or {}
    if "__vsc_ipynb_file__" in user_ns:
        return "VS Code"
    if (
        os.environ.get("PYCHARM_HOSTED") == "1"
        and os.environ.get("TERMINAL_EMULATOR") != "JetBrains-JediTerm"
    ):
        return "PyCharm"
    return None


def _marker_name() -> str:
    """This kernel's marker file name (`RESTART_MARKER` without a kernel id)."""
    from davos.core.notebook_path import current_kernel_id

    kernel_id = current_kernel_id()
    if kernel_id is None:
        return RESTART_MARKER
    if not _KERNEL_ID_RE.fullmatch(kernel_id):
        kernel_id = hashlib.sha256(kernel_id.encode()).hexdigest()[:32]
    return f"{_MARKER_PREFIX}{kernel_id}.json"


def _marker_path() -> Path | None:
    """This kernel's restart marker in the active Project (`None` with Projects off)."""
    from davos import config

    project = config.project
    return None if project is None else project.project_dir / _marker_name()


def _warn_once_marker(path: Path, error: BaseException) -> None:
    global _warned_marker  # pylint: disable=global-statement
    if _warned_marker:
        return
    _warned_marker = True
    warn_safely(
        f"davos ignored an unusable restart marker {path.name} in its Project folder "
        f"({type(error).__name__}: {error}).",
        RuntimeWarning,
        stacklevel=2,
    )


def _remove(path: Path) -> None:
    with contextlib.suppress(OSError):
        path.unlink(missing_ok=True)


def _read_marker(
    path: Path,
) -> tuple[set[tuple[str, str | None]], set[tuple[str, str | None]]] | None:
    """
    The conflicts in the marker at `path`, and those of them that got
    the loop note (none for a stale marker), or `None` if this process
    wrote it (no restart happened since: it is left for the next
    session); raises for anything but a regular file with a marker's
    JSON.
    """
    if path.is_symlink():
        raise ValueError("a symbolic link")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    conflicts, when, token = data.get("conflicts"), data.get("time"), data.get("token")
    if isinstance(when, bool) or not isinstance(when, (int, float)):
        raise ValueError("no time")
    if not abs(time.time() - float(when)) <= _MARKER_MAX_AGE:
        return set(), set()
    if token == _PROCESS_TOKEN:
        # this process wrote it: no restart happened since
        return None
    if not isinstance(conflicts, list):
        raise ValueError("no conflicts")
    looped = data.get("looped", [])
    if not isinstance(looped, list):
        raise ValueError("no list of looped conflicts")
    found = _marker_keys(conflicts)
    return found, _marker_keys(looped) & found


def _marker_keys(items: list[object]) -> set[tuple[str, str | None]]:
    """The conflict keys in a marker's list; raises for a malformed item."""
    found: set[tuple[str, str | None]] = set()
    for item in items:
        if not (
            isinstance(item, list)
            and len(item) == 2
            and isinstance(item[0], str)
            and (item[1] is None or isinstance(item[1], str))
        ):
            raise ValueError("a malformed conflict")
        found.add((canonicalize_name(item[0]), _version_key(item[1])))
    return found


def _remove_stale_markers(folder: Path) -> None:
    """Delete other kernels' markers older than a day (their kernels are gone)."""
    now = time.time()
    for path in folder.glob(_MARKER_GLOB):
        with contextlib.suppress(OSError):
            if path.is_symlink() or not path.is_file():
                continue
            if now - path.stat().st_mtime > _MARKER_MAX_AGE:
                path.unlink()


def consume_restart_marker() -> None:
    """
    Read and delete this kernel's restart marker in the active Project,
    if there is one; its conflicts count as "restarted for" for the rest
    of this session (those that got the loop note before: "restarted
    again"). A marker this process wrote is left alone (it is for the
    next session). A marker older than a day is ignored; an unusable one
    (not a regular file, not a marker's JSON) is deleted if it is a file
    and ignored, with at most one warning per session. Other kernels'
    markers older than a day are deleted. Never raises.
    """
    global _restarted_for, _restarted_again  # pylint: disable=global-statement
    try:
        path = _marker_path()
        if path is None:
            return
        _remove_stale_markers(path.parent)
        if not (path.exists() or path.is_symlink()):
            # the usual case
            return
        try:
            found = _read_marker(path)
        except Exception as e:  # pylint: disable=broad-exception-caught
            # anything, e.g. OverflowError for a huge "time", RecursionError
            # for deeply nested JSON, IsADirectoryError
            if path.is_symlink() or not path.is_dir():
                _remove(path)
            _warn_once_marker(path, e)
            return
        if found is None:
            # this process's own: it holds what this kernel asked a
            # restart for, for the next session
            return
        _remove(path)
        _restarted_for |= found[0]
        _restarted_again |= found[1]
    except Exception:  # pylint: disable=broad-exception-caught
        # `import davos` never raises; nothing else is worth reporting
        return


def _forget(keys: set[tuple[str, str | None]]) -> None:
    global _restarted_for  # pylint: disable=global-statement
    _restarted_for = _restarted_for - keys


def _forget_after_cell(keys: set[tuple[str, str | None]]) -> None:
    """
    Drop `keys` from the loop guard when the running cell finishes.

    Until then, the same conflict again in that cell (a retry after
    catching the error) gets the loop note, not a restart. The end of a
    cell is IPython's `post_run_cell` event. Without an IPython shell
    there are no cells and davos asks for no restart (`_restart_note`
    returns before), so the keys are dropped at once.
    """
    from davos import config

    events = getattr(config.ipython_shell, "events", None)
    if events is None:
        _forget(keys)
        return
    if not _forget_pending:
        events.register("post_run_cell", _forget_pending_keys)
    _forget_pending.update(keys)


def _forget_pending_keys(result: object = None) -> None:  # pylint: disable=unused-argument
    """`post_run_cell` callback: drop the finished cell's loop-guard entries; unregister."""
    from davos import config

    _forget(set(_forget_pending))
    _forget_pending.clear()
    events = getattr(config.ipython_shell, "events", None)
    if events is not None:
        with contextlib.suppress(ValueError):
            events.unregister("post_run_cell", _forget_pending_keys)


def _save_marker(keys: set[tuple[str, str | None]]) -> Path | None:
    """
    Write this kernel's restart marker: `keys`, the conflicts this
    process already asked a restart for and those that got the loop note
    in it. Its path (`None` with Projects off); raises `OSError`. A
    symbolic link is never followed.
    """
    path = _marker_path()
    if path is None:
        return None
    data = json.dumps(
        {
            "conflicts": sorted(map(list, keys | _asked | _looped), key=str),
            "looped": sorted(map(list, _looped), key=str),
            "pid": os.getpid(),
            "token": _PROCESS_TOKEN,
            "time": time.time(),
        }
    )
    if path.parent.is_symlink():
        raise OSError(f"{path.parent.name} is a symbolic link")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o644)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(data)
    return path


def _write_marker(keys: set[tuple[str, str | None]], effect: str) -> Path | None:
    """
    Write this kernel's restart marker for the conflicts `keys` (with
    those this process already asked a restart for or gave the loop note
    for), and count `keys` as asked for; its path, or `None` (with a
    warning) if it can't be written. `effect`: what davos then doesn't
    do on the caller's path (the warning says so; also that the loop
    guard is off).
    """
    try:
        path = _save_marker(keys)
    except OSError as e:
        warn_safely(
            f"davos could not write its restart marker in its Project folder "
            f"({type(e).__name__}: {e}), so it {effect}, and it will not notice if a "
            f"restart brings this conflict back.",
            RuntimeWarning,
            stacklevel=2,
        )
        return None
    if path is not None:
        _asked.update(keys)
    return path


def _withdraw(keys: set[tuple[str, str | None]], marker: Path) -> None:
    """
    The restart request for `keys` failed before it was sent: take them
    out of this kernel's marker, or delete it if this process has asked
    for no other restart (one it did ask for can still happen).
    """
    _asked.difference_update(keys)
    if not _asked:
        _remove(marker)
        return
    with contextlib.suppress(OSError):
        _save_marker(set())


def _note_loop(keys: set[tuple[str, str | None]]) -> None:
    """
    Remember that `keys` got the loop note: every marker this process
    writes holds them, and the one it already wrote (a restart it asked
    for earlier in this session, e.g. earlier in this cell) gets them now.
    """
    _looped.update(keys)
    if _asked:
        with contextlib.suppress(OSError):
            _save_marker(set())


def _restart_note(error: ImportedPackageConflictError) -> str | None:
    """Act on `error` as described in `handle_conflict`; the note to add, if any."""
    from davos import config, implementations

    conflicts = error.conflicts
    if config.environment == "Python" or not conflicts or not restart_can_help(conflicts):
        return None
    keys = _conflict_keys(conflicts)
    dists = sorted({dist for dist, _ in keys})
    ide = ide_name()
    if ide is not None:
        return _manual_note(ide, dists)
    # a marker can also be in a Project activated after `import davos`
    consume_restart_marker()
    if keys <= _restarted_for | _restarted_again:
        # until this cell ends: a later run (e.g. after the cell above is
        # fixed) gets a restart request again (unless the conflict got
        # the loop note before the restart too)
        _forget_after_cell(keys)
        _note_loop(keys)
        return _LOOP_NOTE
    if config.environment == "Colaboratory":
        implementations.prompt_restart_rerun_buttons(dists)
        return _colab_note(dists)
    if getattr(config.ipython_shell, "kernel", None) is None:
        # an IPython shell without a kernel (terminal, embedded): no
        # front-end can show a button or restart it, and there are no cells
        # to run again, so no note: the message keeps its own advice
        return None
    if config.auto_rerun and config.project is not None:
        new_keys = keys - _asked
        marker = _write_marker(keys, "did not ask the notebook to restart the kernel")
        if marker is not None:
            timeout = config.restart_timeout
            sent = threading.Event()
            try:
                # returns only if the kernel wasn't restarted in time (a
                # restart ends this process)
                implementations.auto_restart_rerun(dists, timeout, sent.set)
            except KeyboardInterrupt:
                # the user stopped the wait, or a restart is coming: Jupyter
                # interrupts the kernel before it asks it to shut down. The
                # marker stays for the next session (and a later conflict
                # in this process adds to it: e.g. a cell that catches
                # this error goes on to another conflict).
                return _stopped_waiting_note(dists)
            except Exception as e:  # pylint: disable=broad-exception-caught
                if not sent.is_set():
                    # the page never got the request: no restart can follow
                    _withdraw(new_keys, marker)
                    raise
                # e.g. a signal handler of the user's raised in the wait. The
                # page can have the request, so the marker stays
                warn_safely(
                    f"davos stopped waiting for the kernel restart it asked the notebook for "
                    f"({type(e).__name__}: {e}).",
                    RuntimeWarning,
                    stacklevel=2,
                )
                return _stopped_waiting_note(dists)
            # the request can outlive the wait (an open dialog, a slow
            # page), so the marker stays: the loop guard of any later restart
            return _timeout_note(timeout, dists)
        # no marker, no loop guard: don't ask for a restart
        return _manual_note(None, dists)
    # The classic Notebook's "Restart Kernel and Rerun Cells" button (the
    # other front-ends show none) is a rerun davos asks for, so it gets
    # the same marker and loop guard: if the rerun cells recreate the
    # conflict (code before the smuggle imports the package), the loop
    # note follows and no second button. Without a Project (or a marker
    # that can't be written) there is no loop guard: no button, as
    # `auto_rerun` then asks for no restart. The marker stays until the
    # next kernel session reads it (a later conflict in this process
    # adds to it).
    no_button = "displays no restart button in the classic Notebook"
    if config.project is not None and _write_marker(keys, no_button) is not None:
        implementations.prompt_restart_rerun_buttons(dists)
    return _manual_note(None, dists)


def handle_conflict(error: ImportedPackageConflictError) -> None:
    """
    Offer (or ask for) a kernel restart for `error`, if one can help,
    and add a note to `error` saying what happened or what to do.

    In order: plain Python, or a conflicting package imported before
    davos -> nothing. VS Code / PyCharm -> a note on restarting by hand.
    The same conflicts again after a restart davos asked for -> a note
    that restarting didn't resolve them (for the rest of that cell too;
    for the rest of the session if they got that note before the
    restart too). Colab -> Colab's restart button and a note. An IPython shell without a
    kernel -> nothing (the message keeps its own restart advice). Jupyter
    with `auto_rerun` and a Project -> write the restart marker, ask the
    notebook to restart the kernel and rerun the cells, wait up to
    `restart_timeout` seconds; if this returns, add a note (the marker
    stays: the restart can still happen). Otherwise -> with a Project, write the restart marker
    (the loop guard for the button's rerun) and display a restart button
    (nothing waits for it); a note. When a note is added, the message's
    own restart advice is dropped (`defer_restart_advice`), since the
    note gives it. Never raises: if something fails, a warning names it
    and no note is added.
    """
    try:
        note = _restart_note(error)
    except Exception as e:  # pylint: disable=broad-exception-caught
        # the conflict error itself must reach the user
        warn_safely(
            f"davos could not offer a kernel restart for this conflict "
            f"({type(e).__name__}: {e}).",
            RuntimeWarning,
            stacklevel=2,
        )
        note = None
    if note is not None:
        # the note says to restart (or what davos did), so the message doesn't
        from davos.core.engine import defer_restart_advice

        defer_restart_advice(error)
        error.add_note(note)
