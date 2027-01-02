"""PipInstaller and the installer layer, against real pip, real venvs and PyPI."""

from __future__ import annotations

import os
import subprocess
import sys
import sysconfig
from pathlib import Path

import pytest
from packaging.version import Version

from davos.core.exceptions import InstallerError, UnsafeTargetError
from davos.core.installers import FALLBACKS, get_installer
from davos.core.installers.base import (
    InstallPlan,
    InstallTarget,
    PlannedChange,
    installed_versions,
    installer_env,
)
from davos.core.installers.pip import (
    _VENV_RUNNER,
    MIN_PIP_VERSION,
    PIP_LOCATION_ENV,
    PipInstaller,
    location_settings,
)
from davos.core.process import run_command

from .helpers import git_project, local_wheel, parent_version, tree_state


def test_pip_available():
    pip = get_installer("pip")
    assert pip.available() and pip.unavailable_reason() == ""


def test_pip_dry_run_installs_nothing(venv_target):
    plan = get_installer("pip").dry_run(["tabulate==0.9.0"], venv_target, ())
    assert plan.changes == (PlannedChange("tabulate", None, "0.9.0"),)
    assert installed_versions(venv_target) == {}


def test_pip_dry_run_reports_old_version(venv_target):
    pip = get_installer("pip")
    pip.install(["tabulate==0.8.10"], venv_target, (), live=False)
    assert pip.dry_run(["tabulate==0.9.0"], venv_target, ()).changes == (
        PlannedChange("tabulate", "0.8.10", "0.9.0"),
    )


def test_pip_install_only_touches_target(venv_target):
    before = parent_version("tqdm")  # from tests/kernel-requirements.txt
    get_installer("pip").install(["tqdm==4.66.4"], venv_target, (), live=False)
    assert installed_versions(venv_target)["tqdm"] == "4.66.4"
    assert parent_version("tqdm") == before


def test_pip_forwards_options(venv_target):
    plan = get_installer("pip").dry_run(["tabulate[widechars]==0.9.0"], venv_target, ("--no-deps",))
    assert [c.name for c in plan.changes] == ["tabulate"]


def test_pip_install_failure_raises(venv_target):
    with pytest.raises(InstallerError) as exc:
        get_installer("pip").install(["davos-no-such-package-0123==1.0"], venv_target, (), live=False)
    assert exc.value.returncode != 0


def test_run_command_live_and_failure(capsys):
    r = run_command([sys.executable, "-c", "print('x')"], live=True)
    assert r.stdout == "x\n" and capsys.readouterr().out == "x\n"
    with pytest.raises(subprocess.CalledProcessError) as exc:
        run_command([sys.executable, "-c", "import sys; sys.exit(3)"], live=False)
    assert exc.value.returncode == 3


def test_run_command_live_failure_keeps_merged_output(capsys):
    code = "import sys; print('out'); print('err', file=sys.stderr); sys.exit(2)"
    with pytest.raises(subprocess.CalledProcessError) as exc:
        run_command([sys.executable, "-c", code], live=True)
    assert exc.value.returncode == 2
    assert "out" in exc.value.output and "err" in exc.value.output
    assert "err" in capsys.readouterr().out


def test_run_command_separates_streams_when_not_live():
    code = "import sys; print('out'); print('err', file=sys.stderr)"
    r = run_command([sys.executable, "-c", code], live=False)
    assert (r.stdout, r.stderr) == ("out\n", "err\n")


def test_pip_ignores_location_env_vars(venv_target, tmp_path, monkeypatch):
    decoy = tmp_path / "decoy"
    decoy.mkdir()
    monkeypatch.setenv("PIP_TARGET", str(decoy))
    monkeypatch.setenv("PIP_USER", "1")
    monkeypatch.setenv("PIP_PREFIX", str(decoy))
    pip = get_installer("pip")
    plan = pip.dry_run(["tabulate==0.9.0"], venv_target, ())
    assert plan.changes == (PlannedChange("tabulate", None, "0.9.0"),)
    pip.install(["tabulate==0.9.0"], venv_target, (), live=False)
    assert installed_versions(venv_target)["tabulate"] == "0.9.0"
    assert (venv_target.site_packages / "tabulate").is_dir()
    assert list(decoy.iterdir()) == []


def test_requirement_after_double_dash_is_never_an_option(venv_target):
    with pytest.raises(InstallerError) as exc:
        get_installer("pip").install(["--no-such-option=1"], venv_target, (), live=False)
    assert "no such option" not in (exc.value.stderr or "").lower()
    assert "--no-such-option=1" in (exc.value.stderr or "")


def test_installer_env_drops_case_insensitively(monkeypatch):
    monkeypatch.setenv("PIP_TARGET", "/x")
    monkeypatch.setenv("KEEP_ME", "1")
    env = installer_env(["pip_target"])
    assert "PIP_TARGET" not in env and env["KEEP_ME"] == "1"
    assert {"PIP_TARGET", "PIP_USER", "PIP_PREFIX", "PIP_ROOT", "PIP_SRC", "PIP_PYTHON"} <= set(PIP_LOCATION_ENV)


def test_installed_versions_reads_parent_pth(venv_target, tmp_path):
    parent = tmp_path / "parent-site"
    (parent / "fake_a-1.0.dist-info").mkdir(parents=True)
    (parent / "fake_a-1.0.dist-info" / "METADATA").write_text("Metadata-Version: 2.1\nName: Fake_A\nVersion: 1.0\n")
    (venv_target.site_packages / "_davos_parent.pth").write_text(f"# comment\n\n{parent}\n")
    assert installed_versions(venv_target) == {"fake-a": "1.0"}


def test_install_target_and_plan():
    t = InstallTarget.running_interpreter()
    assert t.python == Path(sys.executable) and t.kind in ("conda", "interpreter")
    assert "tqdm" in installed_versions(t)
    plan = InstallPlan((PlannedChange("Tabulate", "0.8.10", "0.9.0"), PlannedChange("x_y", None, "1")))
    assert plan.describe() == "tabulate 0.8.10 -> 0.9.0\nx-y (new) -> 1"
    assert not plan.is_noop and InstallPlan(()).is_noop


def test_get_installer_is_cached_and_fallbacks_pinned():
    assert get_installer("pip") is get_installer("pip")
    assert FALLBACKS == {"pip": ("uv",), "uv": ("pip",), "conda": ("mamba", "pip"), "mamba": ("conda", "pip")}


def test_pip_executable_explicit():
    from davos import config

    assert config.pip_executable_explicit is False


def test_pip_ignores_running_in_subprocess_env(venv_target, monkeypatch):
    # with this variable set, pip ignores `--python` and installs into its own environment
    before = parent_version("tabulate") if _has_parent("tabulate") else None
    monkeypatch.setenv("_PIP_RUNNING_IN_SUBPROCESS", "1")
    monkeypatch.setenv("PIP_DRY_RUN", "1")
    pip = get_installer("pip")
    pip.install(["tabulate==0.9.0"], venv_target, (), live=False)
    assert installed_versions(venv_target)["tabulate"] == "0.9.0"
    assert (parent_version("tabulate") if _has_parent("tabulate") else None) == before


def _has_parent(dist: str) -> bool:
    code = "import importlib.metadata, sys; importlib.metadata.version(sys.argv[1])"
    return subprocess.run([sys.executable, "-c", code, dist], capture_output=True, check=False).returncode == 0


def test_force_reinstall_is_a_planned_change(venv_target):
    pip = get_installer("pip")
    pip.install(["tabulate==0.9.0"], venv_target, (), live=False)
    plan = pip.dry_run(["tabulate==0.9.0"], venv_target, ("--force-reinstall",))
    assert plan.changes == (PlannedChange("tabulate", "0.9.0", "0.9.0"),)
    assert not plan.is_noop
    assert plan.describe() == "tabulate 0.9.0 -> 0.9.0 (reinstall)"
    assert pip.dry_run(["tabulate==0.9.0"], venv_target, ()).is_noop


def test_dry_run_with_verbose_option(venv_target):
    plan = get_installer("pip").dry_run(["tabulate==0.9.0"], venv_target, ("-v",))
    assert plan.changes == (PlannedChange("tabulate", None, "0.9.0"),)


def test_dry_run_with_pip_verbose_env(venv_target, monkeypatch):
    monkeypatch.setenv("PIP_VERBOSE", "1")
    plan = get_installer("pip").dry_run(["tabulate==0.9.0"], venv_target, ())
    assert plan.changes == (PlannedChange("tabulate", None, "0.9.0"),)


def test_missing_pip_executable_raises_installer_error(venv_target, tmp_path):
    from davos import config
    from davos.core.installers.pip import PipInstaller

    gone = tmp_path / "pip-gone"
    gone.write_text("#!/bin/sh\n")
    gone.chmod(0o755)
    saved = (config._pip_executable, config._pip_executable_explicit)  # pylint: disable=protected-access
    try:
        config.pip_executable = str(gone)
        gone.unlink()
        with pytest.raises(InstallerError):
            get_installer("pip").install(["tabulate==0.9.0"], venv_target, (), live=False)
        with pytest.raises(InstallerError):
            get_installer("pip").dry_run(["tabulate==0.9.0"], venv_target, ())
        assert not PipInstaller().available()
    finally:
        config._pip_executable, config._pip_executable_explicit = saved  # pylint: disable=protected-access


def test_explicit_pip_executable_is_used(venv_target, tmp_path):
    from davos import config

    wrapper = tmp_path / "my-pip"
    marker = tmp_path / "used-marker"
    wrapper.write_text(f'#!/bin/sh\ntouch "{marker}"\nexec "{sys.executable}" -m pip "$@"\n')
    wrapper.chmod(0o755)
    saved = (config._pip_executable, config._pip_executable_explicit)  # pylint: disable=protected-access
    try:
        config.pip_executable = str(wrapper)
        assert config.pip_executable_explicit is True
        pip = get_installer("pip")
        assert pip.available()
        pip.install(["tabulate==0.9.0"], venv_target, (), live=False)
        assert marker.exists()
        assert installed_versions(venv_target)["tabulate"] == "0.9.0"
    finally:
        config._pip_executable, config._pip_executable_explicit = saved  # pylint: disable=protected-access


def test_version_probe_is_cached():
    from davos.core.installers import pip as pip_module

    get_installer("pip").available()
    assert pip_module._version_cache  # pylint: disable=protected-access


def test_pth_relative_and_import_lines(venv_target):
    rel = venv_target.site_packages / "rel-site"
    (rel / "fake_b-2.0.dist-info").mkdir(parents=True)
    (rel / "fake_b-2.0.dist-info" / "METADATA").write_text("Metadata-Version: 2.1\nName: fake-b\nVersion: 2.0\n")
    (venv_target.site_packages / "_davos_parent.pth").write_text("import os\nimport\tsys\nrel-site\n")
    assert installed_versions(venv_target) == {"fake-b": "2.0"}


def test_run_command_utf8_output(capfd):
    code = "print('caf\\u00e9 \\u2713')"
    assert run_command([sys.executable, "-c", code], live=False).stdout == "café ✓\n"
    assert capfd.readouterr().out == ""
    assert run_command([sys.executable, "-c", code], live=True, env={"LC_ALL": "C"}).stdout == "café ✓\n"
    # live: the command's output is also shown as it arrives
    assert capfd.readouterr().out == "café ✓\n"


# ---------------------------------------------------------------------------
# pip configuration that would install outside the target (Task 12 ruling)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("section, key, value", [
    ("install", "target", None), ("global", "prefix", None), ("install", "root", None),
    ("global", "src", None), ("install", "user", "true"), ("global", "user", "yes"),
])
def test_pip_refuses_location_settings_in_config_file(venv_target, tmp_path, monkeypatch, section, key, value):
    outside = tmp_path / "outside"
    value = str(outside) if value is None else value
    conf = tmp_path / "pip.conf"
    conf.write_text(f"[{section}]\n{key} = {value}\n")
    monkeypatch.setenv("PIP_CONFIG_FILE", str(conf))
    pip = get_installer("pip")
    for call in (lambda: pip.dry_run(["tabulate==0.9.0"], venv_target, ()),
                 lambda: pip.install(["tabulate==0.9.0"], venv_target, (), live=False)):
        with pytest.raises(UnsafeTargetError) as exc:
            call()
        assert f"{section}.{key} = {value}" in str(exc.value) and str(conf) in str(exc.value)
    assert not outside.exists() and installed_versions(venv_target) == {}


def _venv_with_pip(uv: Path, folder: Path, version: str, base: Path | str = sys.executable) -> Path:
    """The python of a fresh venv in `folder`, made from `base`, with pip `version`."""
    venv = folder / "venv"
    subprocess.run([str(uv), "venv", "--python", str(base), str(venv)], check=True, capture_output=True)
    python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    subprocess.run(
        [str(uv), "pip", "install", "--python", str(python), f"pip=={version}"], check=True, capture_output=True
    )
    return python


@pytest.fixture(scope="module")
def pip_26_2_2(tmp_path_factory, uv_exe) -> Path:
    """The python of a fresh venv with pip 26.2.2 (Colab's pin)."""
    return _venv_with_pip(uv_exe, tmp_path_factory.mktemp("pip-26.2.2"), "26.2.2")


def _pip_out(python: Path, args: list[str], **env: str) -> str:
    """stdout of `python -m pip <args>` with no inherited PIP_* variables, plus `env`."""
    full_env = {k: v for k, v in os.environ.items() if not k.startswith("PIP_")} | env
    return subprocess.run(
        [str(python), "-m", "pip", *args], env=full_env, check=True, capture_output=True, text=True
    ).stdout


def test_location_settings_read_files_pip_config_debug_hides(tmp_path, pip_26_2_2):
    """pip 26.2.2 (Colab's pin) runs `pip config debug` as `pip config --user debug` when a
    configuration file sets `[global] user = yes`, so it prints none of that file's settings,
    while `pip install` still applies them; davos reads the listed files itself."""
    conf = tmp_path / "pip.conf"
    conf.write_text("[global]\nuser = yes\n")
    out = _pip_out(pip_26_2_2, ["config", "debug"], PIP_CONFIG_FILE=str(conf))
    assert f"{conf}, exists: True" in out and "global.user" not in out, out  # the pip behavior
    assert location_settings(out) == [("global.user", "yes", str(conf))]


def test_location_settings_pip_config_file_devnull_loads_no_file(tmp_path, pip_26_2_2):
    """Review Important 1: with PIP_CONFIG_FILE=os.devnull pip loads no configuration file
    (it still lists them in `pip config debug`), so a `target` in the site pip.conf isn't applied
    and davos mustn't refuse it."""
    site_conf = pip_26_2_2.parent.parent / "pip.conf"
    site_conf.write_text(f"[global]\ntarget = {tmp_path / 'outside'}\n")
    try:
        applied = _pip_out(pip_26_2_2, ["config", "debug"])
        assert location_settings(applied) == [("global.target", str(tmp_path / "outside"), str(site_conf))]
        out = _pip_out(pip_26_2_2, ["config", "debug"], PIP_CONFIG_FILE=os.devnull)
        assert f"{os.devnull}, exists: True" in out and f"{site_conf}, exists: True" in out, out
        # pip applies nothing from the files (`config list` shows only the variable itself)
        listed = _pip_out(pip_26_2_2, ["config", "list"], PIP_CONFIG_FILE=os.devnull)
        assert listed == f":env:.config-file='{os.devnull}'\n", listed
        assert location_settings(out) == []
    finally:
        site_conf.unlink()


def test_pip_with_config_file_devnull_installs_into_target(venv_target, tmp_path, monkeypatch):
    """Review Important 1, end to end: the target's site pip.conf sets `target`, but
    PIP_CONFIG_FILE=os.devnull makes pip ignore it, so davos installs (into the target)."""
    outside = tmp_path / "outside"
    (venv_target.prefix / "pip.conf").write_text(f"[global]\ntarget = {outside}\n")
    monkeypatch.setenv("PIP_CONFIG_FILE", os.devnull)
    pip = get_installer("pip")
    assert pip.dry_run(["tabulate==0.9.0"], venv_target, ()).changes == (PlannedChange("tabulate", None, "0.9.0"),)
    pip.install(["tabulate==0.9.0"], venv_target, (), live=False)
    assert installed_versions(venv_target)["tabulate"] == "0.9.0"
    assert not outside.exists()


@pytest.mark.parametrize("case", ["user-file", "config-file-set", "isolated"])
def test_pip_user_config_applies_only_when_pip_loads_it(venv_target, tmp_path, monkeypatch, case):
    """pip loads the per-user file only without --isolated and when PIP_CONFIG_FILE doesn't name
    an existing file (pip Configuration.iter_config_files); davos refuses exactly then."""
    home = tmp_path / "home"
    user_conf = home / ".pip" / "pip.conf"  # pip's legacy per-user file, read on every platform but Windows
    user_conf.parent.mkdir(parents=True)
    outside = tmp_path / "outside"
    user_conf.write_text(f"[install]\ntarget = {outside}\n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("PIP_CONFIG_FILE", raising=False)
    args: tuple[str, ...] = ()
    if case == "config-file-set":
        other = tmp_path / "other.conf"
        other.write_text("[global]\ntimeout = 60\n")
        monkeypatch.setenv("PIP_CONFIG_FILE", str(other))
    elif case == "isolated":
        args = ("--isolated",)
    pip = get_installer("pip")
    if case == "user-file":
        with pytest.raises(UnsafeTargetError) as exc:
            pip.dry_run(["tabulate==0.9.0"], venv_target, args)
        assert f"install.target = {outside}" in str(exc.value) and str(user_conf) in str(exc.value)
        assert installed_versions(venv_target) == {}
    else:
        pip.install(["tabulate==0.9.0"], venv_target, args, live=False)
        assert installed_versions(venv_target)["tabulate"] == "0.9.0"
    assert not outside.exists()


def test_pip_refuses_location_settings_in_target_site_config(venv_target, tmp_path):
    # the target environment's own pip.conf (pip's "site" configuration) is
    # read because pip runs with `--python <target>`
    outside = tmp_path / "outside"
    (venv_target.prefix / "pip.conf").write_text(f"[global]\ntarget = {outside}\n")
    with pytest.raises(UnsafeTargetError, match="global.target"):
        get_installer("pip").dry_run(["tabulate==0.9.0"], venv_target, ())
    assert not outside.exists()


def test_pip_keeps_other_configuration(venv_target, tmp_path, monkeypatch):
    # davos does not isolate pip's configuration: index and timeout settings stay
    conf = tmp_path / "pip.conf"
    conf.write_text("[global]\nindex-url = https://pypi.org/simple\ntimeout = 60\n[install]\nuser = false\n")
    monkeypatch.setenv("PIP_CONFIG_FILE", str(conf))
    pip = get_installer("pip")
    assert pip.dry_run(["tabulate==0.9.0"], venv_target, ()).changes == (PlannedChange("tabulate", None, "0.9.0"),)
    pip.install(["tabulate==0.9.0"], venv_target, (), live=False)
    assert installed_versions(venv_target)["tabulate"] == "0.9.0"


def test_plan_with_version_known_after_install():
    plan = InstallPlan((PlannedChange("probe", None, None), PlannedChange("tabulate", "0.8.10", None)))
    assert plan.describe() == ("probe (new) -> (version known after install)\n"
                               "tabulate 0.8.10 -> (version known after install)")


@pytest.mark.parametrize("kind", ["venv", "conda"])
def test_pip_editable_vcs_checkout_goes_into_the_target(kind, venv_target, conda_target, tmp_path, monkeypatch):
    """pip's default checkout directory outside a virtualenv (e.g. a conda env) is `<cwd>/src`."""
    target = venv_target if kind == "venv" else conda_target("conda", "editable-vcs")
    repo = git_project(tmp_path, "davos_pip_vcs_probe")
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    pip = get_installer("pip")
    args = ("--editable", f"git+{repo.as_uri()}#egg=davos-pip-vcs-probe")
    assert [c.name for c in pip.dry_run([], target, args).changes] == ["davos-pip-vcs-probe"]
    pip.install([], target, args, live=False)
    assert (target.prefix / "src" / "davos-pip-vcs-probe" / "davos_pip_vcs_probe" / "__init__.py").is_file()
    assert installed_versions(target, own_only=True)["davos-pip-vcs-probe"] == "0.1"
    assert list(cwd.iterdir()) == []


@pytest.mark.parametrize("version", [str(MIN_PIP_VERSION), "24.2", "26.3.1"])
def test_pips_python_setting_in_a_conda_project_with_old_and_new_pip(
    version, uv_exe, conda_target, tmp_path, monkeypatch
):  # R29-F2
    """Each pip ignores the setting because of its own variable; without that, davos's check stops it."""
    from davos import config

    (tmp_path / "pip").mkdir()
    (tmp_path / "other").mkdir()
    target = conda_target("conda", "pips-python-setting-versions")
    # (with the target's Python 3.11: pip 22.3 doesn't run with Python 3.12)
    pip_python = _venv_with_pip(uv_exe, tmp_path / "pip", version, target.python)
    other_python = _venv_with_pip(uv_exe, tmp_path / "other", version, target.python)
    other = other_python.parents[1]
    (target.site_packages / "_davos_parent.pth").write_text(f"{sysconfig.get_path('purelib')}\n")
    name = f"davos_probe_{version.replace('.', '_')}"
    wheel = local_wheel(tmp_path / "wheels", name)
    conf = tmp_path / "pip.conf"
    conf.write_text(f"[global]\npython = {other_python}\nno-index = true\n")
    monkeypatch.setenv("PIP_CONFIG_FILE", str(conf))
    monkeypatch.setattr(config, "_pip_executable", str(pip_python.with_name("pip" + (".exe" * (os.name == "nt")))))
    monkeypatch.setattr(config, "_pip_executable_explicit", True)
    pip = PipInstaller()
    assert pip._version()[0] == Version(version)
    before = tree_state(other)
    cmd = pip._command([str(wheel)], target, (), [])
    runner = cmd.index(_VENV_RUNNER)
    variable = 'os.environ["_PIP_RUNNING_IN_SUBPROCESS"] = "1"\n'
    assert variable in _VENV_RUNNER
    unaware = [*cmd[:runner], _VENV_RUNNER.replace(variable, ""), *cmd[runner + 1:]]
    with pytest.raises(InstallerError, match="davos stopped pip: it was about to run with") as exc:
        pip._run(unaware, live=False)
    assert str(other_python) in str(exc.value)
    assert tree_state(other) == before and name.replace("_", "-") not in installed_versions(target, own_only=True)
    assert [c.new_version for c in pip.dry_run([str(wheel)], target, ()).changes] == ["1.0"]
    pip.install([str(wheel)], target, (), live=False)
    assert installed_versions(target, own_only=True)[name.replace("_", "-")] == "1.0"
    assert tree_state(other) == before
