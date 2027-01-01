"""Installs where davos can't write, or that would change the per-user site: nothing may be installed anywhere."""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from davos.core.exceptions import InstallerError
from davos.core.installers import get_installer
from davos.core.installers.base import InstallTarget

from .helpers import REPO, git_project

pytestmark = pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="POSIX permissions, not root")

# every test sets PYTHONUSERBASE to a scratch folder: the user's own user site is never touched
OFF = {"DAVOS_ALLOW_OUTSIDE_PROJECT": "1"}
SMUGGLE = """
import os, sys, davos
from davos.core.exceptions import SmugglerError
if os.environ.get('TEST_PROJECT') != 'on':
    davos.project = None
else:
    davos.project.ensure_env()
    print('KIND', davos.project.kind)
    os.chmod(davos.project.site_packages_dir, 0o555)
try:
    davos.smuggle('{name}', {onion!r})
    print('OK')
except SmugglerError as e:
    print('ERR', type(e).__name__, str(e).replace(chr(10), ' '))
finally:
    if os.environ.get('TEST_PROJECT') == 'on':
        os.chmod(davos.project.site_packages_dir, 0o755)
"""


@contextlib.contextmanager
def unwritable(folder: Path) -> Iterator[None]:
    """`folder` without write permission."""
    mode = folder.stat().st_mode
    folder.chmod(0o555)
    try:
        yield
    finally:
        folder.chmod(mode)


@pytest.fixture(scope="module")
def shared_python(tmp_path_factory) -> Path:
    """A Python with pip and davos that sees the per-user site, as a system-wide one does.

    (A venv with `--system-site-packages`: pip falls back to the per-user
    site there too when site-packages isn't writable.)
    """
    base = tmp_path_factory.mktemp("shared-python")
    env = {**os.environ, "PYTHONUSERBASE": str(base / "user-base")}
    subprocess.run([sys.executable, "-m", "venv", "--system-site-packages", str(base / "venv")], check=True, env=env)
    python = base / "venv" / "bin" / "python"
    subprocess.run([str(python), "-m", "pip", "install", "--disable-pip-version-check", "--ignore-installed", str(REPO)],
                   check=True, capture_output=True, text=True, env=env)
    return python


def _site_packages(python: Path) -> Path:
    code = "import sysconfig; print(sysconfig.get_path('purelib'))"
    return Path(subprocess.run([str(python), "-c", code], capture_output=True, text=True, check=True).stdout.strip())


def _contents(python: Path) -> list[Path]:
    """What is installed: the entries of the environment and of its site-packages and scripts directories.

    (Without the lock file uv takes in the environment, in a dry run too.)
    """
    site_packages = _site_packages(python)
    return sorted(p for d in (python.parents[1], python.parent, site_packages) for p in d.iterdir()
                  if p.name != ".lock")


@pytest.mark.parametrize("args", [
    (), ("--isolated",),
    ("-v", "--pre", "--upgrade", "--force-reinstall", "--ignore-installed", "--no-deps", "--no-cache-dir",
     "--prefer-binary", "--no-build-isolation", "--no-compile"),
], ids=["plain", "isolated", "many"])
@pytest.mark.parametrize("pip_version", ["22.3", "current"])
def test_pip_never_falls_back_to_the_user_site(shared_python, tmp_path, monkeypatch, pip_version, args):
    """pip itself (davos's oldest supported one, and the current one): site-packages isn't writable, and pip fails
    instead of "Defaulting to user installation"; its dry run doesn't plan for the per-user site either."""
    from davos import config

    user_base = tmp_path / "user-base"
    monkeypatch.setenv("PYTHONUSERBASE", str(user_base))
    monkeypatch.setattr(config, "_pip_executable", config._pip_executable)  # (restored afterwards)
    monkeypatch.setattr(config, "_pip_executable_explicit", config._pip_executable_explicit)
    if pip_version != "current":
        if sys.version_info >= (3, 12):
            pytest.skip(f"pip {pip_version} doesn't run on Python 3.12+")
        subprocess.run([sys.executable, "-m", "venv", str(tmp_path / "old")], check=True)
        old_pip = tmp_path / "old" / "bin" / "pip"
        subprocess.run([str(old_pip), "install", "-q", f"pip=={pip_version}"], check=True, capture_output=True)
        assert subprocess.run([str(old_pip), "--version"], capture_output=True, text=True,
                              check=True).stdout.startswith(f"pip {pip_version} ")
        config.pip_executable = str(old_pip)
    target = InstallTarget(shared_python, shared_python.parents[1], _site_packages(shared_python), "venv")
    before = _contents(shared_python)
    pip = get_installer("pip")
    with unwritable(target.site_packages):
        assert [c.name for c in pip.dry_run(["termcolor==2.4.0"], target, args).changes] == ["termcolor"]
        with pytest.raises(InstallerError) as exc:
            pip.install(["termcolor==2.4.0"], target, args, live=False)
    assert "Permission denied" in exc.value.stderr and "Defaulting to user" not in exc.value.output
    assert not user_base.exists() and _contents(shared_python) == before


def test_unwritable_dir(shared_python):
    from davos.core.installers.base import unwritable_dir

    target = InstallTarget(shared_python, shared_python.parents[1], _site_packages(shared_python), "venv")
    assert unwritable_dir(target) is None
    for folder in (target.site_packages, shared_python.parent):
        with unwritable(folder):
            assert unwritable_dir(target) == folder
    # a directory that doesn't exist yet: the one it would be made in counts
    empty = InstallTarget(shared_python.parent / "none" / "python", shared_python.parents[1] / "new",
                          shared_python.parents[1] / "new" / "site-packages", "venv")
    assert unwritable_dir(empty) is None
    with unwritable(shared_python.parents[1]):
        assert unwritable_dir(empty) == shared_python.parents[1]


@pytest.mark.parametrize("where", ["site-packages", "scripts"])
@pytest.mark.parametrize("onion", ["pip: tabulate==0.9.0", "pip: tabulate==0.9.0 --isolated", "uv: tabulate==0.9.0",
                                   "editable"])
def test_projects_off_and_not_writable_installs_nothing(shared_python, run_script, tmp_path, uv_exe, onion, where):
    """R20-I1: the error says what is wrong and what to do, before the installer runs; nothing is installed anywhere.

    The scripts directory counts too: pip writes the scripts last, and a package whose scripts failed stays behind.
    """
    if onion == "editable":
        onion = f"pip: -e git+{git_project(tmp_path, 'davos_ro_probe').as_uri()}#egg=davos-ro-probe"
    folder = _site_packages(shared_python) if where == "site-packages" else shared_python.parent
    user_base = tmp_path / "user-base"
    env = {**OFF, "PYTHONUSERBASE": str(user_base), "PATH": f"{uv_exe.parent}{os.pathsep}{os.environ['PATH']}"}
    before = _contents(shared_python)
    with unwritable(folder):
        r = run_script(SMUGGLE.format(name="tabulate", onion=onion), python=shared_python, env=env, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == [
        f"ERR UnsafeTargetError davos can't install into the running environment ({shared_python.parents[1]}): you "
        f"don't have permission to write to {folder}. Nothing was installed. Use a Project instead, which davos keeps "
        "in a directory of your own: run davos.use_default_project() and smuggle again."
    ], r.stdout + r.stderr
    assert not user_base.exists() and _contents(shared_python) == before


def test_not_writable_but_nothing_to_install(shared_python, run_script, tmp_path):
    """A requirement that is met is used, also one only a dry run can tell (extras)."""
    env = {**OFF, "PYTHONUSERBASE": str(tmp_path / "user-base")}
    with unwritable(_site_packages(shared_python)):
        for onion in ("pip: packaging", "pip: packaging[no-such-extra]"):
            r = run_script(SMUGGLE.format(name="packaging", onion=onion), python=shared_python, env=env)
            assert r.stdout.splitlines()[-1:] == ["OK"], r.stdout + r.stderr


def test_project_environment_not_writable(shared_python, run_script, tmp_path):
    """The same in a Project, with advice that fits it."""
    user_base = tmp_path / "user-base"
    env = {"TEST_PROJECT": "on", "PYTHONUSERBASE": str(user_base)}
    r = run_script(SMUGGLE.format(name="tabulate", onion="pip: tabulate==0.9.0"), python=shared_python, env=env)
    kind, err = r.stdout.splitlines()
    assert kind == "KIND venv" and err.startswith("ERR UnsafeTargetError davos can't install into Project "), r.stdout
    assert err.endswith("/site-packages. Nothing was installed. Make that directory writable, or use another Project "
                        "(davos.project = <name>)."), err
    assert not user_base.exists()


@pytest.mark.parametrize(("flags", "env_vars", "outcome"), [
    (["-s"], {}, "OK"), (["-I"], {}, "OK"), ([], {"PYTHONNOUSERSITE": "1"}, "OK"), (["-P", "-s"], {}, "OK"),
    # Python ignores the variable here, and sees the per-user site; so must pip
    (["-E"], {"PYTHONNOUSERSITE": "1"}, "ERR UnsafeTargetError"), (["-P"], {}, "ERR UnsafeTargetError"),
], ids=["s", "I", "NOUSERSITE", "P-s", "E-NOUSERSITE", "P"])
def test_user_site_that_this_python_ignores_is_left_alone(conda_parent, run_script, tmp_path, flags, env_vars, outcome):
    """R21-M2: Projects off, and Python started without the per-user site: pip doesn't see it either, so it installs
    into the environment and doesn't uninstall the package's other version from the per-user site."""
    python = conda_parent("")
    env = {**os.environ, **OFF, "PYTHONUSERBASE": str(tmp_path / "user-base"), "DAVOS_HOME": str(tmp_path / "home")}
    pip = [str(python), "-m", "pip", "-q", "--disable-pip-version-check"]
    subprocess.run([*pip, "install", "--user", "termcolor==2.3.0"], check=True, env=env)
    installed = sorted(p for p in (tmp_path / "user-base").rglob("*") if "__pycache__" not in p.parts)
    before = _contents(python)
    script = tmp_path / "script.py"
    script.write_text(SMUGGLE.format(name="termcolor", onion="pip: termcolor==2.4.0")
                      + "print(sys.modules['termcolor'].__file__ if 'termcolor' in sys.modules else '')\n")
    try:
        r = subprocess.run([str(python), *flags, str(script)], env={**env, **env_vars}, cwd=tmp_path,
                           capture_output=True, text=True, timeout=600, check=False)
        result, file = r.stdout.split("\n")[-3:-1]
        assert result.startswith(outcome), r.stdout + r.stderr
        assert sorted(p for p in (tmp_path / "user-base").rglob("*") if "__pycache__" not in p.parts) == installed
        if outcome == "OK":
            assert Path(file).parents[1] == _site_packages(python), file
        else:
            assert _contents(python) == before
    finally:  # (the environment is shared)
        if _contents(python) != before:
            subprocess.run([*pip[:1], "-s", *pip[1:], "uninstall", "-y", "termcolor"], check=True, env=env)
    assert _contents(python) == before


@pytest.mark.parametrize("flags", [["-E"], ["-I"], ["-s"], ["-P"], []])
def test_pip_sees_the_sites_of_this_python(tmp_path, flags):
    """What a Python in pip's environment sees: the same per-user site, also if the variables were changed or removed since."""
    code = ("import json, os, site, subprocess, sys\nimport davos\nfrom davos.core.installers import pip\n"
            "ask = 'import json, site, sys; print(json.dumps([site.ENABLE_USER_SITE, site.getuserbase(), "
            "site.getusersitepackages()]))'\n"
            "def seen():\n    return json.loads(subprocess.check_output([sys._base_executable, '-c', ask], env=pip._pip_env()))\n"
            "here = [not sys.flags.no_user_site, site.getuserbase(), site.getusersitepackages()]\n"
            "first = seen() == here\nos.environ |= {'PYTHONUSERBASE': sys.argv[1], 'PYTHONNOUSERSITE': '1'}\n"
            "second = seen() == here\ndel os.environ['PYTHONUSERBASE']\n"
            "print(json.dumps([first, second, seen() == here, '-P' in pip._pip_command(), 'PYTHONPATH' in pip._pip_env()]))")
    env = {**os.environ, "PYTHONUSERBASE": str(tmp_path / "base"), "DAVOS_HOME": str(tmp_path / "home")}
    # (`-I` and `-E` ignore PYTHONPATH)
    env = {k: v for k, v in env.items() if k != "PYTHONNOUSERSITE"} | {"PYTHONPATH": str(tmp_path)}
    r = subprocess.run([sys.executable, *flags, "-c", code, str(tmp_path / "other")], env=env, cwd=tmp_path,
                       capture_output=True, text=True, timeout=120, check=True)
    assert json.loads(r.stdout) == [True, True, True, flags in (["-I"], ["-P"]), flags not in (["-I"], ["-E"])], r.stdout


def test_conda_python_never_uses_or_changes_the_user_site(conda_parent, run_script, tmp_path, monkeypatch):
    """A conda Python (no virtual environment: pip would fall back to the per-user site, and uninstalls from it).

    Projects off: a package in the per-user site is never changed, with any installer, and an environment that isn't
    writable gets the clear error. In a conda Project, where davos runs pip through its own runner, pip doesn't
    fall back either.
    """
    python = conda_parent("")
    user_base = tmp_path / "user-base"
    env = {**OFF, "PYTHONUSERBASE": str(user_base)}
    subprocess.run([str(python), "-m", "pip", "install", "-q", "--user", "termcolor==2.3.0"], check=True,
                   env={**os.environ, **env})
    installed = sorted(p for p in user_base.rglob("*") if "__pycache__" not in p.parts)
    before = _contents(python)
    for onion in ("pip: termcolor==2.4.0", "conda: termcolor=2.4.0"):
        r = run_script(SMUGGLE.format(name="termcolor", onion=onion), python=python, env=env)
        assert r.stdout.splitlines()[-1].startswith(
            f"ERR UnsafeTargetError davos can't install into the running environment ({python.parents[1]}): that would "
            "change termcolor 2.3.0 in your per-user site-packages directory ("), r.stdout + r.stderr
    with unwritable(_site_packages(python)):
        for onion in ("pip: tabulate==0.9.0", "conda: tabulate=0.9.0"):
            r = run_script(SMUGGLE.format(name="tabulate", onion=onion), python=python, env=env)
            assert "you don't have permission to write to" in r.stdout.splitlines()[-1], r.stdout + r.stderr
    # what is there is used
    r = run_script(SMUGGLE.format(name="termcolor", onion="pip: termcolor==2.3.0"), python=python, env=env)
    assert r.stdout.splitlines() == ["OK"], r.stdout + r.stderr
    # a conda Project: pip itself (davos's check comes before it in a smuggle)
    r = run_script("import davos\np = davos.project\nprint(p.ensure_env().kind, p.env_dir)", python=python, env=env)
    kind, prefix = r.stdout.split()
    assert kind == "conda"
    target = InstallTarget.from_prefix(Path(prefix), "conda")
    monkeypatch.setenv("PYTHONUSERBASE", str(user_base))
    with unwritable(target.site_packages):
        with pytest.raises(InstallerError, match="Permission denied"):
            get_installer("pip").install(["tabulate==0.9.0"], target, (), live=False)
    assert sorted(p for p in user_base.rglob("*") if "__pycache__" not in p.parts) == installed
    assert _contents(python) == before
