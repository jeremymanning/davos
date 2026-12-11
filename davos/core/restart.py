"""
What davos does when smuggling would change an imported package
(spec §5.4, §7).

An imported package can't be replaced in a running interpreter, so the
smuggle raises `ImportedPackageConflictError`. In a notebook, restarting
the kernel and running the cells again resolves the conflict, unless the
package was already imported when `import davos` finished (a restart
imports it again first). `handle_conflict` decides what can be done and
adds a note to the error saying what happened or what to do:

- VS Code and PyCharm notebooks: restart by hand (davos's JavaScript
  can't restart their kernels).
- Colab: Colab's restart button, and restart by hand.
- Jupyter with `auto_rerun` and a Project: the notebook is asked to
  restart the kernel and rerun the cells up to the running one; if the
  kernel isn't restarted within `restart_timeout` seconds, the error is
  raised with a note. The kernel never restarts itself: a timeout can't
  tell a cancelled restart from a front-end that can't run davos's
  JavaScript, and a restart the kernel requests leaves the running cell
  unfinished in the front-end.
- Other notebooks: a restart button is displayed (nothing waits for it),
  and restart by hand.

Loop guard: before asking for a restart, davos writes the conflicting
distributions to `RESTART_MARKER` in the active Project's folder. The
next kernel session reads (and deletes) it at `import davos`; if the
rerun cells recreate the same conflict (e.g. a cell above imports the
old version again), davos doesn't ask for another restart, and says so.
"""

from __future__ import annotations

import contextlib
import json
import os
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from packaging.utils import canonicalize_name

from davos.core.exceptions import ImportedPackageConflictError
from davos.core.installers.base import PlannedChange

__all__ = [
    "RESTART_MARKER",
    "consume_restart_marker",
    "handle_conflict",
    "ide_name",
    "restart_can_help",
]

# in the active Project's folder: {"dists": [...], "time": <epoch seconds>}
RESTART_MARKER: Final = ".davos-restart.json"
# a marker older than this is from some earlier session, not a restart
_MARKER_MAX_AGE: Final = 24 * 60 * 60.0

_LOOP_NOTE: Final = (
    "Restarting the kernel did not resolve this conflict: a cell above imports the old "
    "version again."
)

# the distributions of the restart davos asked for before this kernel
# session started (read from the restart marker)
_restarted_for: frozenset[str] = frozenset()


def _manual_note(ide: str | None) -> str:
    where = f" (in {ide}: the notebook toolbar's Restart button)" if ide is not None else ""
    return f"Restart the kernel, then run the cells again{where}."


def _timeout_note(timeout: float) -> str:
    return (
        "davos asked the notebook to restart the kernel and rerun the cells up to this one, "
        f"but the kernel was not restarted within {timeout:g} s (the restart was cancelled, "
        "or this front-end can't run davos's JavaScript). Restart it yourself, e.g. Kernel > "
        "Restart Kernel and Run up to Selected Cell."
    )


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
    The IDE running this notebook: `"VS Code"` (its kernels define
    `__vsc_ipynb_file__` in the user namespace; `VSCODE_PID` is set in
    its processes), `"PyCharm"` (`PYCHARM_HOSTED=1`), or `None`.
    """
    from davos import config

    shell = config.ipython_shell
    user_ns = getattr(shell, "user_ns", None) or {}
    if "__vsc_ipynb_file__" in user_ns or "VSCODE_PID" in os.environ:
        return "VS Code"
    if os.environ.get("PYCHARM_HOSTED") == "1":
        return "PyCharm"
    return None


def _marker_path() -> Path | None:
    """The restart marker of the active Project (`None` with Projects off)."""
    from davos import config

    project = config.project
    return None if project is None else project.project_dir / RESTART_MARKER


def consume_restart_marker() -> None:
    """
    Read and delete the active Project's restart marker, if there is
    one; its distributions count as "restarted for" for the rest of
    this session. A marker older than a day (or unreadable) is deleted
    and ignored. Never raises.
    """
    global _restarted_for  # pylint: disable=global-statement
    path = _marker_path()
    if path is None:
        return
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        # none (the usual case), or unreadable
        return
    _remove(path)
    try:
        data = json.loads(text)
    except ValueError:
        return
    if not isinstance(data, dict):
        return
    dists, when = data.get("dists"), data.get("time")
    if not (isinstance(dists, list) and all(isinstance(d, str) for d in dists)):
        return
    if isinstance(when, bool) or not isinstance(when, (int, float)):
        return
    if not abs(time.time() - when) <= _MARKER_MAX_AGE:
        return
    _restarted_for |= {canonicalize_name(d) for d in dists}


def _write_marker(dists: Sequence[str]) -> Path | None:
    """
    Write the active Project's restart marker for `dists`; its path, or
    `None` if it can't be written.
    """
    path = _marker_path()
    if path is None or path.parent.is_symlink():
        return None
    try:
        path.write_text(json.dumps({"dists": sorted(dists), "time": time.time()}), encoding="utf-8")
    except OSError:
        return None
    return path


def _remove(path: Path) -> None:
    with contextlib.suppress(OSError):
        path.unlink(missing_ok=True)


def _restart_note(error: ImportedPackageConflictError) -> str | None:
    """Act on `error` as described in `handle_conflict`; the note to add, if any."""
    from davos import config, implementations

    conflicts = error.conflicts
    if config.environment == "Python" or not conflicts or not restart_can_help(conflicts):
        return None
    ide = ide_name()
    if ide is not None:
        return _manual_note(ide)
    dists = [canonicalize_name(c.name) for c in conflicts]
    # a marker can also be in a Project activated after `import davos`
    consume_restart_marker()
    if set(dists) <= _restarted_for:
        return _LOOP_NOTE
    if config.environment == "Colaboratory":
        implementations.prompt_restart_rerun_buttons(dists)
        return _manual_note(None)
    if config.auto_rerun and config.project is not None:
        marker = _write_marker(dists)
        if marker is not None:
            timeout = config.restart_timeout
            try:
                # returns only if the kernel wasn't restarted in time (a
                # restart ends this process, and the marker stays for
                # the next session)
                implementations.auto_restart_rerun(dists, timeout)
            except KeyboardInterrupt:
                # the user stopped the wait
                _remove(marker)
                return _manual_note(None)
            _remove(marker)
            return _timeout_note(timeout)
        # no marker, no loop guard: don't ask for a restart
    implementations.prompt_restart_rerun_buttons(dists)
    return _manual_note(None)


def handle_conflict(error: ImportedPackageConflictError) -> None:
    """
    Offer (or ask for) a kernel restart for `error`, if one can help,
    and add a note to `error` saying what happened or what to do.

    In order: plain Python, or a conflicting package imported before
    davos -> nothing. VS Code / PyCharm -> a note on restarting by hand.
    The same conflict again after a restart davos asked for -> a note
    that restarting didn't resolve it. Colab -> Colab's restart button
    and a note. Jupyter with `auto_rerun` and a Project -> write the
    restart marker, ask the notebook to restart the kernel and rerun
    the cells, wait up to `restart_timeout` seconds; if this returns,
    delete the marker and add a note. Otherwise -> a restart button
    (nothing waits for it) and a note. Never raises.
    """
    try:
        note = _restart_note(error)
    except Exception:  # pylint: disable=broad-exception-caught
        # the conflict error itself must reach the user
        note = None
    if note is not None:
        error.add_note(note)
