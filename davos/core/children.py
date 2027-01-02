"""
What child processes see of the active Project.

Libraries start more Python processes (joblib's workers, `multiprocessing`),
and so do notebooks (`!python script.py`). Those running the same Python
as davos get the active Project, through environment variables and a
`sitecustomize.py` that only they act on (`davos.core.childsite`).
"""

from __future__ import annotations

import contextlib
import os
import sys
from collections.abc import Callable, Mapping
from pathlib import Path

from davos.core.childsite import VARIABLE

__all__ = ["share_project", "stop_sharing", "take_inherited", "without_project"]


def _other_entries(folder: Path) -> list[str]:
    """What `PYTHONPATH` lists besides `folder`."""
    entries = os.environ.get("PYTHONPATH", "").split(os.pathsep)
    return [entry for entry in entries if entry and entry != str(folder)]


def share_project(
    folder: Path, site_packages: Path, name: str, write: Callable[[Path, str], None]
) -> None:
    """
    Let child processes see the Project `name`, whose packages are in `site_packages`.

    `folder` is where their `sitecustomize.py` is, written with `write`
    if it isn't there yet. If that can't be done, they don't see it.
    """
    code = Path(__file__).with_name("childsite.py").read_text(encoding="utf-8")
    file = folder / "sitecustomize.py"
    fields = (sys.prefix, str(sys.implementation.cache_tag), str(site_packages), name)
    if os.pathsep in str(folder) or "\n" in "".join(fields):
        return
    try:
        if not file.is_file() or file.read_text(encoding="utf-8") != code:
            folder.mkdir(parents=True, exist_ok=True)
            write(file, code)
    except (OSError, UnicodeDecodeError):
        return
    os.environ["PYTHONPATH"] = os.pathsep.join([str(folder), *_other_entries(folder)])
    os.environ[VARIABLE] = "\n".join(fields)


def stop_sharing(folder: Path, site_packages: Path) -> None:
    """Undo `share_project()`, if the Project is the one shared now."""
    if os.environ.get(VARIABLE, "").split("\n")[2:3] != [str(site_packages)]:
        return
    del os.environ[VARIABLE]
    others = _other_entries(folder)
    if others:
        os.environ["PYTHONPATH"] = os.pathsep.join(others)
    else:
        os.environ.pop("PYTHONPATH", None)


def take_inherited() -> str | None:
    """
    Take the Project that the parent process gave this one off `sys.path` again.

    Returns its name if this process is to use it: a worker of a library
    (`-c`, `-m`), not a script, which has a Project of its own.
    """
    inherited: tuple[list[str], list[object]] | None = getattr(sys, "_davos_inherited", None)
    if inherited is None:
        return None
    fields = os.environ.pop(VARIABLE, "").split("\n")
    del sys._davos_inherited  # type: ignore[attr-defined]  # pylint: disable=protected-access
    paths, finders = inherited
    for path in paths:
        with contextlib.suppress(ValueError):
            sys.path.remove(path)
    sys.meta_path[:] = [finder for finder in sys.meta_path if finder not in finders]
    main = sys.modules.get("__main__")
    is_script = hasattr(main, "__file__") and getattr(main, "__spec__", None) is None
    return None if is_script or len(fields) != 4 else fields[3]


def without_project(env: Mapping[str, str]) -> dict[str, str]:
    """`env` for a process that isn't to see the Project (e.g. an installer)."""
    return {name: value for name, value in env.items() if name != VARIABLE}
