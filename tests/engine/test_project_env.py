"""Projects are real virtual environments (venv, or conda env under a conda Python)."""

from __future__ import annotations

import ast
import errno
import hashlib
import json
import os
import platform
import re
import shutil
import signal
import site
import subprocess
import sys
import time
import unicodedata
from importlib import metadata
from pathlib import Path
from uuid import uuid4

import pytest

from davos.core.exceptions import DavosProjectError, ProjectEnvironmentError
from davos.core.installers import get_installer
from davos.core.project import DAVOS_HOME_ADVICE, METADATA_FILENAME, _filepath_to_safename, _safename_to_filepath, project_dirname

from .helpers import (
    IDE_ENV_VARS, REPO, make_notebook, read_line, run_in_kernel, run_installer, run_with_pty, wait_for_file,
)


def _conda_tool_present() -> bool:
    """Whether conda or mamba is installed: `$CONDA_EXE`/`$MAMBA_EXE` naming a file, or on PATH."""
    return any(
        (os.environ.get(f"{tool.upper()}_EXE") and Path(os.environ[f"{tool.upper()}_EXE"]).is_file())
        or shutil.which(tool)
        for tool in ("conda", "mamba")
    )


# The kind of Project this interpreter must make, from facts about it (not
# from davos): "conda" for a conda Python (a `conda-meta` directory in its
# prefix) when conda or mamba is installed (the CI `conda` job), else "venv".
KIND = "conda" if Path(sys.prefix, "conda-meta").is_dir() and _conda_tool_present() else "venv"
CREATORS = {"venv": {"uv", "venv"}, "conda": {"conda", "mamba"}}


def _is_env_of_kind(env_dir: Path) -> bool:
    """Whether `env_dir` is an environment of kind `KIND` (and not of the other kind)."""
    venv, conda = (env_dir / "pyvenv.cfg").is_file(), (env_dir / "conda-meta").is_dir()
    return (venv, conda) == ((True, False) if KIND == "venv" else (False, True))


def _own_packages_before_installs(project):
    """What a new Project's environment holds of its own: nothing in a venv; conda's pip in a conda env."""
    packages = project.installed_packages
    if KIND == "venv":
        assert packages == []
    else:
        # the conda Python package brings pip (`add_pip_as_python_dependency`);
        # on conda-forge, with Python 3.11 also setuptools, wheel and wheel's
        # packaging (Python 3.13: pip only)
        assert {name for name, _ in packages} <= {"pip", "setuptools", "wheel", "packaging"}, packages
    return packages


def test_env_created_lazily_then_real_venv(fresh_project):
    p = fresh_project
    assert not p.env_dir.exists()
    assert p.kind is None
    t = p.ensure_env()
    assert _is_env_of_kind(p.env_dir) and t.python == p.python and p.kind == KIND
    out = subprocess.run(
        [p.python, "-c", "import sys; print(sys.version_info[:2])"], capture_output=True, text=True
    ).stdout
    assert out.strip() == str(sys.version_info[:2])
    meta = json.loads(p.metadata_file.read_text())
    assert meta["kind"] == KIND and meta["python_version"] == platform.python_version()
    assert meta["created_with"] in CREATORS[KIND]
    assert meta["parent_executable"] == sys.executable
    assert t.site_packages == p.site_packages_dir and p.site_packages_dir.is_dir()
    assert p.target == t


def test_project_python_sees_parent_packages(fresh_project):
    fresh_project.ensure_env()
    out = subprocess.run(
        [fresh_project.python, "-c", "import tqdm; print(tqdm.__version__)"],
        capture_output=True,
        text=True,
    )
    assert out.stdout.strip() == metadata.version("tqdm")
    pth = (fresh_project.site_packages_dir / "_davos_parent.pth").read_text().splitlines()
    assert set(site.getsitepackages()) <= set(pth)
    assert not any(line.startswith("import") for line in pth)


def test_venv_fallback_without_uv(plain_venv, run_script):
    r = run_script(
        "import davos\np = davos.config.project\np.ensure_env()\n"
        "import json; print(json.loads(p.metadata_file.read_text())['created_with'])",
        python=plain_venv,
        env={"PATH": ""},
    )
    assert r.stdout.strip() == "venv", r.stderr


def test_activate_and_deactivate(fresh_project):
    fresh_project.ensure_env()
    fresh_project.activate()
    assert sys.path[0] == str(fresh_project.site_packages_dir)
    fresh_project.deactivate()
    assert str(fresh_project.site_packages_dir) not in sys.path


def test_python_version_mismatch(fresh_project):
    fresh_project.ensure_env()
    meta = json.loads(fresh_project.metadata_file.read_text())
    meta["python_version"] = "3.10.0"
    fresh_project.metadata_file.write_text(json.dumps(meta))
    with pytest.warns(RuntimeWarning, match="created with Python 3.10"):
        fresh_project.activate()
    # nothing is prepended
    assert str(fresh_project.site_packages_dir) not in sys.path
    # the path comes from the environment itself, not from the (mismatched) metadata
    assert fresh_project.site_packages_dir.is_dir()
    with pytest.raises(ProjectEnvironmentError, match="created with Python 3.10"):
        fresh_project.ensure_env()


def test_parent_change_rewrites_pth(fresh_project):
    fresh_project.ensure_env()
    pth = fresh_project.site_packages_dir / "_davos_parent.pth"
    pth.write_text("/nonexistent/site-packages\n")
    meta = json.loads(fresh_project.metadata_file.read_text())
    meta["parent_executable"] = "/nonexistent/python"
    fresh_project.metadata_file.write_text(json.dumps(meta))
    fresh_project.activate()
    fresh_project.deactivate()
    assert json.loads(fresh_project.metadata_file.read_text())["parent_executable"] == sys.executable
    assert set(site.getsitepackages()) <= set(pth.read_text().splitlines())


def test_installed_packages_and_freeze(fresh_project):
    target = fresh_project.ensure_env()
    own = _own_packages_before_installs(fresh_project)
    get_installer("pip").install(["tabulate==0.9.0"], target, (), live=False)
    expected = sorted([*own, ("tabulate", "0.9.0")])
    assert fresh_project.installed_packages == expected
    assert fresh_project.freeze() == "\n".join(f"{n}=={v}" for n, v in expected)


def test_safe_names():
    assert _filepath_to_safename("/a/b/run.py") == "___a___b___run.py"
    assert _safename_to_filepath("___a___b___run.py") == "/a/b/run.py"
    assert _safename_to_filepath("___a___b___nb") == "/a/b/nb.ipynb"


def test_conda_kind_project(davos_wheel, conda_exe, conda_target, run_script):
    py = conda_target("conda").python
    _pip_install(davos_wheel, py)
    r = run_script(
        "import davos\np = davos.config.project\np.ensure_env()\n"
        "print(p.kind, (p.env_dir / 'conda-meta').is_dir())",
        python=py,
        env={"CONDA_EXE": str(conda_exe)},
    )
    assert r.stdout.strip() == "conda True", r.stderr


@pytest.mark.parametrize("flavor", ["conda", "mamba"])
def test_conda_project_without_docstrings(flavor, davos_wheel, conda_target, run_script, request):  # R30-F7
    """`PYTHONOPTIMIZE=2` reaches conda (itself in Python) and mamba too: a conda Project is made, and installed into."""
    exe = request.getfixturevalue(f"{flavor}_exe")
    # (other tests install tabulate into the shared "main" environment: davos would use that one)
    py = conda_target("conda", "optimized").python
    _pip_install(davos_wheel, py)
    r = run_script(
        "import davos, sys\ndavos.suppress_stdout = True\n"
        f"found = davos.smuggle('tabulate', '{flavor}: tabulate=0.9.0 -c conda-forge --override-channels')\n"
        "print(sys.flags.optimize, davos.project.kind, found.__version__, found.__file__.startswith(str(davos.project.env_dir)))",
        python=py,
        env={f"{flavor.upper()}_EXE": str(exe), "PYTHONOPTIMIZE": "2"},
    )
    assert r.stdout.strip() == "2 conda 0.9.0 True", r.stderr


def test_conda_project_refuses_the_base_environment(davos_wheel, conda_exe, conda_target, run_script):
    """A Project env path that is (samefile) the conda base is never created into or cleared.

    The link is refused by the location check before the conda base check runs.
    """
    from davos.core.installers.conda import conda_root_prefix

    base = conda_root_prefix(conda_exe)
    before = sorted(p.name for p in (base / "conda-meta").iterdir())
    py = conda_target("conda").python
    _pip_install(davos_wheel, py)
    r = run_script(
        "import os, davos\n"
        "from davos.core.exceptions import ProjectEnvironmentError\n"
        "p = davos.config.project\n"
        f"os.symlink({str(base)!r}, p.env_dir)\n"
        "try:\n    p.ensure_env()\n"
        "except ProjectEnvironmentError as e:\n    print('refused', repr(str(e)))\n"
        "print(p.env_dir.is_symlink())",
        python=py,
        env={"CONDA_EXE": str(conda_exe)},
    )
    lines = r.stdout.strip().splitlines()
    assert lines[0].startswith("refused") and "symbolic link" in lines[0], r.stderr
    assert lines[1] == "True"
    assert sorted(p.name for p in (base / "conda-meta").iterdir()) == before


def test_conda_project_path_too_long_is_a_clear_error(davos_wheel, conda_exe, conda_target, run_script, tmp_path):
    """conda can't put an environment at a path over 255 bytes: say so before running conda."""
    py = conda_target("conda").python
    _pip_install(davos_wheel, py)
    long_home = tmp_path / ("h" * 200)
    r = run_script(
        "import davos\n"
        "from davos.core.exceptions import ProjectEnvironmentError\n"
        "p = davos.config.project\n"
        "try:\n    p.ensure_env()\n"
        "except ProjectEnvironmentError as e:\n    print('raised', repr(str(e)))\n"
        "print(p.env_dir.exists())",
        python=py,
        env={"CONDA_EXE": str(conda_exe), "DAVOS_HOME": str(long_home)},
    )
    lines = r.stdout.strip().splitlines()
    assert lines[0].startswith("raised") and "at most 255 bytes" in lines[0], r.stderr
    assert "DAVOS_HOME" in lines[0]
    # the message names the environment path (D1: the folder name is short, the home is not)
    assert f"{long_home}{os.sep}projects{os.sep}script.py-" in lines[0]
    assert lines[1] == "False"


def test_leftover_env_symlink_is_refused(fresh_project, tmp_path):
    """A symlink at the env path (not created by davos) is never followed, cleared or replaced."""
    outside = tmp_path / "outside"
    outside.mkdir()
    keep = outside / "keep.txt"
    keep.write_text("keep")
    fresh_project.env_dir.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ProjectEnvironmentError, match="symbolic link"):
        fresh_project.ensure_env()
    assert keep.read_text() == "keep"
    assert fresh_project.env_dir.is_symlink()
    fresh_project.env_dir.unlink()


def test_leftover_partial_env_is_recreated(fresh_project):
    """An env directory without davos metadata (e.g. an interrupted creation) is rebuilt."""
    fresh_project.env_dir.mkdir()
    (fresh_project.env_dir / "junk.txt").write_text("junk")
    assert not fresh_project.env_exists()
    fresh_project.ensure_env()
    assert fresh_project.env_exists()
    assert not (fresh_project.env_dir / "junk.txt").exists()


def test_uv_env_creation_ignores_redirecting_config(uv_exe, plain_venv, tmp_path, run_script):
    """`uv venv` runs with `--no-config` and without uv's location-steering variables.

    The script runs in a venv (whose Projects are venvs, made with the uv on
    PATH), also when the suite runs on a conda Python.
    """
    bad_config = tmp_path / "bad-uv.toml"
    bad_config.write_text("this is [[[ not toml\n")
    decoy = tmp_path / "decoy-env"
    r = run_script(
        "import davos, json\np = davos.config.project\np.ensure_env()\n"
        "print(json.loads(p.metadata_file.read_text())['created_with'])\n"
        "print(sorted(x.name for x in p.site_packages_dir.iterdir()))",
        env={
            "UV_CONFIG_FILE": str(bad_config),
            "UV_PYTHON": "3.99",
            "VIRTUAL_ENV": str(decoy),
            "UV_PROJECT_ENVIRONMENT": str(decoy),
            "UV_VENV_SEED": "1",
            "PATH": f"{uv_exe.parent}{os.pathsep}{os.environ.get('PATH', '')}",
        },
        python=plain_venv,
    )
    assert r.returncode == 0, r.stderr
    created_with, listing = r.stdout.strip().splitlines()[-2:]
    assert created_with == "uv"
    assert "pip" not in listing  # UV_VENV_SEED did not seed pip
    assert not decoy.exists()


def test_unusable_davos_home_raises_project_environment_error(tmp_path, run_script):
    """DAVOS_HOME that is a file: listing, pruning and creating raise naming the path."""
    bad = tmp_path / "home-is-a-file"
    bad.write_text("")
    code = (
        "import warnings\n"
        "warnings.simplefilter('ignore')\n"
        "import davos\n"
        "from davos.core.exceptions import ProjectEnvironmentError\n"
        "actions = [\n"
        "    ('all_projects', lambda: davos.all_projects),\n"
        "    ('prune_projects', lambda: davos.prune_projects(yes=True)),\n"
        "    ('ensure_env', lambda: davos.config.project.ensure_env()),\n"
        "]\n"
        "for label, action in actions:\n"
        "    try:\n        action()\n"
        "    except ProjectEnvironmentError as e:\n        print(label, 'raised', repr(str(e)))\n"
        "    else:\n        print(label, 'returned')\n"
    )
    r = run_script(code, env={"DAVOS_HOME": str(bad)})
    assert r.returncode == 0, r.stderr
    lines = r.stdout.strip().splitlines()
    assert [line.split()[:2] for line in lines] == [
        ["all_projects", "raised"],
        ["prune_projects", "raised"],
        ["ensure_env", "raised"],
    ], r.stdout
    for line in lines:
        assert str(bad) in line and "DAVOS_HOME" in line


def test_refresh_site_processes_new_pth_files(fresh_project, tmp_path):
    """After an install adds a `.pth` file, `refresh_site()` makes it take effect; `deactivate()` undoes it."""
    fresh_project.ensure_env()
    fresh_project.activate()
    extra = tmp_path / "extra-dir"
    extra.mkdir()
    module = f"m1_refresh_probe_{uuid4().hex}"
    (extra / f"{module}.py").write_text("VALUE = 7\n")
    (fresh_project.site_packages_dir / "zz_extra.pth").write_text(f"{extra}\n")
    assert str(extra) not in sys.path
    fresh_project.refresh_site()
    assert str(extra) in sys.path
    assert __import__(module).VALUE == 7
    fresh_project.deactivate()
    assert str(extra) not in sys.path
    assert str(fresh_project.site_packages_dir) not in sys.path
    sys.modules.pop(module, None)


def test_config_project_setter_switches_activation(fresh_project):
    """Assigning `config.project` deactivates the old Project and activates the new one."""
    from davos import config

    old = config.project
    sp = str(fresh_project.site_packages_dir)
    try:
        config.project = fresh_project
        # no environment yet: nothing to prepend
        assert sp not in sys.path
        # creating the environment of the active Project prepends it
        fresh_project.ensure_env()
        assert sys.path[0] == sp
        config.project = old
        assert sp not in sys.path
    finally:
        config.project = old


def test_all_projects_lists_project_dirs(fresh_project):
    import davos

    assert fresh_project in davos.all_projects


# ----------------------------------------------------------------------
# fix round 1: concurrency, links, incomplete environments, activation
# ----------------------------------------------------------------------
def _tree(root):
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


def test_concurrent_creation_shares_one_complete_env(tmp_path):
    """Four processes creating the same Project at once all get the same, complete env."""
    import os

    code = (
        "from davos.core.project import Project\n"
        "p = Project('race')\n"
        "t = p.ensure_env()\n"
        "print(p.env_exists(), t.python.is_file(), t.site_packages.is_dir())\n"
    )
    env = {**os.environ, "DAVOS_HOME": str(tmp_path / "home")}
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", code], env=env, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True,
        )
        for _ in range(4)
    ]
    results = [(*proc.communicate(timeout=600), proc.returncode) for proc in procs]
    for out, err, returncode in results:
        assert returncode == 0, err
        assert out.strip().splitlines()[-1] == "True True True", (out, err)
    env_dir = tmp_path / "home" / "projects" / "race" / "env"
    out = subprocess.run(
        [env_dir / "bin" / "python", "-c", "import sys, tqdm; print(sys.prefix)"],
        capture_output=True, text=True,
    )
    assert out.returncode == 0, out.stderr
    assert Path(out.stdout.strip()).resolve() == env_dir.resolve()


def test_symlinked_project_dir_is_never_written_or_deleted(fresh_project, tmp_path):
    """A project directory that is a link out of DAVOS_PROJECT_DIR is refused by every action."""
    from davos.core.project import DAVOS_PROJECT_DIR, Project

    outside = tmp_path / "outside"
    (outside / "env").mkdir(parents=True)
    precious = outside / "env" / "precious.txt"
    precious.write_text("keep")
    before = _tree(outside)
    name = f"m1-link-{uuid4().hex}"
    link = DAVOS_PROJECT_DIR / name
    link.symlink_to(outside, target_is_directory=True)
    try:
        p = Project(name)
        with pytest.raises(ProjectEnvironmentError, match="symbolic link"):
            p.ensure_env()
        with pytest.raises(ProjectEnvironmentError, match="symbolic link"):
            p.remove(yes=True)
        with pytest.raises(ProjectEnvironmentError, match="symbolic link"):
            p.rename(f"{name}-renamed")
        with pytest.raises(ProjectEnvironmentError, match="symbolic link"):
            fresh_project.rename(name)
        with pytest.warns(UserWarning, match="symbolic link"):
            p.activate()
        assert not any(str(outside) in entry for entry in sys.path)
        p.deactivate()
        del p
        assert _tree(outside) == before and precious.read_text() == "keep"
        assert link.is_symlink() and fresh_project.project_dir.is_dir()
    finally:
        link.unlink()


def test_prune_never_deletes_through_a_link(tmp_path, run_script):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "precious.txt").write_text("keep")
    r = run_script(
        "import os, warnings, davos\n"
        "from davos.core.project import DAVOS_PROJECT_DIR\n"
        "link = DAVOS_PROJECT_DIR / '___nonexistent___dir___nb'\n"
        f"os.symlink({str(outside)!r}, link)\n"
        "with warnings.catch_warnings(record=True) as caught:\n"
        "    warnings.simplefilter('always')\n"
        "    davos.prune_projects(yes=True)\n"
        "print(link.is_symlink(), any('Skipping' in str(w.message) for w in caught))\n"
    )
    assert r.stdout.strip() == "True True", r.stderr
    assert (outside / "precious.txt").read_text() == "keep"


def test_missing_parent_pth_is_repaired(fresh_project):
    fresh_project.ensure_env()
    pth = fresh_project.site_packages_dir / "_davos_parent.pth"
    pth.unlink()
    fresh_project.ensure_env()
    assert set(site.getsitepackages()) <= set(pth.read_text().splitlines())


@pytest.mark.parametrize("part", ["python", "site-packages"])
def test_incomplete_env_raises_instead_of_rebuilding(fresh_project, part):
    import shutil

    target = fresh_project.ensure_env()
    own = _own_packages_before_installs(fresh_project)
    get_installer("pip").install(["tabulate==0.9.0"], target, (), live=False)
    if part == "python":
        fresh_project.python.unlink()
    else:
        shutil.rmtree(fresh_project.site_packages_dir)
    assert not fresh_project.env_exists()
    with pytest.raises(ProjectEnvironmentError, match=r"incomplete.*remove\(\)"):
        fresh_project.ensure_env()
    # nothing was rebuilt over it
    if part == "python":
        assert fresh_project.installed_packages == sorted([*own, ("tabulate", "0.9.0")])
        assert not fresh_project.python.exists()
    else:
        assert not fresh_project.site_packages_dir.exists()


def test_unreadable_metadata_raises_instead_of_rebuilding(fresh_project):
    fresh_project.ensure_env()
    fresh_project.metadata_file.write_text("{not json")
    with pytest.raises(ProjectEnvironmentError, match="can't be read"):
        fresh_project.ensure_env()
    assert _is_env_of_kind(fresh_project.env_dir)


def test_remove_failure_keeps_the_project_active(fresh_project):
    """If deleting fails, the Project stays `config.project` and active."""
    from davos import config

    old = config.project
    fresh_project.ensure_env()
    sp = str(fresh_project.site_packages_dir)
    try:
        config.project = fresh_project
        # no read permission: rmtree can't list the directory, deletes nothing
        fresh_project.project_dir.chmod(0o300)
        with pytest.raises(PermissionError):
            fresh_project.remove(yes=True)
        assert sys.path[0] == sp
    finally:
        fresh_project.project_dir.chmod(0o755)
        config.project = old


@pytest.mark.skipif(os.name == "nt", reason="pty is POSIX-only")
@pytest.mark.parametrize("suppress", [False, True])
def test_remove_answered_no_keeps_the_project(tmp_path, suppress):
    """A real `[y/N]` prompt answered "n" deletes nothing, whether or not output is suppressed."""
    code = (
        "import davos\n"
        f"davos.config.suppress_stdout = {suppress}\n"
        "p = davos.Project('keep-me')\n"
        "p.ensure_env()\n"
        "p.remove()\n"
        "print('EXISTS', p.project_dir.is_dir(), p.env_exists())\n"
    )
    out = run_with_pty([sys.executable, "-c", code], "n\n", env={"DAVOS_HOME": str(tmp_path)})
    assert "Remove project 'keep-me'" in out and "[y/N]" in out
    assert "EXISTS True True" in out, out
    assert ("keep-me not removed" in out) is not suppress


def test_setter_same_project_is_a_no_op(fresh_project):
    from davos import config

    old = config.project
    fresh_project.ensure_env()
    sp = str(fresh_project.site_packages_dir)
    marker = f"/m1-marker-{uuid4().hex}"
    try:
        config.project = fresh_project
        sys.path.insert(0, marker)
        config.project = fresh_project
        # not deactivated and re-prepended
        assert sys.path[:2] == [marker, sp]
    finally:
        sys.path.remove(marker)
        config.project = old


def test_setter_activation_error_restores_old_without_chaining(fresh_project):
    """A failing activation re-raises its own error; the old Project is restored quietly."""
    import warnings

    from davos import config
    from davos.core.project import Project

    def mismatch(project):
        project.ensure_env()
        meta = json.loads(project.metadata_file.read_text())
        meta["python_version"] = "3.10.0"
        project.metadata_file.write_text(json.dumps(meta))

    original = config.project
    other = Project(f"m1-{uuid4().hex}")
    try:
        mismatch(fresh_project)
        mismatch(other)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            config.project = other
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            with pytest.raises(RuntimeWarning, match=fresh_project.name) as excinfo:
                config.project = fresh_project
        assert excinfo.value.__context__ is None and excinfo.value.__cause__ is None
        assert config.project is other
    finally:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            config.project = original
        other.deactivate()
        other.remove(yes=True)


def test_project_properties_run_no_subprocess(davos_wheel, conda_exe, conda_target, run_script):
    """`python`, `site_packages_dir`, `kind`, `env_exists()` never start conda/mamba (conda Python)."""
    py = conda_target("conda").python
    _pip_install(davos_wheel, py)
    r = run_script(
        "import sys\n"
        "import davos\n"
        "from davos.core.project import Project\n"
        "events = []\n"
        "sys.addaudithook(lambda e, a: events.append(e) if e.startswith(('subprocess', 'os.posix_spawn', 'os.exec')) else None)\n"
        "p = Project('cheap')\n"
        "_ = (p.python, p.site_packages_dir, p.kind, p.env_exists())\n"
        "print(events)\n",
        python=py,
        env={"CONDA_EXE": str(conda_exe)},
    )
    assert r.stdout.strip() == "[]", r.stderr


def test_projects_own_python_keeps_the_parent_link(run_script):
    """A script run by its Project's own Python activates that Project: its parent link must stay."""
    r = run_script("import davos\np = davos.config.project\np.ensure_env()\n"
                   "print(p.python, p.site_packages_dir, p.metadata_file)")
    assert r.returncode == 0, r.stderr
    project_python, site_packages, metadata_file = r.stdout.split()[-3:]
    link = Path(site_packages, "_davos_parent.pth")
    before = link.read_text()
    assert set(site.getsitepackages()) <= set(before.splitlines())
    # an editable davos isn't importable through the link (its .pth isn't processed there)
    r = run_script("import davos\np = davos.config.project\nprint(p.python)",
                   python=project_python, env={"PYTHONPATH": str(REPO)})
    assert r.returncode == 0, r.stderr
    assert r.stdout.split()[-1] == project_python  # the same Project
    assert link.read_text() == before
    assert json.loads(Path(metadata_file).read_text())["parent_executable"] == sys.executable


def test_projects_own_python_does_not_link_the_project_to_itself(run_script):
    """A missing parent link can't be restored by the Project's own Python (it would list the Project): refused."""
    r = run_script("import davos\np = davos.config.project\np.ensure_env()\n"
                   "print(p.python, p.site_packages_dir)")
    assert r.returncode == 0, r.stderr
    project_python, site_packages = r.stdout.split()[-2:]
    link = Path(site_packages, "_davos_parent.pth")
    link.unlink()
    # davos and its requirements from the parent, which the Project no longer sees
    pythonpath = os.pathsep.join([str(REPO), *site.getsitepackages()])
    r = run_script("import davos\nfrom davos.core.exceptions import ProjectEnvironmentError\n"
                   "try:\n    davos.config.project.ensure_env()\n"
                   "except ProjectEnvironmentError as e:\n    print('REFUSED', str(e).replace(chr(10), ' '))",
                   python=project_python, env={"PYTHONPATH": pythonpath})
    assert r.returncode == 0, r.stderr
    assert f"REFUSED {link} is missing, and davos is running in the Project's own Python" in r.stdout, r.stdout
    assert f"Run davos once from that environment ({sys.executable}) to restore it." in r.stdout
    assert not link.exists()


def test_messages_for_a_notebook_that_does_not_exist(run_script, tmp_path):  # R28-M5
    nb = tmp_path / "gone.ipynb"
    r = run_script(f"""
import davos
from davos.core.project import AbstractProject
for project in ({str(nb)!r}, AbstractProject({str(nb)!r})):
    try:
        davos.project = project
    except davos.core.exceptions.ProjectNotebookNotFoundError as e:
        print(e)
""")
    assert r.stdout == (
        "To use a project associated with a specific notebook, the specified path must point to an existing Jupyter "
        f"notebook ('.ipynb') file. {str(nb)!r} could not be found.\n"
        f"The notebook associated with this Project does not exist: {str(nb)!r}. If the notebook has been moved or "
        "renamed, you can point the Project to its new location with:\n\t`<project>.rename('<new_notebook_path>')`\n"
        "or remove the project fully with:\n\t`<project>.remove()`\n"), r.stdout + r.stderr


# ----------------------------------------------------------------------
# Task 10 (D1): Project folder names `<stem <= 40>-<16 hex of sha256(name)>`
# for notebook/script paths, the full name in davos-project.json
# ----------------------------------------------------------------------
# 16 directories of 12 characters: the old folder name (the whole path,
# `/` -> `___`) is over the 255-byte file-name limit
LONG_PARTS = [f"d{i:02d}_abcdefgh" for i in range(16)]
HASHED_DIRNAME = re.compile(r"[A-Za-z0-9._-]{1,40}-[0-9a-f]{16}")


def _pip_install(wheel: Path, python: Path | str) -> None:
    """pip-install `wheel` into `python`'s environment."""
    run_installer([sys.executable, "-m", "pip", "--python", str(python), "install", str(wheel)])


def _kernel_env(**extra: str) -> dict[str, str]:
    """The test process's environment without IDE markers, plus `extra`."""
    env = {k: v for k, v in os.environ.items() if k not in IDE_ENV_VARS}
    return {**env, **extra}


def _report_code() -> str:
    """Source printing (as the last line, JSON) the active Project's name, folder, metadata name and kind."""
    return (
        "import json as _json\n"
        "_p = davos.config.project\n"
        "print(_json.dumps({'name': _p.name, 'dir': _p.project_dir.name, 'env': str(_p.env_dir),\n"
        "                   'meta': _json.loads(_p.metadata_file.read_text()),\n"
        "                   'packages': _p.installed_packages}))\n"
    )


def _check_hashed_project(report: dict, nb: Path) -> None:
    assert report["name"] == str(nb)
    assert report["dir"] == project_dirname(str(nb)) == f"nb-{hashlib.sha256(str(nb).encode()).hexdigest()[:16]}"
    assert len(os.fsencode(report["dir"])) <= 60
    assert report["meta"]["name"] == str(nb)
    assert ["termcolor", "2.4.0"] in report["packages"], report["packages"]


def test_long_notebook_path_project_installs(tmp_path):
    """D1 regression: a notebook whose old folder name is over NAME_MAX gets a Project and installs into it.

    The kernel is told its notebook (JPY_SESSION_NAME, as jupyter_server sets
    it); the notebook file exists, so it is the default Project (F11).
    """
    nb = make_notebook(tmp_path.joinpath(*LONG_PARTS, "nb.ipynb"))
    assert len(os.fsencode(_filepath_to_safename(str(nb)))) > 255
    env = _kernel_env(DAVOS_HOME=str(tmp_path / "home"), JPY_SESSION_NAME=str(nb))
    out = run_in_kernel(
        ["import davos", "smuggle termcolor    # pip: termcolor==2.4.0\nprint(termcolor.__file__)", _report_code()],
        env,
        timeout=600,
    )
    report = json.loads(out.strip().splitlines()[-1])
    _check_hashed_project(report, nb)
    assert out.strip().splitlines()[-2].startswith(report["env"])
    assert sorted(p.name for p in (tmp_path / "home" / "projects").iterdir()) == [report["dir"]]


def test_conda_project_long_notebook_path(conda_exe, conda_parent, run_script, tmp_path):
    """The same notebook path with a conda Project: its prefix is short enough for conda (F11: conda parent)."""
    py = conda_parent("six=1.16.0")
    nb = make_notebook(tmp_path.joinpath(*LONG_PARTS, "nb.ipynb"))
    r = run_script(
        f"import davos\ndavos.project = {str(nb)!r}\n"
        "m = davos.smuggle('termcolor', 'pip: termcolor==2.4.0')\nprint(m.__file__)\n" + _report_code(),
        python=py,
        env={"CONDA_EXE": str(conda_exe), "DAVOS_HOME": str(tmp_path / "home")},
    )
    assert r.returncode == 0, r.stderr
    lines = r.stdout.strip().splitlines()
    report = json.loads(lines[-1])
    _check_hashed_project(report, nb)
    assert report["meta"]["kind"] == "conda"
    assert lines[-2].startswith(report["env"])
    assert len(os.fsencode(report["env"])) <= 255


def test_project_dirname_stable_and_distinct():
    a, b = "/x/one/nb.ipynb", "/x/two/nb.ipynb"
    assert project_dirname(a) == project_dirname(a) != project_dirname(b)
    assert project_dirname("davos-fallback") == "davos-fallback"
    assert project_dirname("my project") == "my project"   # F12: simple names stay unhashed (D1)
    digest = hashlib.sha256(a.encode()).hexdigest()[:16]
    assert project_dirname(a) == f"nb-{digest}"
    # `.py` is kept; other characters than [A-Za-z0-9._-] become `_`; the stem is cut to 40
    assert project_dirname("/a/b/run.py") == f"run.py-{hashlib.sha256(b'/a/b/run.py').hexdigest()[:16]}"
    assert project_dirname("/a/my notebooks/Übung 1.ipynb").startswith("_bung_1-")
    long_name = f"/a/{'x' * 100}.ipynb"
    assert project_dirname(long_name) == f"{'x' * 40}-{hashlib.sha256(long_name.encode()).hexdigest()[:16]}"
    # a Colab notebook's name (no directory) is a notebook name too
    assert HASHED_DIRNAME.fullmatch(project_dirname("Untitled0.ipynb"))
    for name in (a, b, "/a/b/run.py", long_name, "/a/my notebooks/Übung 1.ipynb"):
        assert HASHED_DIRNAME.fullmatch(project_dirname(name)), name


def test_legacy_project_folder_is_listed_and_removable(tmp_path, run_script):
    """A folder named the old way (`___x___nb`) without a "name" is listed as `/x/nb.ipynb`; remove works."""
    home = tmp_path / "home"
    legacy = home / "projects" / "___x___nb"
    legacy.mkdir(parents=True)
    # M1's metadata (no "name"); no environment
    (legacy / "davos-project.json").write_text(json.dumps({"davos_version": "0.3.0.dev0", "kind": "venv"}))
    r = run_script(
        "import davos, json\n"
        "print(json.dumps([(type(p).__name__, p.name, p.project_dir.name) for p in davos.all_projects]))\n"
        "p = davos.get_project('/x/nb.ipynb')\n"
        "print(type(p).__name__, p.project_dir.name)\n"
        "p.remove(yes=True)\n"
        "print(p.project_dir.exists())\n",
        env={"DAVOS_HOME": str(home)},
    )
    assert r.returncode == 0, r.stderr
    listing, got, exists = r.stdout.strip().splitlines()[-3:]
    # (the script's own Project is listed too)
    listed = [entry for entry in json.loads(listing) if entry[2] != project_dirname(str(tmp_path / "script.py"))]
    assert listed == [["AbstractProject", "/x/nb.ipynb", "___x___nb"]]
    assert got == "AbstractProject ___x___nb"
    assert exists == "False"
    assert not legacy.exists()


@pytest.mark.parametrize("kind", ["simple-name", "notebook"])
def test_davos_02_folder_with_packages_gets_one_notice(tmp_path, run_script, kind):
    """F6: a davos 0.2 Project folder (packages in `lib/pythonX.Y/site-packages`, no metadata) is used with one notice.

    davos 0.2 installed with `pip install --user` and `PYTHONUSERBASE` set to
    the Project folder; `pip install --prefix <folder>` gives the same
    `lib/pythonX.Y/site-packages` layout here (a venv refuses `--user`). 0.2
    named a simple Project's folder for its name and a notebook's for its
    whole path (`___` for `/`). The first `smuggle` creates `env/` beside
    `lib/` and says once that `lib/` is not used; `lib/` stays.
    """
    home = tmp_path / "home"
    if kind == "simple-name":
        name = "old-project"
        folder = home / "projects" / name
    else:
        name = str(make_notebook(tmp_path / "work" / "old.ipynb"))
        folder = home / "projects" / _filepath_to_safename(name)
    subprocess.run(
        [sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "--no-deps",
         "--ignore-installed", "--prefix", str(folder), "termcolor==2.3.0"],
        check=True, capture_output=True, text=True,
    )
    site_packages = folder / "lib" / f"python{sys.version_info[0]}.{sys.version_info[1]}" / "site-packages"
    assert sorted(p.name for p in site_packages.glob("termcolor*")), sorted(folder.rglob("*"))
    code = (
        f"import davos\ndavos.project = {name!r}\n"
        "m = davos.smuggle('termcolor', 'pip: termcolor==2.4.0')\nprint('FILE', m.__file__)\n"
    )
    runs = [run_script(code, env={"DAVOS_HOME": str(home)}) for _ in range(2)]
    for r in runs:
        assert r.returncode == 0, r.stderr
        assert f"FILE {folder / 'env'}" in r.stdout, r.stdout
    notices = [[line for line in r.stdout.splitlines() if line.startswith("davos: ")] for r in runs]
    assert notices == [[
        f"davos: Project {name!r} has packages installed by davos 0.2 in {folder / 'lib'}, which this version "
        f"doesn't use (it installs into {folder / 'env'}); delete {folder / 'lib'} to free its space once no "
        "davos 0.2 uses this Project."
    ], []], notices
    assert sorted(p.name for p in site_packages.glob("termcolor*"))


def test_legacy_folder_keeps_serving_its_notebook(tmp_path, run_script):
    """A real Project folder in the old layout (M1: `<path with ___>`, metadata without "name") stays in use.

    The environment is made by davos (a Project named "seed" with termcolor
    2.3.0 installed); the folder is then given its notebook's old-style name
    and the "name" removed from its metadata, which is the M1 layout. davos
    keeps using it in place (no new folder beside it), lists, gets, prunes
    and renames it; renaming moves it to the new-style folder.
    """
    home = tmp_path / "home"
    projects = home / "projects"
    nb = make_notebook(tmp_path / "work" / "old.ipynb")
    legacy_name = _filepath_to_safename(str(nb))
    r = run_script(
        "import json, os, davos\n"
        "davos.project = 'seed'\n"
        "davos.smuggle('termcolor', 'pip: termcolor==2.3.0')\n"
        "p = davos.config.project\n"
        "meta = json.loads(p.metadata_file.read_text())\n"
        "assert meta.pop('name') == 'seed', meta\n"
        "p.metadata_file.write_text(json.dumps(meta))\n"
        f"os.rename(p.project_dir, p.project_dir.with_name({legacy_name!r}))\n",
        env={"DAVOS_HOME": str(home)},
    )
    assert r.returncode == 0, r.stderr
    assert sorted(p.name for p in projects.iterdir()) == [legacy_name]

    # the notebook's Project is the legacy folder: termcolor 2.3.0 is already there
    r = run_script(
        f"import davos\ndavos.project = {str(nb)!r}\n"
        "m = davos.smuggle('termcolor', 'pip: termcolor==2.3.0')\nprint(m.__file__)\n"
        "print([(p.name, p.project_dir.name) for p in davos.all_projects])\n"
        f"print(davos.get_project({str(nb)!r}).project_dir.name)\n" + _report_code(),
        env={"DAVOS_HOME": str(home)},
    )
    assert r.returncode == 0, r.stderr
    lines = r.stdout.strip().splitlines()
    report = json.loads(lines[-1])
    assert report["dir"] == lines[-2] == legacy_name
    assert lines[-4].startswith(report["env"])
    assert (str(nb), legacy_name) in ast.literal_eval(lines[-3])
    assert "name" not in report["meta"]  # davos does not rewrite the old folder
    assert ["termcolor", "2.3.0"] in report["packages"]
    assert "Successfully installed" not in r.stdout
    # nothing was created beside it (the script's own, unused Project is gone at exit)
    assert sorted(p.name for p in projects.iterdir()) == [legacy_name]

    # prune keeps it while the notebook exists; renaming moves it to the new-style folder and back
    moved = tmp_path / "work" / "moved.ipynb"
    r = run_script(
        "import json, davos\n"
        "davos.prune_projects(yes=True)\n"
        f"p = davos.get_project({str(nb)!r})\n"
        "print(p.project_dir.is_dir())\n"
        f"p.rename({str(moved)!r})\n"
        "print(type(p).__name__, p.name, p.project_dir.name, json.loads(p.metadata_file.read_text())['name'])\n"
        "print(p.installed_packages)\n"
        f"p.rename({str(nb)!r})\n"
        "print(p.name, p.project_dir.name, json.loads(p.metadata_file.read_text())['name'])\n"
        "print(p.installed_packages)\n",
        env={"DAVOS_HOME": str(home)},
    )
    assert r.returncode == 0, r.stderr
    kept, after_move, packages_moved, after_back, packages_back = r.stdout.strip().splitlines()[-5:]
    assert kept == "True"
    assert after_move == f"AbstractProject {moved} {project_dirname(str(moved))} {moved}"
    assert after_back == f"{nb} {project_dirname(str(nb))} {nb}"
    assert "('termcolor', '2.3.0')" in packages_moved and "('termcolor', '2.3.0')" in packages_back
    assert sorted(p.name for p in projects.iterdir()) == [project_dirname(str(nb))]

    # once the notebook is gone, prune removes its Project
    nb.unlink()
    r = run_script("import davos\ndavos.prune_projects(yes=True)\n", env={"DAVOS_HOME": str(home)})
    assert r.returncode == 0, r.stderr
    assert list(projects.iterdir()) == []


def test_rename_round_trips_update_folder_and_name(fresh_project, tmp_path):
    """simple -> notebook path -> other path -> simple: folder and metadata "name" follow; packages stay."""
    from davos.core.project import DAVOS_PROJECT_DIR, ConcreteProject, get_project

    target = fresh_project.ensure_env()
    get_installer("pip").install(["tabulate==0.9.0"], target, (), live=False)
    simple = fresh_project.name
    nb1 = make_notebook(tmp_path / "one" / "nb.ipynb")
    nb2 = make_notebook(tmp_path / "two" / "nb.ipynb")
    for new_name in (str(nb1), str(nb2), simple):
        old_dir = fresh_project.project_dir
        fresh_project.rename(new_name)
        assert isinstance(fresh_project, ConcreteProject)
        assert fresh_project.name == new_name
        assert fresh_project.project_dir == DAVOS_PROJECT_DIR / project_dirname(new_name)
        assert fresh_project.safe_name == project_dirname(new_name)
        assert not old_dir.exists()
        assert json.loads(fresh_project.metadata_file.read_text())["name"] == new_name
        assert ("tabulate", "0.9.0") in fresh_project.installed_packages
        assert get_project(new_name) == fresh_project
    assert get_project(str(nb1)) is None and get_project(str(nb2)) is None


def test_hashed_folder_of_another_name_is_an_error(tmp_path):
    """Two names never share a folder: a folder whose metadata holds another name that maps to it is refused."""
    from davos.core.project import DAVOS_PROJECT_DIR, Project

    nb = make_notebook(tmp_path / "nb.ipynb")
    folder = DAVOS_PROJECT_DIR / project_dirname(str(nb))
    owner = Project(str(nb))
    assert json.loads(owner.metadata_file.read_text()) == {"name": str(nb)}
    try:
        # a simple name spelled like the notebook's folder name
        with pytest.raises(DavosProjectError, match=re.escape(str(nb))):
            Project(folder.name)
        # the notebook's folder holding another notebook's name (as a sha256 collision would)
        other = str(tmp_path / "other.ipynb")
        owner.metadata_file.write_text(json.dumps({"name": other}))
        with pytest.raises(DavosProjectError, match=re.escape(other)):
            Project(str(nb))
    finally:
        owner.remove(yes=True)
    assert not folder.exists()


@pytest.mark.parametrize("name", ["x" * 256, "a\0b"])
def test_simple_name_that_is_no_folder_name_is_a_clear_error(name):
    from davos.core.project import DAVOS_PROJECT_DIR, Project

    before = sorted(DAVOS_PROJECT_DIR.iterdir())
    with pytest.raises(DavosProjectError, match="Invalid project name"):
        Project(name)
    assert sorted(DAVOS_PROJECT_DIR.iterdir()) == before


@pytest.mark.parametrize(
    "parts",
    [("y" * 300 + ".ipynb",), ("y" * 300 + ".py",), ("y" * 300, "nb.ipynb"), ("y" * 300, "script.py")],
    ids=["notebook-file-name", "script-file-name", "notebook-folder-name", "script-folder-name"],
)
@pytest.mark.parametrize("relative", [False, True], ids=["absolute", "relative"])
def test_path_name_with_a_part_too_long_for_the_file_system_is_a_clear_error(parts, relative, tmp_path, monkeypatch):
    """F4: a notebook/script path with a part over NAME_MAX can't exist; it is a DavosProjectError, not a raw OSError."""
    from davos.core.project import DAVOS_PROJECT_DIR, Project, get_project

    monkeypatch.chdir(tmp_path)
    name = os.path.join(*parts) if relative else str(tmp_path.joinpath(*parts))
    before = sorted(DAVOS_PROJECT_DIR.iterdir())
    for make in (Project, get_project, lambda n: get_project(n, create=True)):
        with pytest.raises(DavosProjectError, match=r"Invalid project name: .*Can't check") as info:
            make(name)
        assert isinstance(info.value.__cause__, OSError), info.value.__cause__
    assert sorted(DAVOS_PROJECT_DIR.iterdir()) == before


def test_listing_survives_a_folder_whose_name_is_no_possible_path(tmp_path, run_script):
    """F4: a folder whose metadata names a path no file can have (hand-written) is listed, not an OSError."""
    home = tmp_path / "home"
    name = str(tmp_path / ("y" * 300 + ".ipynb"))
    folder = home / "projects" / project_dirname(name)
    folder.mkdir(parents=True)
    (folder / METADATA_FILENAME).write_text(json.dumps({"name": name}))
    r = run_script(
        "import davos\nprint([(p.name, type(p).__name__) for p in davos.all_projects])\n",
        env={"DAVOS_HOME": str(home)},
    )
    assert r.returncode == 0, r.stderr
    assert (name, "AbstractProject") in ast.literal_eval(r.stdout.strip().splitlines()[-1])


def test_unused_hashed_folder_is_listed_by_name_and_removed_at_exit(tmp_path, run_script):
    """A new notebook Project's folder holds only its name until it is used; it is listed by that name, then removed."""
    nb = make_notebook(tmp_path / "unused nb.ipynb")
    home = tmp_path / "home"
    r = run_script(
        "import json, davos\n"
        f"p = davos.Project({str(nb)!r})\n"
        "print(sorted(x.name for x in p.project_dir.iterdir()), json.loads(p.metadata_file.read_text()))\n"
        "print([q.name for q in davos.all_projects])\n",
        env={"DAVOS_HOME": str(home)},
    )
    assert r.returncode == 0, r.stderr
    contents, listing = r.stdout.strip().splitlines()[-2:]
    assert contents == f"['davos-project.json'] {{'name': {str(nb)!r}}}"
    assert str(nb) in listing
    # the script's own Project and the notebook's are both unused: removed at exit
    assert list((home / "projects").iterdir()) == []


# ----------------------------------------------------------------------
# Task 10 fix round 1: spellings, legacy + new folders, races, rollback
# ----------------------------------------------------------------------
def _ignores_case(directory: Path) -> bool:
    """Whether the file system of `directory` opens `x` under the name `X` (APFS/HFS+ default)."""
    probe = directory / f"case-probe-{uuid4().hex}"
    probe.write_text("")
    try:
        return Path(str(probe).upper().replace(str(directory).upper(), str(directory))).exists()
    finally:
        probe.unlink()


def test_case_variant_names_never_share_a_folder(fresh_project, tmp_path):
    """Names a case-insensitive file system can't tell apart never share an environment.

    "M1Case-<id>" and "m1case-<id>" open one directory on macOS's default
    file system: the second is refused, naming both; a simple name spelled
    like a hashed folder in other case is refused too. A Project can still
    change the case of its own name. On a case-sensitive file system the
    names get two directories.
    """
    from davos.core.project import DAVOS_PROJECT_DIR, Project

    target = fresh_project.ensure_env()
    get_installer("pip").install(["tabulate==0.9.0"], target, (), live=False)
    upper = fresh_project.name.replace("m1-", "M1Case-")
    fresh_project.rename(upper)
    lower = upper.lower()
    nb = make_notebook(tmp_path / "nb.ipynb")
    owner = Project(str(nb))
    if _ignores_case(DAVOS_PROJECT_DIR):
        with pytest.raises(DavosProjectError, match=rf"Project '{lower}' would use the directory .*{upper}.* of Project '{upper}'"):
            Project(lower)
        with pytest.raises(DavosProjectError, match=re.escape(str(nb))):
            Project(owner.safe_name.upper())
        assert lower not in os.listdir(DAVOS_PROJECT_DIR)
        # its own Project may change the case of its name: the directory is renamed in place
        fresh_project.rename(lower)
        assert fresh_project.project_dir.name == lower
        assert lower in os.listdir(DAVOS_PROJECT_DIR) and upper not in os.listdir(DAVOS_PROJECT_DIR)
        assert json.loads(fresh_project.metadata_file.read_text())["name"] == lower
        assert ("tabulate", "0.9.0") in fresh_project.installed_packages
    else:
        other = Project(lower)
        try:
            assert {upper, lower} <= set(os.listdir(DAVOS_PROJECT_DIR))
            assert other.installed_packages == []
        finally:
            other.remove(yes=True)
    owner.remove(yes=True)


def test_one_project_per_file_however_its_path_is_spelled(tmp_path):
    """A notebook path is read as its on-disk spelling, so one file gets one Project.

    On macOS (case- and normalization-insensitive) `Dir/Übung.ipynb` (NFC)
    is also opened as `dir/Übung.ipynb` (NFD) and `DIR/...`: all are one
    Project, named and hashed by the spelling stored on disk. On a file
    system that tells the names apart, they are different files and stay
    different Projects. A path that doesn't exist is kept as given.
    """
    from davos.core.project import ConcreteProject, Project

    nfc, nfd = unicodedata.normalize("NFC", "Übung.ipynb"), unicodedata.normalize("NFD", "Übung.ipynb")
    assert nfc != nfd
    stored = make_notebook(tmp_path / "Dir" / nfc)
    variants = [tmp_path / "Dir" / nfd, tmp_path / "dir" / nfc, tmp_path / "DIR" / nfd]
    if all(v.exists() for v in variants):
        for variant in variants:
            p = Project(str(variant))
            assert isinstance(p, ConcreteProject)
            assert p.name == str(stored), (variant, p.name)
            assert p.project_dir.name == project_dirname(str(stored))
    else:
        for variant in variants:
            make_notebook(variant)
        projects = [Project(str(v)) for v in [stored, *variants]]
        assert [p.name for p in projects] == [str(v) for v in [stored, *variants]]
        assert len({p.project_dir for p in projects}) == 4
    missing = str(tmp_path / "dir" / "Missing.ipynb")
    assert Project(missing).name == missing


def test_legacy_and_new_folder_for_one_notebook(tmp_path, run_script):
    """0.3 -> 0.2 -> 0.3: a notebook has a new-style folder and then an old-style one.

    The old-style (legacy) folder is used; the new-style one is skipped in
    the listing with a warning naming it; prune deletes neither.
    """
    home = tmp_path / "home"
    projects = home / "projects"
    nb = make_notebook(tmp_path / "work" / "both.ipynb")
    legacy_name, hashed_name = _filepath_to_safename(str(nb)), project_dirname(str(nb))
    r = run_script(
        "import json, os, davos\n"
        f"davos.project = {str(nb)!r}\n"
        "davos.smuggle('termcolor', 'pip: termcolor==2.4.0')\n",
        env={"DAVOS_HOME": str(home)},
    )
    assert r.returncode == 0, r.stderr
    r = run_script(
        "import json, os, davos\n"
        "davos.project = 'seed'\n"
        "davos.smuggle('termcolor', 'pip: termcolor==2.3.0')\n"
        "p = davos.config.project\n"
        "meta = json.loads(p.metadata_file.read_text())\n"
        "del meta['name']\n"
        "p.metadata_file.write_text(json.dumps(meta))\n"
        f"os.rename(p.project_dir, p.project_dir.with_name({legacy_name!r}))\n",
        env={"DAVOS_HOME": str(home)},
    )
    assert r.returncode == 0, r.stderr
    assert sorted(p.name for p in projects.iterdir()) == sorted([legacy_name, hashed_name])
    r = run_script(
        "import json, warnings, davos\n"
        "with warnings.catch_warnings(record=True) as caught:\n"
        "    warnings.simplefilter('always')\n"
        "    listing = [(p.name, p.project_dir.name) for p in davos.all_projects]\n"
        "    davos.prune_projects(yes=True)\n"
        f"used = davos.get_project({str(nb)!r})\n"
        "print(json.dumps({'listing': listing, 'used': used.project_dir.name, 'packages': used.installed_packages,\n"
        "                  'warnings': [str(w.message) for w in caught]}))\n",
        env={"DAVOS_HOME": str(home)},
    )
    assert r.returncode == 0, r.stderr
    report = json.loads(r.stdout.strip().splitlines()[-1])
    assert [str(nb), legacy_name] in report["listing"]
    assert report["used"] == legacy_name
    assert ["termcolor", "2.3.0"] in report["packages"]
    assert any(w.startswith(f"Skipping {projects / hashed_name}") for w in report["warnings"]), report["warnings"]
    assert sorted(p.name for p in projects.iterdir()) == sorted([legacy_name, hashed_name])
    assert list((projects / hashed_name / "env").rglob("termcolor-2.4.0.dist-info"))


def test_name_metadata_never_replaces_existing_metadata(fresh_project, tmp_path):
    """Name-only metadata is created exclusively: existing (e.g. complete) metadata is never replaced."""
    from davos.core.project import Project, _create_name_metadata

    fresh_project.ensure_env()
    full = fresh_project.metadata_file.read_text()
    with pytest.raises(FileExistsError):
        _create_name_metadata(fresh_project.metadata_file, "someone else")
    assert fresh_project.metadata_file.read_text() == full
    assert sorted(p.name for p in fresh_project.project_dir.iterdir()) == [
        ".davos-project.lock", "davos-project.json", "env"
    ]
    nb = make_notebook(tmp_path / "nb.ipynb")
    p = Project(str(nb))
    assert json.loads(p.metadata_file.read_text()) == {"name": str(nb)}
    p.metadata_file.write_text(full.replace(f'"name": "{fresh_project.name}"', f'"name": "{nb}"'))
    p._claim_dir()  # noqa: SLF001 (the folder exists with metadata: left alone)
    assert json.loads(p.metadata_file.read_text())["kind"] == KIND
    p.metadata_file.unlink()


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="POSIX permissions, not root")
def test_rename_rolls_back_when_the_name_cant_be_written(fresh_project):
    """A real failure after the move (the folder is read-only): the folder moves back, the Project stays active."""
    from davos import config
    from davos.core.project import DAVOS_PROJECT_DIR

    old = config.project
    target = fresh_project.ensure_env()
    get_installer("pip").install(["tabulate==0.9.0"], target, (), live=False)
    name, folder, sp = fresh_project.name, fresh_project.project_dir, str(fresh_project.site_packages_dir)
    try:
        config.project = fresh_project
        folder.chmod(0o555)
        with pytest.raises(PermissionError):
            fresh_project.rename(f"{name}-renamed")
        assert fresh_project.name == name and fresh_project.project_dir == folder and folder.is_dir()
        assert not (DAVOS_PROJECT_DIR / f"{name}-renamed").exists()
        assert json.loads(fresh_project.metadata_file.read_text())["name"] == name
        assert sys.path[0] == sp
        # the move itself fails (the projects directory is read-only): also rolled back
        folder.chmod(0o755)
        DAVOS_PROJECT_DIR.chmod(0o555)
        with pytest.raises(PermissionError):
            fresh_project.rename(f"{name}-renamed")
        assert fresh_project.project_dir == folder and folder.is_dir() and sys.path[0] == sp
        assert ("tabulate", "0.9.0") in fresh_project.installed_packages
    finally:
        DAVOS_PROJECT_DIR.chmod(0o755)
        folder.chmod(0o755)
        config.project = old


def test_removing_the_current_notebook_project_keeps_its_name(tmp_path):
    """`remove()` of the active notebook Project leaves its folder with only its name, so it is still listed."""
    import davos
    from davos import config
    from davos.core.project import Project

    nb = make_notebook(tmp_path / "current.ipynb")
    old = config.project
    p = Project(str(nb))
    try:
        config.project = p
        p.ensure_env()
        p.remove(yes=True)
        assert sorted(x.name for x in p.project_dir.iterdir()) == ["davos-project.json"]
        assert json.loads(p.metadata_file.read_text()) == {"name": str(nb)}
        assert p in davos.all_projects
        # the listing's other object for this Project leaves its directory alone
        assert p.project_dir.is_dir()
    finally:
        config.project = old
        if p.project_dir.exists():
            p.remove(yes=True)


# ----------------------------------------------------------------------
# Final review 19: davos run by a Project's own Python (F3), failed or
# interrupted creations and concurrent removal (F4), paths with ':' (F5)
# ----------------------------------------------------------------------
_REFUSALS = """
import os, sys, warnings, davos
from davos.core.exceptions import DavosProjectError, ProjectEnvironmentError

name = os.environ['TEST_PROJECT']
p = davos.get_project(name)
before = sorted(os.listdir(p.project_dir))
for call in (
    lambda: p.remove(yes=True),
    lambda: p.remove(),  # (stdin is closed: asking first would fail)
    lambda: p.rename('renamed'),
):
    try:
        call()
    except ProjectEnvironmentError as e:
        print('REFUSED', e)
with warnings.catch_warnings(record=True) as caught:
    warnings.simplefilter('always')
    davos.prune_projects(yes=True)
print('PRUNE', [str(w.message) for w in caught])
print('KEPT', sorted(os.listdir(p.project_dir)) == before, os.path.exists(sys.prefix), os.path.exists(sys.base_prefix))
print('NAME', p.name == name, davos.get_project('renamed'))
"""


def _assert_refused(r, python, parent):
    assert r.returncode == 0, r.stdout + r.stderr
    refused = [line for line in r.stdout.splitlines() if line.startswith("REFUSED")]
    assert len(refused) == 3, r.stdout
    assert [re.search(r"never (\w+)", line)[1] for line in refused] == ["removes", "removes", "moves"], refused
    for line in refused:
        assert f"({python})" in line and f"davos run by another Python (e.g., {parent})." in line, line
    prune = next(line for line in r.stdout.splitlines() if line.startswith("PRUNE"))
    assert "Skipping" in prune and "davos is running in the environment of Project" in prune, prune
    assert "KEPT True True True" in r.stdout and "NAME True None" in r.stdout, r.stdout


@pytest.mark.parametrize("linked_home", [False, True])
def test_own_python_never_deletes_or_moves_its_environment(run_script, tmp_path, linked_home):  # F3
    """davos run by a Project's own Python refuses `remove()` and `rename()`, before it asks, and `prune_projects()`
    skips the Project (whose notebook is gone) with a warning; another Python can remove it."""
    nb = make_notebook(tmp_path / "gone.ipynb")
    r = run_script(f"import davos\np = davos.Project({str(nb)!r})\np.ensure_env()\nprint(p.python)")
    assert r.returncode == 0, r.stderr
    project_python = r.stdout.split()[-1]
    nb.unlink()
    home = tmp_path / "davos-home"
    if linked_home:
        (tmp_path / "link").symlink_to(home, target_is_directory=True)
        home = tmp_path / "link"
    env = {"PYTHONPATH": str(REPO), "TEST_PROJECT": str(nb), "DAVOS_HOME": str(home)}
    r = run_script(_REFUSALS, python=project_python, env=env)
    _assert_refused(r, project_python, sys.executable)
    r = run_script("import os, davos\ndavos.prune_projects(yes=True)\n"
                   "print(davos.get_project(os.environ['TEST_PROJECT']))", env=env)
    assert r.returncode == 0 and r.stdout.strip() == "None", r.stdout + r.stderr
    assert not Path(project_python).exists()


def test_venv_made_from_a_conda_project_keeps_that_project(davos_wheel, conda_exe, conda_target, run_script, tmp_path):  # F3
    """The same for a conda Project's Python, and for a venv made with it (its `sys.base_prefix` is the Project)."""
    parent = conda_target("conda").python
    _pip_install(davos_wheel, parent)
    nb = make_notebook(tmp_path / "gone.ipynb")
    r = run_script(f"import davos\np = davos.Project({str(nb)!r})\np.ensure_env()\nprint(p.kind, p.python)",
                   python=parent, env={"CONDA_EXE": str(conda_exe)})
    assert r.returncode == 0, r.stderr
    kind, project_python = r.stdout.split()[-2:]
    assert kind == "conda"
    nb.unlink()
    venv = tmp_path / "venv"
    subprocess.run([project_python, "-m", "venv", "--without-pip", str(venv)], check=True)
    pythonpath = os.pathsep.join([str(REPO), *(
        subprocess.run([str(parent), "-c", "import site; print(*site.getsitepackages(), sep=chr(10))"],
                       capture_output=True, text=True, check=True).stdout.split("\n")[:-1])])
    for python in (project_python, str(venv / "bin" / "python")):
        r = run_script(_REFUSALS, python=python, env={"PYTHONPATH": pythonpath, "TEST_PROJECT": str(nb)})
        _assert_refused(r, python, parent)


def _uv_wrapper(folder: Path, uv_exe: Path, venv_lines: str) -> str:
    """A PATH whose `uv` is the real one, except that `uv venv` (`"$REAL" "$@"`) runs as `venv_lines` say."""
    folder.mkdir()
    wrapper = folder / "uv"
    wrapper.write_text(f'#!/bin/sh\nREAL={str(uv_exe)!r}\nif [ "$1" = venv ]; then\n{venv_lines}\nfi\nexec "$REAL" "$@"\n')
    wrapper.chmod(0o755)
    return f"{folder}{os.pathsep}{os.environ.get('PATH', '')}"


def test_failed_creation_leaves_no_used_folder(uv_exe, plain_venv, run_script, tmp_path):  # F4
    """After `uv venv` really failed, the Project's folder holds its lock file and name only: it doesn't block
    `rename()`, `prune_projects()` removes it, and so does the end of the session."""
    env = {"PATH": f"{uv_exe.parent}{os.pathsep}{os.environ.get('PATH', '')}", "UV_LINK_MODE": "no-such-mode"}
    r = run_script(
        "import os, davos\nfrom davos.core.exceptions import ProjectEnvironmentError\n"
        "projects = {n: davos.Project(n) for n in ('bar', 'baz', 'qux', 'pruned')}\n"
        "for n in ('bar', 'baz', 'pruned'):\n"
        "    try:\n        projects[n].ensure_env()\n"
        "    except ProjectEnvironmentError:\n        print('FAILED', sorted(os.listdir(projects[n].project_dir)))\n"
        "projects['qux'].rename('bar')\n"
        "print('RENAMED', projects['qux'].name, projects['qux'].project_dir.name)\n"
        "davos.prune_projects(yes=True)\n"
        "print('PRUNED', not projects['pruned'].project_dir.exists())\n"
        "try:\n    projects['baz'].ensure_env()\nexcept ProjectEnvironmentError:\n    print('AGAIN')\n",
        python=plain_venv, env=env,
    )
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == [
        *["FAILED ['.davos-project.lock', 'davos-project.json']"] * 3, "RENAMED bar bar", "PRUNED True", "AGAIN",
    ], r.stdout + r.stderr
    assert os.listdir(tmp_path / "davos-home" / "projects") == []


def test_interrupted_creation_leaves_nothing(uv_exe, plain_venv, tmp_path):  # F4
    """Ctrl-C while the environment is created: the half-built environment is removed, and the folder at exit."""
    made = tmp_path / "made"
    path = _uv_wrapper(tmp_path / "bin", uv_exe, f'"$REAL" "$@"; touch {str(made)!r}; exec sleep 60')
    code = ("import davos\np = davos.Project('interrupted')\n"
            "try:\n    p.ensure_env()\n"
            "except KeyboardInterrupt:\n    print('INTERRUPTED', p.env_dir.exists(), p.project_dir.exists(), flush=True)\n")
    proc = subprocess.Popen(
        [str(plain_venv), "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        env={**os.environ, "DAVOS_HOME": str(tmp_path / "home"), "PATH": path}, start_new_session=True,
        # (a test run in the background of a shell ignores Ctrl-C, and its children inherit that)
        preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
    )
    wait_for_file(made, proc)
    assert (tmp_path / "home" / "projects" / "interrupted" / "env" / "pyvenv.cfg").is_file()
    os.killpg(proc.pid, signal.SIGINT)
    out, err = proc.communicate(timeout=60)
    assert out.strip() == "INTERRUPTED False True", out + err
    assert os.listdir(tmp_path / "home" / "projects") == []


def test_folder_another_process_is_creating_is_never_deleted_or_moved(uv_exe, plain_venv, run_script, tmp_path):  # F4
    """While one process creates a Project's environment (it holds the lock), another one's exit, `prune_projects()`,
    `remove()` and `rename()` (of it, and onto its name) leave the folder alone; the environment is then complete."""
    nb = tmp_path / "gone.ipynb"  # doesn't exist: a Project that prune would delete
    home = tmp_path / "davos-home"
    started, go = tmp_path / "started", tmp_path / "go"
    path = _uv_wrapper(tmp_path / "bin", uv_exe,
                       f"touch {str(started)!r}; while [ ! -e {str(go)!r} ]; do sleep 0.05; done")
    creator = subprocess.Popen(
        [str(plain_venv), "-c", f"import davos\np = davos.Project({str(nb)!r})\np.ensure_env()\nprint(p.env_exists())"],
        env={**os.environ, "DAVOS_HOME": str(home), "PATH": path},
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        wait_for_file(started, creator)
        folder = home / "projects" / project_dirname(str(nb))
        inside = sorted(os.listdir(folder))
        r = run_script(
            "import warnings, davos\nfrom davos.core.exceptions import DavosProjectError, ProjectEnvironmentError\n"
            f"p = davos.Project({str(nb)!r})\nother = davos.Project('other')\n"
            "for call in (lambda: p.remove(yes=True), lambda: p.rename('new'), lambda: other.rename(p.name)):\n"
            "    try:\n        call()\n"
            "    except DavosProjectError as e:\n        print(type(e).__name__, e)\n"
            "with warnings.catch_warnings(record=True) as caught:\n"
            "    warnings.simplefilter('always')\n    davos.prune_projects(yes=True)\n"
            "print(*[w.message for w in caught])\n",
            python=plain_venv,
        )
        assert r.returncode == 0, r.stderr
        removing, renaming, onto, pruning = r.stdout.splitlines()
        for line in (removing, renaming):
            assert line.startswith("ProjectEnvironmentError another process is creating, moving or deleting"), r.stdout
        assert onto.startswith("DavosProjectError another process has just started to use a Project named"), onto
        assert pruning == f"Skipping {folder}: another process is using it", pruning
        assert sorted(os.listdir(folder)) == inside
    finally:
        go.touch()
        out, err = creator.communicate(timeout=120)
    assert out.strip() == "True", err
    assert (folder / "env" / "pyvenv.cfg").is_file()


def test_no_race_between_cleanup_and_creation_loses_a_folder(tmp_path):  # F4
    """Two processes delete unused folders as fast as they can (the clean-up at exit, `prune_projects()` and an unused
    Project's `remove()`), while two others create Projects there: every environment is complete and stays."""
    home = tmp_path / "home"
    names = [f"race-{i}" for i in range(12)]
    stop = tmp_path / "stop"
    deleter = (
        "import os, sys\nfrom davos.core.project import DAVOS_PROJECT_DIR, _remove_dir_if_empty\n"
        "n = 0\nprint('ready', flush=True)\n"
        f"while not os.path.exists({str(stop)!r}):\n"
        f"    for name in {names!r}:\n"
        "        d = DAVOS_PROJECT_DIR / name\n"
        "        there = d.is_dir()\n"
        "        _remove_dir_if_empty(d)\n"
        "        n += there and not d.is_dir()\n"
        "print('deleted', n)\n"
    )
    # each folder is offered to the deleters as an unused one before its environment is created
    creator = (
        "import json\nfrom davos.core.project import Project\n"
        f"for name in {names!r}:\n"
        "    for _ in range(200):\n"
        "        p = Project(name)\n"
        "    t = p.ensure_env()\n"
        "    print(name, p.env_exists(), json.loads(p.metadata_file.read_text())['name'], flush=True)\n"
    )
    env = {**os.environ, "DAVOS_HOME": str(home)}
    def start(code: str) -> subprocess.Popen:
        return subprocess.Popen([sys.executable, "-c", code], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True)
    deleters = [start(deleter) for _ in range(2)]
    try:
        for proc in deleters:
            assert read_line(proc) == "ready\n", (proc.kill(), proc.communicate(timeout=10))
        creators = [start(creator) for _ in range(2)]
        for proc in creators:
            out, err = proc.communicate(timeout=1200)
            assert proc.returncode == 0, err
            assert out.splitlines() == [f"{name} True {name}" for name in names], err
    finally:
        stop.touch()
        results = [(*proc.communicate(timeout=60), proc.returncode) for proc in deleters]
    for out, err, returncode in results:
        assert returncode == 0, err
    assert sum(int(out.split()[-1]) for out, _, _ in results) > 0, results  # (they did delete unused folders)
    for name in names:
        folder = home / "projects" / name
        assert sorted(os.listdir(folder)) == [".davos-project.lock", "davos-project.json", "env"]
        assert json.loads((folder / "davos-project.json").read_text())["kind"] == KIND


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="POSIX permissions, not root")
def test_failed_removal_keeps_the_name_and_prune_goes_on(run_script, tmp_path):
    """A file that can't be deleted: the Project is still known by its (path) name, and a later removal works;
    `prune_projects()` reports it and removes the others."""
    nbs = [str(tmp_path / f"gone{i}.ipynb") for i in range(3)]
    r = run_script(
        "import os, warnings, davos\n"
        f"ps = [davos.Project(n) for n in {nbs!r}]\n"
        "for p in ps:\n"
        "    (p.env_dir / 'sub').mkdir(parents=True)\n    (p.env_dir / 'sub' / 'f').touch()\n"
        "    os.chmod(p.env_dir / 'sub', 0o555 if p is ps[1] else 0o755)\n"
        "try:\n    ps[1].remove(yes=True)\nexcept PermissionError:\n    print('failed')\n"
        "print(ps[1] in davos.all_projects)\n"
        "with warnings.catch_warnings(record=True) as caught:\n"
        "    warnings.simplefilter('always')\n    davos.prune_projects(yes=True)\n"
        "print([str(w.message).split(' (')[0] for w in caught] == [f'Could not remove {ps[1].project_dir}'])\n"
        "print([p.project_dir.exists() for p in ps])\n"
        "os.chmod(ps[1].env_dir / 'sub', 0o755)\n"
        "davos.prune_projects(yes=True)\nprint(ps[1].project_dir.exists())\n"
    )
    assert r.stdout.splitlines() == ["failed", "True", "True", "[False, True, False]", "False"], r.stdout + r.stderr


@pytest.mark.skipif(os.name == "nt", reason="':' and a backslash can't be in a Windows file name")
def test_paths_with_a_colon_or_backslash_get_their_own_project(tmp_path):  # F5
    """A script and a notebook below folders named `week 1: in\\tro` and `$HOME` get their own Projects, which install,
    are listed, found by name, renamed and pruned like any other; a name typed with these characters is still refused."""
    folder = tmp_path / "week 1: in\\tro" / "$HOME"
    script = folder / "s:1.py"
    nb = make_notebook(folder / "n:b.ipynb")
    home = tmp_path / "h"
    script.write_text(
        "import json, sys, davos\nfrom davos.core.exceptions import DavosProjectError\n"
        "p = davos.project\nname = p.name\n"
        "print(name == __file__, davos.get_project(name) is not None)\n"
        "p.ensure_env()\nprint(p.site_packages_dir.is_dir(), str(p.site_packages_dir) == sys.path[0])\n"
        "print(p in davos.all_projects, davos.get_project(name) == p)\n"
        "davos.project = name\nprint(davos.project == p)\n"
        "davos.project = 'other'\n"
        "p.rename('simple')\nq = davos.Project('simple')\nprint(q.kind is not None, davos.all_projects.count(q))\n"
        "for typed in (name, '/no/such: folder/x.py', 'a:b', 'a\\\\b'):\n"
        "    try:\n        davos.get_project(typed)\n        print('accepted', typed)\n"
        "    except DavosProjectError as e:\n        print('refused', \"may not contain ':'\" in str(e))\n"
    )
    env = {**{k: v for k, v in os.environ.items() if k not in IDE_ENV_VARS}, "DAVOS_HOME": str(home)}
    run = lambda path: subprocess.run([sys.executable, str(path)], capture_output=True, text=True, env=env)  # noqa: E731
    r = run(script)
    assert r.returncode == 0, r.stderr
    assert "Warning" not in r.stderr, r.stderr
    assert r.stdout.splitlines() == ["True True", "True True", "True True", "True", "True 1", *["refused True"] * 4]
    # the moved script takes its Project along, from there; when it is gone, prune removes the Project
    script.write_text("import davos\ndavos.get_project('simple').rename(davos.project.name)\n"
                      "p = davos.get_project(davos.project.name)\nprint(p.name == __file__, p.kind is not None)\n")
    r = run(script)
    assert r.stdout.splitlines() == ["True True"], r.stdout + r.stderr
    out = run_in_kernel("import davos\nprint(davos.project.name)", {**env, "JPY_SESSION_NAME": str(nb)}, cwd=folder)
    assert out.strip() == str(nb.resolve()), out
    script.unlink()
    other = tmp_path / "prune.py"
    other.write_text("import davos\nprint([p.name for p in davos.all_projects if 's:1' in p.name])\n"
                     "davos.prune_projects(yes=True)\nprint([p.name for p in davos.all_projects if 's:1' in p.name])\n")
    r = run(other)
    assert r.stdout.splitlines() == [repr([str(script.resolve())]), "[]"], r.stdout + r.stderr


def test_relative_davos_home_is_meant_from_the_first_directory(tmp_path):
    """`DAVOS_HOME=rel`: Projects stay in the directory it named when davos was imported, after `os.chdir()` too."""
    (tmp_path / "sub").mkdir()
    code = ("import os, davos\nos.chdir('sub')\np = davos.Project('p')\np.ensure_env()\n"
            "davos.project = p\nprint(p.env_dir, davos.get_project('p') == p)")
    r = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, capture_output=True, text=True,
                       env={**os.environ, "DAVOS_HOME": "rel"})
    assert r.returncode == 0, r.stderr
    env_dir, found = r.stdout.split()
    assert Path(env_dir).resolve() == (tmp_path / "rel" / "projects" / "p" / "env").resolve() and found == "True"
    assert os.listdir(tmp_path / "sub") == []


# ----------------------------------------------------------------------
# Final review 20: what rename() says is in the way (M1), lock errors (M2),
# `~` in DAVOS_HOME and other paths (M4), test helpers' deadlines (M5)
# ----------------------------------------------------------------------
@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="POSIX permissions, not root")
def test_rename_says_what_is_in_the_way(run_script, tmp_path):  # M1
    """A file, an unused folder that can't be deleted and one that can't be read: no other process is blamed."""
    projects = tmp_path / "davos-home" / "projects"
    r = run_script(
        "import os, davos\nfrom davos.core.exceptions import DavosProjectError\n"
        "p = davos.Project('g2')\nd = davos.DAVOS_PROJECT_DIR\n"
        "(d / 'afile').write_text('mine')\n(d / 'unused').mkdir()\n(d / 'secret').mkdir()\n(d / 'free').mkdir()\n"
        "os.chmod(d / 'unused', 0o555)\nos.chmod(d / 'secret', 0)\n"
        "for new in ('afile', 'unused', 'secret'):\n"
        "    try:\n        p.rename(new)\n    except DavosProjectError as e:\n        print(type(e).__name__, e)\n"
        "print(p.name, p.project_dir.is_dir(), (d / 'afile').read_text())\n"
        "os.chmod(d / 'unused', 0o755)\nos.chmod(d / 'secret', 0o755)\n"
        "p.rename('free')\nprint(p.name, p.project_dir.is_dir())\n"
    )
    assert r.returncode == 0, r.stderr
    start = "DavosProjectError can't rename Project 'g2' to "
    assert r.stdout.splitlines() == [
        f"{start}'afile': there is a file at {projects / 'afile'}, where its directory would go. Use another name, or "
        "move or delete that file first.",
        f"{start}'unused': the unused directory {projects / 'unused'} is in the way and can't be deleted (the lock file "
        f"{projects / 'unused' / '.davos-project.lock'} can't be opened (Permission denied)). Use another name, or "
        "delete that directory first.",
        f"{start}'secret': {projects / 'secret'} exists and can't be read (Permission denied). Use another name, or move "
        "or delete that directory first.",
        "g2 True mine", "free True",
    ], r.stdout


@pytest.mark.skipif(os.name == "nt", reason="Windows opens no lock file to rename, and has no O_NOFOLLOW")
def test_lock_errors_name_the_project(run_script, tmp_path):  # M2
    """A lock file that can't be opened (a link) and a Project directory that is gone: `ProjectEnvironmentError`."""
    projects = tmp_path / "davos-home" / "projects"
    r = run_script(
        "import davos\nfrom davos.core.exceptions import ProjectEnvironmentError\n"
        "p, gone = davos.Project('p'), davos.Project('gone')\n"
        "(p.project_dir / '.davos-project.lock').symlink_to('elsewhere')\n"
        "gone.remove(yes=True)\n"
        "for call in (p.ensure_env, lambda: p.rename('q'), lambda: gone.remove(yes=True), lambda: gone.rename('q')):\n"
        "    try:\n        call()\n    except ProjectEnvironmentError as e:\n        print(e)\n"
        "print(p.name, gone.name)\n"
    )
    assert r.returncode == 0, r.stderr
    link = f"the lock file {projects / 'p' / '.davos-project.lock'} can't be opened ({os.strerror(errno.ELOOP)})."
    missing = f"its directory {projects / 'gone'} doesn't exist (any more)."
    assert r.stdout.splitlines() == [
        f"can't create the environment of Project 'p': {link}", f"can't rename Project 'p': {link}",
        f"can't remove Project 'gone': {missing}", f"can't rename Project 'gone': {missing}", "p gone",
    ], r.stdout


NO_LOCKS_ADVICE = ("Set the DAVOS_HOME environment variable to a directory on a file system that supports them (e.g., "
                   f"on a local disk). {DAVOS_HOME_ADVICE}")


def test_file_system_without_locks_says_so(tmp_path):  # M2
    """`flock` really fails with ENOTSUP for a named pipe on macOS: creating and renaming say that the file system has
    no locks, and name DAVOS_HOME. Elsewhere, where `flock` takes one, the message is made from the system's errors."""
    from davos.core.project import Project, _LockError

    project = Project(f"no-locks-{uuid4().hex}")
    lock = project.project_dir / ".davos-project.lock"
    reason = f"the file system of {project.project_dir} doesn't support file locks, which davos needs"
    try:
        for code in (errno.ENOSYS, errno.ENOLCK):
            error = _LockError.from_error(OSError(code, os.strerror(code)), lock, opened=True)
            assert project._lock_message("rename", error) == (
                f"can't rename Project {project.name!r}: {reason} ({os.strerror(code)}). {NO_LOCKS_ADVICE}")
            assert project._lock_message("remove", error) == (
                f"can't remove Project {project.name!r}: {reason} ({os.strerror(code)}). Delete {project.project_dir} "
                f"yourself when nothing uses it. {NO_LOCKS_ADVICE}")
        other = _LockError.from_error(OSError(errno.EIO, os.strerror(errno.EIO)), lock, opened=True)
        assert project._lock_message("rename", other) == (
            f"can't rename Project {project.name!r}: the lock file {lock} can't be locked ({os.strerror(errno.EIO)}).")
        if sys.platform == "darwin":
            os.mkfifo(lock)
            for call in (project.ensure_env, lambda: project.rename(f"{project.name}-new")):
                with pytest.raises(ProjectEnvironmentError) as exc:
                    call()
                assert f"{reason} ({os.strerror(errno.ENOTSUP)}). {NO_LOCKS_ADVICE}" in str(exc.value)
    finally:
        project.remove(yes=True)


@pytest.mark.skipif(os.name == "nt", reason="`~user` and HOME are POSIX-only (Windows support is a later milestone)")
@pytest.mark.parametrize("value, expected", [("~/alt", "home/alt"), ("~", "home"), ("./~/alt", "cwd/~/alt")])
def test_tilde_in_davos_home(tmp_path, value, expected):  # M4
    """A `~` no shell expanded (a kernel spec's `env`, `os.environ`) is the home directory, not a folder named `~`."""
    (tmp_path / "home").mkdir()
    (tmp_path / "cwd").mkdir()
    r = subprocess.run([sys.executable, "-c", "import davos\nprint(davos.DAVOS_CONFIG_DIR)"], cwd=tmp_path / "cwd",
                       capture_output=True, text=True, timeout=120,
                       env={**os.environ, "HOME": str(tmp_path / "home"), "DAVOS_HOME": value})
    assert r.returncode == 0 and "Warning" not in r.stderr, r.stderr
    assert Path(r.stdout.strip()).resolve() == (tmp_path / expected).resolve()
    assert (tmp_path / expected / "projects").is_dir()
    assert os.listdir(tmp_path / "cwd") == (["~"] if value.startswith("./") else [])


@pytest.mark.skipif(os.name == "nt", reason="`~user` is POSIX-only (Windows support is a later milestone)")
def test_tilde_user_in_paths(tmp_path):  # M4
    """`~user` is that user's home; a user who doesn't exist is a warning (DAVOS_HOME) or davos's own error."""
    import pwd

    user = pwd.getpwuid(os.getuid())
    code = ("import os, davos\nfrom davos.core import project\n"
            "os.environ['DAVOS_HOME'] = '~' + os.environ['TEST_USER'] + '/alt'\nprint(project._davos_config_dir())\n")
    env = {**os.environ, "HOME": str(tmp_path), "DAVOS_HOME": str(tmp_path / "h"), "TEST_USER": user.pw_name}
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120, env=env)
    assert r.stdout.strip() == f"{user.pw_dir}/alt", r.stderr
    code = ("import davos\nfrom davos.core.exceptions import DavosConfigError, DavosProjectError\n"
            "for call in (lambda: davos.project.ensure_env(), lambda: davos.Project('~no-such-user/nb.ipynb'),\n"
            "             lambda: setattr(davos.config, 'pip_executable', '~no-such-user/pip')):\n"
            "    try:\n        call()\n    except (DavosConfigError, DavosProjectError) as e:\n"
            "        print(type(e).__name__, e)\n")
    r = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, capture_output=True, text=True, timeout=120,
                       env={**env, "DAVOS_HOME": "~no-such-user/alt"})
    assert r.returncode == 0, r.stderr
    why = "davos could not find the home directory that DAVOS_HOME ('~no-such-user/alt') starts with"
    assert f"UserWarning: {why}, so it has no place to keep its projects." in r.stderr, r.stderr
    unusable, bad_name, bad_pip = r.stdout.splitlines()
    assert unusable.startswith("ProjectEnvironmentError davos can't use ") and f"({why}). Set the" in unusable
    assert unusable.endswith(f". {DAVOS_HOME_ADVICE}") and f"installing packages will fail until then. {DAVOS_HOME_ADVICE}" in r.stderr
    assert bad_name == ("DavosProjectError invalid project name '~no-such-user/nb.ipynb': davos could not find the home "
                        "directory it starts with. Use the full path.")
    assert bad_pip.startswith("DavosConfigError 'davos.config.pip_executable': can't find '~no-such-user/pip' ("), bad_pip
    assert os.listdir(tmp_path) == ["h"]  # (the first run's)


@pytest.mark.parametrize("home", ["~no-such-user/alt", "/dev/null/davos"])
def test_davos_home_set_after_the_import(tmp_path, home):  # R21-M4
    """The error is about the value davos was imported with, and says when a new one counts."""
    code = ("import os, davos\nfrom davos.core.exceptions import ProjectEnvironmentError\n"
            "os.environ['DAVOS_HOME'] = os.environ['TEST_LATER']\n"
            "try:\n    davos.project.ensure_env()\nexcept ProjectEnvironmentError as e:\n    print(e)\n")
    env = {**os.environ, "DAVOS_HOME": home, "TEST_LATER": str(tmp_path / "new")}
    r = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, capture_output=True, text=True, timeout=120, env=env)
    assert r.returncode == 0, r.stderr
    message = r.stdout.strip()
    assert str(tmp_path / "new") not in message and message.endswith(f" {DAVOS_HOME_ADVICE}"), message
    reason = {"~no-such-user/alt": "could not find the home directory that DAVOS_HOME ('~no-such-user/alt') starts with",
              "/dev/null/davos": "can't use /dev/null/davos/projects/"}[home]
    assert f"davos {reason}" in message, message
    assert DAVOS_HOME_ADVICE in r.stderr and not (tmp_path / "new").exists()


def test_waiting_helpers_have_a_deadline(tmp_path):  # M5
    """A process that never creates the file or prints the line, and whose child holds its output open and outlives it."""
    code = ("import subprocess, sys, time\nprint('started', flush=True)\n"
            "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(25)'])\ntime.sleep(600)")
    start = time.monotonic()
    proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    assert read_line(proc) == "started\n"
    with pytest.raises(AssertionError, match="did not create .*never within 0.5 s"):
        wait_for_file(tmp_path / "never", proc, timeout=0.5)
    assert proc.poll() is not None and time.monotonic() - start < 22
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"], stdout=subprocess.PIPE, text=True)
    assert read_line(proc, timeout=0.5) == "" and proc.wait(timeout=10) != 0
    proc = subprocess.Popen([sys.executable, "-c", "print('bye')"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    with pytest.raises(AssertionError, match=r"ended \(0\): \('bye\\n', ''\)"):
        wait_for_file(tmp_path / "never", proc)
