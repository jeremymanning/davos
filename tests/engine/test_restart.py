"""
The restart decision for an imported-package conflict (spec §5.4, §7; D4).

Real kernels (`run_in_kernel`) with a real notebook Project (`nb_env`).
The kernels have no front-end, so davos's JavaScript never runs: a
restart requested from the kernel never happens, which is exactly the
"front-end can't restart" case of Review Focus 3. Review Focus 4 (the
rerun recreates the conflict) is covered by the restart marker.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from collections.abc import Sequence
from pathlib import Path

import pytest

from .helpers import ipython_script, require_or_skip, run_in_kernel

MARKER = ".davos-restart.json"
MANUAL_NOTE = "Restart the kernel, then run the cells again."
LOOP_NOTE = "Restarting the kernel did not resolve this conflict: a cell above imports the old version again."


def timeout_note(timeout: float) -> str:
    return (
        f"davos asked the notebook to restart the kernel and rerun the cells up to this one, but the kernel was "
        f"not restarted within {timeout:g} s (the restart was cancelled, or this front-end can't run davos's "
        "JavaScript). Restart it yourself, e.g. Kernel > Restart Kernel and Run up to Selected Cell."
    )


def ide_note(ide: str) -> str:
    return f"Restart the kernel, then run the cells again (in {ide}: the notebook toolbar's Restart button)."


# "No wait": the tests that must not wait set restart_timeout = 30, so a wait
# would take at least 30 s. The time measured includes the installer's dry
# run (0.6 s locally, up to 2.6 s on CI's macOS runners), so the bound is
# well above that and well below the timeout.
NO_WAIT = 10

# the conflicting smuggle; prints what the conflict error carried, as JSON
CONFLICT_CELL = (
    "t = time.monotonic()\n"
    "try:\n"
    "    smuggle termcolor  # pip: termcolor==2.3.0\n"
    "except davos.core.exceptions.ImportedPackageConflictError as e:\n"
    "    print(json.dumps({'elapsed': time.monotonic() - t, 'notes': getattr(e, '__notes__', []), 'msg': str(e)}))"
)


def conflict_cells(setup: str, before: str = "") -> list[str]:
    """Cell 1 imports davos (after `before`), prints the Project folder, runs `setup`; then termcolor 2.4.0, then 2.3.0."""
    return [
        before + "import davos, json, time\nprint(davos.config.project.project_dir)\n" + setup,
        "smuggle termcolor  # pip: termcolor==2.4.0",
        CONFLICT_CELL,
    ]


def run_conflict(cells: Sequence[str], env: dict[str, str]) -> tuple[Path, dict[str, object]]:
    """(the Project folder, the conflict cell's JSON)."""
    lines = run_in_kernel(cells, env).splitlines()
    return Path(lines[0]), json.loads(lines[-1])


def project_dir_of(env: dict[str, str]) -> Path:
    """The notebook Project's folder, as a kernel with `env` sees it."""
    return Path(run_in_kernel(["import davos\nprint(davos.config.project.project_dir)"], env).splitlines()[0])


def test_auto_rerun_without_frontend_times_out(nb_env):  # Review Focus 3 (headless kernel: the JS never runs)
    project_dir, res = run_conflict(conflict_cells("davos.auto_rerun = True; davos.restart_timeout = 3"), nb_env)
    assert 3 <= res["elapsed"] < 3 + 5, res
    assert res["notes"] == [timeout_note(3)], res
    assert not (project_dir / MARKER).exists()


def test_restart_marker_stops_a_second_restart(nb_env):  # Review Focus 4
    """The marker a restart request leaves behind stops the rerun from asking again for the same conflict."""
    project_dir = project_dir_of(nb_env)
    (project_dir / MARKER).write_text(json.dumps({"dists": ["termcolor"], "time": time.time()}))
    seen_dir, res = run_conflict(conflict_cells("davos.auto_rerun = True; davos.restart_timeout = 30"), nb_env)
    assert seen_dir == project_dir
    assert res["elapsed"] < NO_WAIT, res
    assert res["notes"] == [LOOP_NOTE], res
    assert not (project_dir / MARKER).exists()


def test_stale_restart_marker_is_ignored(nb_env):
    """A marker older than a day is deleted at `import davos` and doesn't count as a restart for this conflict."""
    project_dir = project_dir_of(nb_env)
    (project_dir / MARKER).write_text(json.dumps({"dists": ["termcolor"], "time": time.time() - 2 * 86400}))
    _, res = run_conflict(conflict_cells("davos.auto_rerun = True; davos.restart_timeout = 1"), nb_env)
    assert 1 <= res["elapsed"] < 1 + 5, res
    assert res["notes"] == [timeout_note(1)], res
    assert not (project_dir / MARKER).exists()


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
    assert not (project_dir / MARKER).exists()


def test_conflict_without_auto_rerun_gets_manual_note(nb_env):
    """Jupyter without auto_rerun: the restart prompt is displayed without waiting; the note says how to restart."""
    project_dir, res = run_conflict(conflict_cells("davos.restart_timeout = 30"), nb_env)
    assert res["elapsed"] < NO_WAIT, res
    assert res["notes"] == [MANUAL_NOTE], res
    assert not (project_dir / MARKER).exists()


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
    assert not (project_dir / MARKER).exists()


def test_restart_timeout_validation(nb_env):
    cell = (
        "import davos, json, math\n"
        "from davos.core.exceptions import DavosConfigError\n"
        "default = davos.config.restart_timeout\n"
        "rejected = []\n"
        "for value in (0, -1, 'x', True, None, math.nan, math.inf):\n"
        "    try:\n"
        "        davos.restart_timeout = value\n"
        "    except DavosConfigError as e:\n"
        "        rejected.append(e.field)\n"
        "davos.configure(restart_timeout=5)\n"
        "after_int = davos.restart_timeout\n"
        "davos.config.restart_timeout = 2.5\n"
        "try:\n"
        "    davos.configure(restart_timeout=7, suppress_stdout='bad')\n"
        "except DavosConfigError:\n"
        "    pass\n"
        "print(json.dumps([default, rejected, after_int, davos.restart_timeout, 'restart_timeout=2.5' in repr(davos.config)]))"
    )
    out = run_in_kernel([cell], nb_env)
    default, rejected, after_int, after_failed, in_repr = json.loads(out.splitlines()[-1])
    assert default == 30.0
    assert rejected == ["restart_timeout"] * 7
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


def test_ipython_shell_without_kernel_displays_no_button(run_script):
    """An IPython shell without a kernel (terminal, embedded): no front-end shows a button, so none is displayed."""
    epilogue = (
        "sh.run_cell('try:\\n    smuggle termcolor  # pip: termcolor==2.3.0\\n'\n"
        "            'except davos.core.exceptions.ImportedPackageConflictError as e:\\n'\n"
        "            '    print(\"NOTES\", e.__notes__)')\n"
    )
    r = run_script(ipython_script("smuggle termcolor  # pip: termcolor==2.4.0", epilogue=epilogue))
    assert r.returncode == 0, r.stderr
    assert f"NOTES {[MANUAL_NOTE]!r}" in r.stdout, r.stdout
    assert "Javascript" not in r.stdout, r.stdout
