"""UvInstaller against the real uv, real venvs and PyPI."""

from __future__ import annotations

import os
import re
import subprocess
import sysconfig
from pathlib import Path

import pytest
from packaging.version import Version

from davos.core.exceptions import InstallerError
from davos.core.installers import get_installer
from davos.core.installers.base import PlannedChange, installed_versions, installer_env
from davos.core.installers.uv import UV_LOCATION_ENV, find_uv, parse_uv_version

from .helpers import parent_version


def test_parse_uv_version():
    assert parse_uv_version("uv 0.13.13 (f213d1e48 2026-12-04 aarch64-apple-darwin)") == Version("0.13.13")


def test_parse_uv_version_rejects_garbage():
    with pytest.raises(ValueError, match="uv version"):
        parse_uv_version("not uv at all")


def test_find_uv_prefers_the_interpreters_scripts_dir(uv_exe):
    in_scripts = Path(sysconfig.get_path("scripts")) / ("uv.exe" if os.name == "nt" else "uv")
    if not in_scripts.is_file():
        pytest.skip("uv is not installed in the interpreter's scripts directory (it is in the `tests` extra)")
    assert find_uv() == in_scripts


def test_find_uv_and_available(uv_exe):
    assert find_uv() == uv_exe
    uv = get_installer("uv")
    assert uv.available() and uv.unavailable_reason() == ""


def test_uv_dry_run_and_install_target_only(uv_exe, venv_target):
    uv = get_installer("uv")
    assert uv.dry_run(["tabulate==0.9.0"], venv_target, ()).changes == (PlannedChange("tabulate", None, "0.9.0"),)
    uv.install(["tabulate==0.8.10"], venv_target, (), live=False)
    assert uv.dry_run(["tabulate==0.9.0"], venv_target, ()).changes == (
        PlannedChange("tabulate", "0.8.10", "0.9.0"),
    )
    assert installed_versions(venv_target) == {"tabulate": "0.8.10"}


def test_uv_install_only_touches_target(uv_exe, venv_target):
    before = parent_version("tqdm")
    get_installer("uv").install(["tqdm==4.66.4"], venv_target, (), live=False)
    assert installed_versions(venv_target)["tqdm"] == "4.66.4"
    assert parent_version("tqdm") == before


def test_uv_forwards_options(uv_exe, venv_target):
    plan = get_installer("uv").dry_run(["tabulate[widechars]==0.9.0"], venv_target, ("--no-deps",))
    assert [c.name for c in plan.changes] == ["tabulate"]


def test_uv_install_failure_raises(uv_exe, venv_target):
    with pytest.raises(InstallerError) as exc:
        get_installer("uv").install(["davos-no-such-package-0123==1.0"], venv_target, (), live=False)
    assert exc.value.returncode != 0
    with pytest.raises(InstallerError):
        get_installer("uv").dry_run(["davos-no-such-package-0123==1.0"], venv_target, ())


def test_uv_requirement_after_double_dash_is_not_an_option(uv_exe, venv_target):
    # Without `--`, uv would take `--dry-run` as an option and succeed without installing anything.
    with pytest.raises(InstallerError):
        get_installer("uv").install(["tabulate==0.9.0", "--dry-run"], venv_target, (), live=False)
    assert installed_versions(venv_target) == {}


def test_uv_ignores_config_file_redirect(uv_exe, venv_target, tmp_path, monkeypatch):
    decoy = tmp_path / "decoy"
    decoy.mkdir()
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    config = cfg_dir / "uv.toml"
    config.write_text(f'[pip]\ntarget = "{decoy.as_posix()}"\n', encoding="utf-8")
    # discovered from the cwd ...
    monkeypatch.chdir(cfg_dir)
    uv = get_installer("uv")
    uv.install(["tabulate==0.9.0"], venv_target, (), live=False)
    assert installed_versions(venv_target) == {"tabulate": "0.9.0"}
    assert list(decoy.iterdir()) == []
    # ... and named explicitly through the environment
    monkeypatch.setenv("UV_CONFIG_FILE", str(config))
    uv.install(["tabulate==0.8.10"], venv_target, (), live=False)
    assert installed_versions(venv_target) == {"tabulate": "0.8.10"}
    assert list(decoy.iterdir()) == []


def test_uv_ignores_location_env_vars(uv_exe, venv_target, tmp_path, monkeypatch):
    decoy = tmp_path / "decoy"
    decoy.mkdir()
    other = tmp_path / "other-venv"
    subprocess.run([str(uv_exe), "venv", "--quiet", str(other)], check=True)
    monkeypatch.setenv("UV_SYSTEM_PYTHON", "1")
    monkeypatch.setenv("UV_PIP_SYSTEM_PYTHON", "1")  # its name since uv 0.14
    monkeypatch.setenv("UV_PYTHON", str(other))
    monkeypatch.setenv("UV_BREAK_SYSTEM_PACKAGES", "1")
    monkeypatch.setenv("UV_PROJECT_ENVIRONMENT", str(decoy))
    monkeypatch.setenv("UV_WORKING_DIR", str(decoy))
    monkeypatch.setenv("VIRTUAL_ENV", str(other))
    monkeypatch.setenv("CONDA_PREFIX", str(other))
    uv = get_installer("uv")
    assert uv.dry_run(["tabulate==0.9.0"], venv_target, ()).changes == (PlannedChange("tabulate", None, "0.9.0"),)
    uv.install(["tabulate==0.9.0"], venv_target, (), live=False)
    assert installed_versions(venv_target) == {"tabulate": "0.9.0"}
    assert list(decoy.iterdir()) == []
    assert not list(other.rglob("tabulate*"))


def test_uv_config_file_env_redirects_unless_dropped(uv_exe, venv_target, tmp_path, monkeypatch):
    """Proves the drop list matters on its own (without `--no-config`): UV_CONFIG_FILE redirects."""
    decoy = tmp_path / "decoy"
    decoy.mkdir()
    config = tmp_path / "uv.toml"
    config.write_text(f'[pip]\ntarget = "{decoy.as_posix()}"\n', encoding="utf-8")
    monkeypatch.setenv("UV_CONFIG_FILE", str(config))
    cmd = [str(uv_exe), "pip", "install", "--quiet", "--python", str(venv_target.python), "--", "tabulate==0.9.0"]

    def run(env: dict[str, str]) -> None:
        subprocess.run(cmd, check=True, env=env, capture_output=True)

    run(installer_env(UV_LOCATION_ENV))
    assert installed_versions(venv_target) == {"tabulate": "0.9.0"}
    assert list(decoy.iterdir()) == []
    run(dict(os.environ))  # same command, nothing dropped: the config file wins
    assert (decoy / "tabulate").is_dir()


def test_uv_python_flag_beats_virtual_env_even_when_kept(uv_exe, venv_target, tmp_path):
    """`--python` wins over VIRTUAL_ENV/CONDA_PREFIX in the real uv (we drop them anyway)."""
    other = tmp_path / "other-venv"
    subprocess.run([str(uv_exe), "venv", "--quiet", str(other)], check=True)
    env = {"PATH": "/usr/bin:/bin", "VIRTUAL_ENV": str(other), "CONDA_PREFIX": str(other)}
    subprocess.run(
        [str(uv_exe), "pip", "install", "--no-config", "--quiet", "--python", str(venv_target.python),
         "--", "tabulate==0.9.0"],
        check=True, env=env, capture_output=True, text=True,
    )
    assert installed_versions(venv_target) == {"tabulate": "0.9.0"}
    assert not list(other.rglob("tabulate*"))


def test_uv_location_env_list_covers_real_help(uv_exe):
    out = subprocess.run([str(uv_exe), "pip", "install", "--help"], capture_output=True, text=True, check=True).stdout
    names = set(re.findall(r"\[env:\s+`?(UV_[A-Z_]+)", out))
    ignored = {"UV_MANAGED_PYTHON", "UV_NO_MANAGED_PYTHON", "UV_SYSTEM_CERTS"}  # not about where packages go
    relevant = {
        n for n in names - ignored
        if re.search(r"(^UV_PYTHON$|SYSTEM|BREAK|CONFIG_FILE|PROJECT|WORKING_DIR|TARGET|PREFIX|USER)", n)
    }
    version = parse_uv_version(
        subprocess.run([str(uv_exe), "--version"], capture_output=True, text=True, check=True).stdout
    )
    system_python = "UV_PIP_SYSTEM_PYTHON" if version >= Version("0.14.0") else "UV_SYSTEM_PYTHON"
    assert {"UV_PYTHON", system_python, "UV_CONFIG_FILE", "UV_BREAK_SYSTEM_PACKAGES"} <= relevant
    assert relevant <= set(UV_LOCATION_ENV)


def test_uv_dry_run_ignores_quiet(uv_exe, venv_target):
    uv = get_installer("uv")
    for quiet in (("-q",), ("-qq",), ("--quiet", "--quiet")):
        assert uv.dry_run(["tabulate==0.9.0"], venv_target, quiet).changes == (
            PlannedChange("tabulate", None, "0.9.0"),
        )


def test_uv_dry_run_with_other_output_options(uv_exe, venv_target):
    uv = get_installer("uv")
    for args in (("-vv",), ("--no-progress",), ("--color", "always"), ("--offline", "--no-cache")):
        try:
            plan = uv.dry_run(["tabulate==0.9.0"], venv_target, args)
        except InstallerError:
            assert "--offline" in args  # offline with a cold cache may legitimately fail to resolve
        else:
            assert [c.name for c in plan.changes] == ["tabulate"]


def test_uv_reinstalls_parent_visible_dependencies(uv_exe, venv_target):
    """Pins observed behavior (uv 0.13.13): uv does not see `_davos_parent.pth`, pip does."""
    parent = Path(sysconfig.get_path("purelib"))
    (venv_target.site_packages / "_davos_parent.pth").write_text(f"{parent}\n", encoding="utf-8")
    if "wcwidth" not in installed_versions(venv_target):
        pytest.skip("wcwidth is not installed in the running environment")
    uv_plan = get_installer("uv").dry_run(["prettytable"], venv_target, ())
    pip_plan = get_installer("pip").dry_run(["prettytable"], venv_target, ())
    assert "prettytable" in {c.name for c in uv_plan.changes}
    assert "wcwidth" in {c.name for c in uv_plan.changes}
    assert [c.name for c in pip_plan.changes] == ["prettytable"]


def test_uv_unavailable_without_executable(plain_venv, run_script):
    r = run_script("from davos.core.installers import get_installer\nu = get_installer('uv')\n"
                   "print(u.available(), u.unavailable_reason())", python=plain_venv, env={"PATH": ""})
    assert r.stdout.strip() == "False uv executable not found"


def test_uv_dry_run_without_version_for_editable_and_path(uv_exe, venv_target, tmp_path):
    # uv's JSON has no "version" for editable, path and URL requirements: the
    # plan says the version is known only after the install
    src = tmp_path / "src"
    (src / "davos_uv_plan_probe").mkdir(parents=True)
    (src / "davos_uv_plan_probe" / "__init__.py").write_text("")
    (src / "pyproject.toml").write_text('[project]\nname = "davos-uv-plan-probe"\nversion = "0.1"\n'
                                        '[build-system]\nrequires = ["setuptools>=77"]\n'
                                        'build-backend = "setuptools.build_meta"\n')
    uv = get_installer("uv")
    expected = (PlannedChange("davos-uv-plan-probe", None, None),)
    assert uv.dry_run([], venv_target, ("--editable", str(src))).changes == expected
    assert uv.dry_run([str(src)], venv_target, ()).changes == expected
    uv.install([str(src)], venv_target, (), live=False)
    assert installed_versions(venv_target) == {"davos-uv-plan-probe": "0.1"}


def test_uv_pins_hold_parent_versions_and_the_file_is_removed(uv_exe, venv_target, tmp_path):
    """`pins` reach uv as a constraints file (deleted afterwards) that holds the planned version."""
    from davos.core.installers.uv import _constraint_args

    with _constraint_args({"wcwidth": "0.2.6", "six": "1.16.0"}) as args:
        assert args[0] == "--constraints"
        constraints = Path(args[1])
        assert constraints.read_text(encoding="utf-8") == "six==1.16.0\nwcwidth==0.2.6\n"
    assert not constraints.exists() and not constraints.parent.exists()
    with _constraint_args({}) as args:
        assert args == []
    uv = get_installer("uv")
    plan = uv.dry_run(["prettytable==3.10.0"], venv_target, (), pins={"wcwidth": "0.2.6"})
    assert PlannedChange("wcwidth", None, "0.2.6") in plan.changes
    uv.install(["prettytable==3.10.0"], venv_target, (), live=False, pins={"wcwidth": "0.2.6"})
    assert installed_versions(venv_target)["wcwidth"] == "0.2.6"


def test_uv_refuses_editable_git_requirements(uv_exe, venv_target, tmp_path, monkeypatch):
    """uv has no checkout directory to escape to: it refuses editable VCS requirements (uv 0.13.13)."""
    from .helpers import git_project

    repo = git_project(tmp_path, "davos_uv_vcs_probe")
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    with pytest.raises(InstallerError, match="Git sources cannot be editable"):
        get_installer("uv").dry_run([], venv_target, ("--editable", f"git+{repo.as_uri()}#egg=davos-uv-vcs-probe"))
    assert list(cwd.iterdir()) == []
