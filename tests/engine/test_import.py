import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from .helpers import _run_cells, _started_kernel, make_notebook, run_in_kernel


def test_import_without_ipython(plain_venv, run_script):
    r = run_script("import sys, davos\nprint(davos.config.environment)\n"
                   "print('IPython' in sys.modules, 'ipykernel' in sys.modules)", python=plain_venv)
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == ["Python", "False False"]


def test_import_never_raises_with_unusable_home(plain_venv, run_script, tmp_path):
    bad = tmp_path / "not-a-dir"
    bad.write_text("")
    r = run_script("import davos\nprint('ok')", python=plain_venv, env={"DAVOS_HOME": str(bad)})
    assert r.returncode == 0 and r.stdout.strip() == "ok"
    assert str(bad) in r.stderr


def test_davos_home_env_var(plain_venv, run_script, tmp_path):
    r = run_script("import davos\nprint(davos.DAVOS_PROJECT_DIR)", python=plain_venv,
                   env={"DAVOS_HOME": str(tmp_path / "h")})
    assert r.stdout.strip() == str(tmp_path / "h" / "projects")


def test_script_gets_script_project(plain_venv, run_script, tmp_path):
    r = run_script("import davos\nprint(davos.config.project.name)", python=plain_venv)
    assert r.stdout.strip() == str((tmp_path / "script.py").resolve())


def test_python_c_gets_shell_project(plain_venv, tmp_path):
    r = subprocess.run([plain_venv, "-c", "import davos;print(davos.config.project.name)"],
                       capture_output=True, text=True, env={**os.environ, "DAVOS_HOME": str(tmp_path)})
    assert r.stdout.strip() == "python-shell"


def test_kernel_without_server_falls_back(tmp_path):
    env = {k: v for k, v in os.environ.items() if k != "JPY_SESSION_NAME"} | {"DAVOS_HOME": str(tmp_path)}
    assert run_in_kernel("import davos\nprint(davos.config.project.name)", env).strip() == "davos-fallback"


def test_kernel_uses_jpy_session_name(tmp_path):
    nb = tmp_path / "nb.ipynb"
    nb.write_text("{}")
    env = dict(os.environ) | {"DAVOS_HOME": str(tmp_path / "h"), "JPY_SESSION_NAME": str(nb)}
    assert run_in_kernel("import davos\nprint(davos.config.project.name)", env).strip() == str(nb)


def test_require_pip_without_pip_raises_davos_error(plain_venv, run_script):
    r = run_script("import davos\ndavos.require_pip('>=22.3')", python=plain_venv)
    assert "DavosError" in r.stderr and "pip is not installed in this environment" in r.stderr


def test_import_with_home_unset_and_davos_home_set(plain_venv, tmp_path):
    env = {k: v for k, v in os.environ.items() if k != "HOME"} | {"DAVOS_HOME": str(tmp_path / "h")}
    r = subprocess.run([plain_venv, "-c", "import davos;print(davos.DAVOS_PROJECT_DIR)"],
                       capture_output=True, text=True, env=env, check=False)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == str(tmp_path / "h" / "projects")


def test_pip_discovery_survives_unreadable_user_base(plain_venv, tmp_path):
    base = tmp_path / "userbase"
    base.mkdir()
    base.chmod(0)
    try:
        if os.access(base / "bin", os.X_OK):
            pytest.skip("directory permissions are not enforced for this user (root?)")
        env = {**os.environ, "DAVOS_HOME": str(tmp_path / "h"), "PYTHONUSERBASE": str(base)}
        r = subprocess.run([plain_venv, "-c", "import davos;print(davos.config.pip_executable)"],
                           capture_output=True, text=True, env=env, check=False)
    finally:
        base.chmod(0o755)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "None"


def test_script_project_safename_round_trip(plain_venv, run_script, tmp_path):
    script = tmp_path / "run.py"
    script.write_text("")
    code = f"""
from davos.core.project import _filepath_to_safename, _safename_to_filepath, Project
for path, safe in (("/a/b/run.py", "___a___b___run.py"), ("/a/b/nb.ipynb", "___a___b___nb")):
    assert _filepath_to_safename(path) == safe, safe
    assert _safename_to_filepath(safe) == path, path
p = {str(script)!r}
by_path = Project(p)
by_safe = Project(_filepath_to_safename(p))
assert by_path.name == by_safe.name == p, (by_path.name, by_safe.name)
assert by_path.project_dir == by_safe.project_dir
assert type(by_path) is type(by_safe), (type(by_path), type(by_safe))
print("ok")
"""
    r = run_script(code, python=plain_venv)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "ok"


def test_kernel_relative_jpy_session_name(tmp_path):
    # jupyter_server sets JPY_SESSION_NAME to the session's URL path (relative to the
    # server root) when it does not know the file name; the kernel's cwd is the notebook's dir
    (tmp_path / "nb.ipynb").write_text("{}")
    env = dict(os.environ) | {"DAVOS_HOME": str(tmp_path / "h"), "JPY_SESSION_NAME": "sub/dir/nb.ipynb"}
    out = run_in_kernel("import davos\nprint(davos.config.project.name)", env, cwd=tmp_path)
    assert out.strip() == str(tmp_path / "nb.ipynb")


def test_kernel_missing_notebook_falls_back(tmp_path):
    env = dict(os.environ) | {"DAVOS_HOME": str(tmp_path / "h"), "JPY_SESSION_NAME": str(tmp_path / "gone.ipynb")}
    out = run_in_kernel("import davos\nprint(davos.config.project.name)", env, cwd=tmp_path)
    assert out.strip() == "davos-fallback"


@pytest.mark.skipif(os.name == "nt", reason="the no-home sentinel is built on /dev/null semantics")
def test_no_home_sentinel_can_never_be_created():
    # Path.home() failing (a uid with no passwd entry) cannot be reproduced for real without
    # root, so this checks the path davos uses in that case: nothing can be created under it.
    sentinel = Path(os.devnull, "davos-home-unavailable")
    for target in (sentinel, sentinel / "projects", sentinel / "projects" / "x"):
        with pytest.raises(OSError):
            target.mkdir(parents=True, exist_ok=True)
        assert not target.is_dir()
    assert not Path("davos-home-unavailable").exists()


@pytest.mark.skipif(os.name == "nt", reason="the `ps` probe is POSIX-only")
@pytest.mark.parametrize("in_ipython", [False, True])
def test_import_survives_a_ps_that_cannot_be_run(tmp_path, in_ipython):
    """A `ps` on PATH without execute permission (PermissionError, not FileNotFoundError).

    davos no longer runs `ps` (Task 4 removed the interface probe); the
    property is kept: importing succeeds in plain Python and in an IPython
    terminal shell, and the default Project is the shell's.
    """
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "ps").write_text("#!/bin/sh\necho unreachable\n")  # mode 644: not executable
    check = "import davos\nprint('ok', davos.config.project.name)\n"
    if in_ipython:
        code = (
            "from IPython.terminal.interactiveshell import TerminalInteractiveShell\n"
            "sh = TerminalInteractiveShell.instance()\n"
            f"for cell in ({check!r},):\n"
            "    res = sh.run_cell(cell)\n"
            "    if not res.success:\n"
            "        raise (res.error_in_exec or res.error_before_exec)\n"
        )
    else:
        code = check
    # `python -c`: a script file would get the script's own Project
    env = {**os.environ, "PATH": str(bindir), "DAVOS_HOME": str(tmp_path / "davos-home")}
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env,
                       stdin=subprocess.DEVNULL, timeout=600, check=False)
    assert r.returncode == 0, r.stderr
    assert f"ok {'ipython-shell' if in_ipython else 'python-shell'}" in r.stdout, r.stdout


def test_config_repr_shows_every_field(run_script):
    r = run_script("import davos\nprint(repr(davos.config))")
    assert r.returncode == 0, r.stderr
    for field in ("allow_outside_project=False", "bubbles=True", "conda_avail=", "smuggled={}"):
        assert field in r.stdout, r.stdout


@pytest.mark.parametrize("case", ["clean", "unusable-home", "symlinked-project"])
def test_import_never_raises_with_warnings_as_errors(plain_venv, tmp_path, case):
    """`python -W error -c "import davos"`: a warning davos gives while importing goes to stderr, not up as an error.

    `unusable-home` warns from `davos/__init__.py` (the projects directory
    can't be created); `symlinked-project` warns while the default Project
    is activated (its directory is a link).
    """
    home = tmp_path / "home"
    expected = ""
    if case == "unusable-home":
        home.write_text("")
        expected = f"UserWarning: davos could not create its projects directory {home / 'projects'} "
    elif case == "symlinked-project":
        (home / "projects").mkdir(parents=True)
        (tmp_path / "elsewhere").mkdir()
        (home / "projects" / "python-shell").symlink_to(tmp_path / "elsewhere", target_is_directory=True)
        expected = "python-shell is a symbolic link; davos creates, changes and deletes Projects only as real directories"
    r = subprocess.run([plain_venv, "-W", "error", "-c", "import davos; print('ok', davos.config.project.name)"],
                       capture_output=True, text=True, env={**os.environ, "DAVOS_HOME": str(home)}, check=False)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "ok python-shell", r.stdout
    if expected:
        assert expected in r.stderr, r.stderr
        assert "Traceback" not in r.stderr, r.stderr
    else:
        assert r.stderr == "", r.stderr


# `-W error` for every warning but DeprecationWarning: Colab's pins (IPython
# 7.34, jupyter_client 7.4.9) raise their own DeprecationWarnings on Python
# 3.12+ while IPython or the kernel starts, and die before `import davos`.
# davos gives no DeprecationWarnings.
ERROR_BUT_DEPRECATION = ["error", "ignore::DeprecationWarning"]


def test_import_in_ipython_terminal_never_raises_with_warnings_as_errors(tmp_path):
    """`python -W error -m IPython -c "import davos"`: the terminal-shell RuntimeWarning goes to stderr."""
    env = {**os.environ, "DAVOS_HOME": str(tmp_path / "home")}
    warn_args = [arg for spec in ERROR_BUT_DEPRECATION for arg in ("-W", spec)]
    r = subprocess.run(
        [sys.executable, *warn_args, "-m", "IPython", "--no-banner", "-c",
         "import sys, davos; print(sys.warnoptions, 'ok', davos.config.project.name)"],
        capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=600, check=False,
    )
    assert r.returncode == 0, r.stdout + r.stderr
    # (IPython 7 may put a terminal-title escape sequence before it)
    assert r.stdout.strip().splitlines()[-1].endswith(f"{ERROR_BUT_DEPRECATION} ok ipython-shell"), r.stdout + r.stderr
    assert "RuntimeWarning: davos does not officially support IPython terminal shells." in r.stderr, r.stderr


@pytest.mark.parametrize("notebook", ["not-found", "missing-file", "relative-name-cwd-deleted"])
def test_kernel_import_never_raises_with_warnings_as_errors(tmp_path, notebook):
    """A kernel run with warnings as errors, no notebook found: `import davos` gives davos-fallback, the warning on stderr.

    "relative-name-cwd-deleted" (review 7, Y1): a relative `JPY_SESSION_NAME`
    (jupyter_server sets one for a session opened without a name) is resolved
    against the kernel's working directory, which was deleted before
    `import davos`.
    """
    env = {k: v for k, v in os.environ.items() if k != "JPY_SESSION_NAME"} | {
        "DAVOS_HOME": str(tmp_path / "h"),
        "PYTHONWARNINGS": ",".join(ERROR_BUT_DEPRECATION),
    }
    cwd = tmp_path
    cells = ["import sys\nprint(sys.warnoptions)"]
    if notebook == "missing-file":
        env["JPY_SESSION_NAME"] = str(tmp_path / "gone.ipynb")
        expected = f"UserWarning: The file for the default project {str(tmp_path / 'gone.ipynb')!r} does not exist."
    else:
        expected = "UserWarning: Failed to identify notebook path (ProjectNotebookNotFoundError: "
    if notebook == "relative-name-cwd-deleted":
        env["JPY_SESSION_NAME"] = "nb.ipynb"
        cwd = tmp_path / "deleted"
        cwd.mkdir()
        cells.append("import os\nos.rmdir(os.getcwd())")
    with _started_kernel("python3", env, cwd) as (_, client):
        out = _run_cells(client, [*cells, "import davos\nprint('ok', davos.config.project.name)"], 120,
                         include_stderr=True)
    lines = out.splitlines()
    assert lines[0] == str(ERROR_BUT_DEPRECATION), out
    assert "ok davos-fallback" in lines, out
    assert expected in out, out


@pytest.mark.parametrize("pid", [2**31, 2**63], ids=["pid-2**31", "pid-2**63"])
@pytest.mark.parametrize("session", ["gone.py", "Untitled.ipynb"])
def test_kernel_import_never_raises_with_an_out_of_range_server_pid(tmp_path, pid, session):
    """A2: a malformed server file in the runtime dir whose pid no process can have (above the platform's range;
    `os.kill` raised OverflowError for it), in a kernel whose JPY_SESSION_NAME names a missing file: `import davos`
    (warnings as errors) gives davos-fallback with the usual warning and never raises. The file is skipped as
    malformed. "gone.py" (a renamed text notebook or a console: the servers are asked first) raised before;
    "Untitled.ipynb" is the control (the other way into the lookup, which already fell back)."""
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    (runtime / "jpserver-1.json").write_text(json.dumps(
        {"url": "http://127.0.0.1:9/", "token": "abc", "root_dir": str(tmp_path), "pid": pid}
    ))
    missing = str((tmp_path / session).resolve())
    env = {k: v for k, v in os.environ.items() if k != "JPY_SESSION_NAME"} | {
        "DAVOS_HOME": str(tmp_path / "h"),
        "PYTHONWARNINGS": ",".join(ERROR_BUT_DEPRECATION),
        "JUPYTER_RUNTIME_DIR": str(runtime),
        "JPY_SESSION_NAME": missing,
    }
    with _started_kernel("python3", env, tmp_path) as (_, client):
        out = _run_cells(client, ["import davos\nprint('ok', davos.config.project.name)",
                                  "from davos.core.notebook_path import running_servers\n"
                                  f"print('servers', running_servers({str(runtime)!r}))"], 120, include_stderr=True)
    lines = out.splitlines()
    assert "ok davos-fallback" in lines, out
    assert "servers []" in lines, out  # skipped as malformed
    assert "OverflowError" not in out and "Traceback" not in out, out
    if session == "gone.py":
        # no server could be asked: the lookup's usual warning, saying what was tried
        assert ("UserWarning: Failed to identify notebook path (ProjectNotebookNotFoundError: Could not find the "
                f"notebook for this kernel. Tried: Jupyter servers in {runtime} (none running); JPY_SESSION_NAME "
                f"(names no file: {missing!r})). Falling back to generic default project") in out, out
    else:
        assert f"UserWarning: The file for the default project {missing!r} does not exist." in out, out


def test_found_path_with_a_dollar_sign_is_not_expanded(tmp_path):
    """Z3: a notebook (and a script) whose path holds `$HOME`, in a folder whose name holds it too, exist. The path
    davos finds for them is the file's real path, not one a user typed: `$HOME` in it is not expanded, so each gets
    its own Project with no warning (before, `$HOME` was expanded, the file "did not exist", and davos fell back to
    `davos-fallback`). A name a user types still has its variables expanded."""
    folder = tmp_path / "dir$HOME"
    nb = make_notebook(folder / "we ird$HOME.ipynb")
    script = folder / "s$HOME.py"
    script.write_text("import davos\nprint('script', davos.config.project.name)\n")
    env = {k: v for k, v in os.environ.items() if k != "JPY_SESSION_NAME"} | {
        "DAVOS_HOME": str(tmp_path / "h"),
        "PYTHONWARNINGS": ",".join(ERROR_BUT_DEPRECATION),
        # as jupyter_server sets it for the notebook's session
        "JPY_SESSION_NAME": str(nb),
    }
    with _started_kernel("python3", env, folder) as (_, client):
        out = _run_cells(client, [
            "import davos\nprint('ok', davos.config.project.name)",
            "from davos.core.project import _get_project_name_type\n"
            "print('typed', _get_project_name_type('$HOME/typed.ipynb')[0])",
        ], 120, include_stderr=True)
    lines = out.splitlines()
    assert f"ok {nb.resolve()}" in lines, out
    assert f"typed {Path(os.path.expandvars('$HOME/typed.ipynb')).resolve()}" in lines, out
    assert "Warning" not in out, out
    r = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, cwd=folder,
                       env={**os.environ, "DAVOS_HOME": str(tmp_path / "h")}, check=False)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == f"script {script.resolve()}", r.stdout + r.stderr
    assert "Warning" not in r.stderr, r.stderr


def test_activation_warning_at_import_keeps_its_origin(plain_venv, tmp_path):
    """
    A Project activation warning that `import davos` shows again is attributed
    where activation gives it (davos/core/config.py, the `project` setter),
    as when the Project is set by hand: same category, file and line, and a
    filter on its module (`-W ignore::UserWarning:davos.core.config`) applies.
    """
    home = tmp_path / "home"
    (home / "projects").mkdir(parents=True)
    (tmp_path / "elsewhere").mkdir()
    (home / "projects" / "python-shell").symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    env = {**os.environ, "DAVOS_HOME": str(home)}
    code = (
        "import json, warnings\n"
        "def seen(rec):\n"
        "    return [[w.category.__name__, w.filename, w.lineno] for w in rec if 'symbolic link' in str(w.message)]\n"
        "with warnings.catch_warnings(record=True) as rec:\n"
        "    warnings.simplefilter('always')\n"
        "    import davos\n"
        "at_import = seen(rec)\n"
        "from davos.core.project import Project\n"
        "davos.config.project = Project('other-project')\n"
        "with warnings.catch_warnings(record=True) as rec:\n"
        "    warnings.simplefilter('always')\n"
        "    davos.config.project = Project('python-shell')\n"
        "print(json.dumps({'import': at_import, 'by_hand': seen(rec)}))\n"
    )
    r = subprocess.run([plain_venv, "-c", code], capture_output=True, text=True, env=env, check=False)
    assert r.returncode == 0, r.stderr
    res = json.loads(r.stdout.splitlines()[-1])
    assert len(res["import"]) == 1 and res["import"] == res["by_hand"], res
    assert res["import"][0][1].endswith(os.path.join("davos", "core", "config.py")), res
    r = subprocess.run([plain_venv, "-W", "ignore::UserWarning:davos.core.config", "-c", "import davos; print('ok')"],
                       capture_output=True, text=True, env=env, check=False)
    assert r.returncode == 0 and r.stdout.strip() == "ok", r.stderr
    assert r.stderr == "", r.stderr
