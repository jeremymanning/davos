import os
import subprocess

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


@pytest.mark.xfail(strict=True, raises=ImportError,
                   reason="IPython 9 removed IPython.core.inputtransformer; fixed in Task 4")
def test_kernel_without_server_falls_back(tmp_path):
    env = {k: v for k, v in os.environ.items() if k != "JPY_SESSION_NAME"} | {"DAVOS_HOME": str(tmp_path)}
    assert run_in_kernel("import davos\nprint(davos.config.project.name)", env).strip() == "davos-fallback"


@pytest.mark.xfail(strict=True, raises=ImportError,
                   reason="IPython 9 removed IPython.core.inputtransformer; fixed in Task 4")
def test_kernel_uses_jpy_session_name(tmp_path):
    nb = tmp_path / "nb.ipynb"
    nb.write_text("{}")
    env = dict(os.environ) | {"DAVOS_HOME": str(tmp_path / "h"), "JPY_SESSION_NAME": str(nb)}
    assert run_in_kernel("import davos\nprint(davos.config.project.name)", env).strip() == str(nb)


def test_require_pip_without_pip_raises_davos_error(plain_venv, run_script):
    r = run_script("import davos\ndavos.require_pip('>=22.3')", python=plain_venv)
    assert "DavosError" in r.stderr and "pip is not installed in this environment" in r.stderr
