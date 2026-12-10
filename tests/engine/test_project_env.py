"""Projects are real virtual environments (venv, or conda env under a conda Python)."""

from __future__ import annotations

import json
import platform
import site
import subprocess
import sys
from importlib import metadata
from uuid import uuid4

import pytest

from davos.core.exceptions import ProjectEnvironmentError
from davos.core.installers import get_installer
from davos.core.project import _filepath_to_safename, _safename_to_filepath

from .helpers import REPO


def test_env_created_lazily_then_real_venv(fresh_project):
    p = fresh_project
    assert not p.env_dir.exists()
    assert p.kind is None
    t = p.ensure_env()
    assert (p.env_dir / "pyvenv.cfg").is_file() and t.python == p.python and p.kind == "venv"
    out = subprocess.run(
        [p.python, "-c", "import sys; print(sys.version_info[:2])"], capture_output=True, text=True
    ).stdout
    assert out.strip() == str(sys.version_info[:2])
    meta = json.loads(p.metadata_file.read_text())
    assert meta["kind"] == "venv" and meta["python_version"] == platform.python_version()
    assert meta["created_with"] in {"uv", "venv"}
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
    get_installer("pip").install(["tabulate==0.9.0"], fresh_project.ensure_env(), (), live=False)
    assert fresh_project.installed_packages == [("tabulate", "0.9.0")]
    assert fresh_project.freeze() == "tabulate==0.9.0"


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
    """A Project env path that is (samefile) the conda base is never created into or cleared."""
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
    assert lines[0].startswith("refused") and "conda base environment" in lines[0], r.stderr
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


def test_uv_env_creation_ignores_redirecting_config(uv_exe, tmp_path, run_script):
    """`uv venv` runs with `--no-config` and without uv's location-steering variables."""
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
        },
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
