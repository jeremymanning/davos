"""UvInstaller against the real uv, real venvs and PyPI."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from packaging.version import Version

from davos.core.exceptions import InstallerError
from davos.core.installers import get_installer
from davos.core.installers.base import InstallTarget, PlannedChange, installed_versions
from davos.core.installers.uv import UV_LOCATION_ENV, find_uv, parse_uv_version

from .helpers import parent_version


def test_parse_uv_version():
    assert parse_uv_version("uv 0.13.13 (f213d1e48 2026-12-04 aarch64-apple-darwin)") == Version("0.13.13")


def test_parse_uv_version_rejects_garbage():
    with pytest.raises(ValueError, match="uv version"):
        parse_uv_version("not uv at all")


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
    with pytest.raises(InstallerError):
        get_installer("uv").dry_run(["--target=/nonexistent-davos-decoy"], venv_target, ())
    assert not Path("/nonexistent-davos-decoy").exists()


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


def test_uv_location_env_list_is_complete():
    for name in ("UV_SYSTEM_PYTHON", "UV_PYTHON", "UV_CONFIG_FILE", "UV_BREAK_SYSTEM_PACKAGES",
                 "UV_PROJECT_ENVIRONMENT", "UV_PROJECT", "UV_WORKING_DIR", "VIRTUAL_ENV", "CONDA_PREFIX"):
        assert name in UV_LOCATION_ENV


def test_uv_unavailable_without_executable(plain_venv, run_script):
    r = run_script("from davos.core.installers import get_installer\nu = get_installer('uv')\n"
                   "print(u.available(), u.unavailable_reason())", python=plain_venv, env={"PATH": ""})
    assert r.stdout.strip() == "False uv executable not found"
