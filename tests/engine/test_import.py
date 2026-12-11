import os
import subprocess
import sys
from pathlib import Path

import pytest

from .helpers import run_in_kernel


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
