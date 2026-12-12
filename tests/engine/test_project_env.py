"""Projects are real virtual environments (venv, or conda env under a conda Python)."""

from __future__ import annotations

import json
import os
import platform
import shutil
import site
import subprocess
import sys
from importlib import metadata
from pathlib import Path
from uuid import uuid4

import pytest

from davos.core.exceptions import ProjectEnvironmentError
from davos.core.installers import get_installer
from davos.core.project import _filepath_to_safename, _safename_to_filepath

from .helpers import REPO, run_with_pty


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


def test_conda_kind_project(conda_exe, conda_target, run_script):
    py = conda_target("conda").python
    subprocess.run([sys.executable, "-m", "pip", "--python", py, "install", REPO], check=True)
    r = run_script(
        "import davos\np = davos.config.project\np.ensure_env()\n"
        "print(p.kind, (p.env_dir / 'conda-meta').is_dir())",
        python=py,
        env={"CONDA_EXE": str(conda_exe)},
    )
    assert r.stdout.strip() == "conda True", r.stderr


def test_conda_project_refuses_the_base_environment(conda_exe, conda_target, run_script):
    """A Project env path that is (samefile) the conda base is never created into or cleared.

    The link is refused by the location check before the conda base check runs.
    """
    from davos.core.installers.conda import conda_root_prefix

    base = conda_root_prefix(conda_exe)
    before = sorted(p.name for p in (base / "conda-meta").iterdir())
    py = conda_target("conda").python
    subprocess.run([sys.executable, "-m", "pip", "--python", py, "install", REPO], check=True)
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


def test_conda_project_path_too_long_is_a_clear_error(conda_exe, conda_target, run_script, tmp_path):
    """conda can't put an environment at a path over 255 bytes: say so before running conda."""
    py = conda_target("conda").python
    subprocess.run([sys.executable, "-m", "pip", "--python", py, "install", REPO], check=True)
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


def test_project_properties_run_no_subprocess(conda_exe, conda_target, run_script):
    """`python`, `site_packages_dir`, `kind`, `env_exists()` never start conda/mamba (conda Python)."""
    py = conda_target("conda").python
    subprocess.run([sys.executable, "-m", "pip", "--python", py, "install", REPO], check=True)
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
