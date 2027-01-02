"""CondaInstaller / MambaInstaller against real conda and mamba environments from conda-forge."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path, PurePath

import pytest
from packaging.version import Version

from davos.core.exceptions import InstallerError, OnionArgumentError, UnsafeTargetError
from davos.core.installers import _INSTALLER_CLASSES, get_installer
from davos.core.installers.base import (
    Installer,
    InstallTarget,
    PlannedChange,
    _python_relative_path,
    installer_env,
    same_path,
)
from davos.core.installers.conda import (
    CONDA_DROP_ENV,
    conda_root_prefix,
    find_conda,
    parse_conda_version,
)
from davos.core.installers.specs import conda_to_pep440

from .helpers import local_conda_channel

CF = ("--channel", "conda-forge", "--override-channels")


def _tabulate_metas(target: InstallTarget) -> list[Path]:
    return list((target.prefix / "conda-meta").glob("tabulate-*.json"))


@pytest.mark.parametrize(
    ("spec", "pep440"),
    [
        ("numpy", "numpy"),
        ("numpy=1.26", "numpy==1.26.*"),
        ("numpy=1.26.4=py311h1", "numpy==1.26.4.*"),
        ("numpy==1.26.4", "numpy==1.26.4"),
        ("numpy>=1.26,<2", "numpy<2,>=1.26"),
        ("numpy~=1.26", "numpy~=1.26"),
        ("numpy=1.26.*", "numpy==1.26.*"),
        ("conda-forge::numpy=1.26", "numpy==1.26.*"),
        ("python-dateutil=2.8", "python-dateutil==2.8.*"),
    ],
)
def test_conda_to_pep440(spec, pep440):
    assert str(conda_to_pep440(spec)) == pep440


@pytest.mark.parametrize(
    "spec",
    ["numpy[version='>=1']", "numpy=1.2|1.3", "numpy 1.2", "numpy >=1.2", "=1.2", "numpy=1.2=b=c"],
)
def test_conda_to_pep440_rejects(spec):
    with pytest.raises(OnionArgumentError, match="cannot be used in an onion comment"):
        conda_to_pep440(spec)


def test_parse_conda_version():
    assert parse_conda_version("conda 26.9.4\n") == Version("26.9.4")
    assert parse_conda_version("2.9.0\n") == Version("2.9.0")
    with pytest.raises(ValueError, match="version"):
        parse_conda_version("nothing here")


@pytest.mark.parametrize("flavor", ["conda", "mamba"])
def test_find_conda_and_root_prefix(flavor, request):
    exe = request.getfixturevalue(f"{flavor}_exe")
    assert find_conda(flavor) == exe
    root = conda_root_prefix(exe)
    assert (root / "conda-meta").is_dir()
    assert get_installer(flavor).available()


def test_find_conda_prefers_the_environment_variable(conda_exe, monkeypatch, tmp_path):
    fake = tmp_path / "my-conda"
    fake.write_text("")
    monkeypatch.setenv("CONDA_EXE", str(fake))
    assert find_conda("conda") == fake
    monkeypatch.setenv("CONDA_EXE", str(tmp_path / "missing"))
    assert find_conda("conda") != tmp_path / "missing"


def test_conda_unavailable_reason(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.delenv("CONDA_EXE", raising=False)
    monkeypatch.delenv("MAMBA_EXE", raising=False)
    assert get_installer("conda").unavailable_reason() == "conda executable not found"
    with pytest.raises(InstallerError, match="mamba executable not found"):
        get_installer("mamba").dry_run(["tabulate"], InstallTarget.from_prefix(tmp_path, "conda"), ())


@pytest.mark.parametrize("flavor", ["conda", "mamba"])
def test_conda_dry_run_then_install(flavor, conda_target):
    inst, target = get_installer(flavor), conda_target(flavor)
    assert PlannedChange("tabulate", None, "0.9.0") in inst.dry_run(["tabulate=0.9.0"], target, CF).changes
    assert not _tabulate_metas(target)
    inst.install(["tabulate=0.9.0"], target, CF, live=False)
    assert list((target.prefix / "conda-meta").glob("tabulate-0.9.0-*.json"))
    assert inst.dry_run(["tabulate=0.9.0"], target, CF).is_noop


@pytest.mark.parametrize("flavor", ["conda", "mamba"])
def test_conda_refuses_the_real_base_environment(flavor, conda_exe, request):
    # Only `dry_run` is ever pointed at the real base: it cannot modify it even if the guard regressed.
    request.getfixturevalue(f"{flavor}_exe")
    base = InstallTarget.from_prefix(conda_root_prefix(conda_exe), "conda")
    with pytest.raises(UnsafeTargetError, match="base environment"):
        get_installer(flavor).dry_run(["tabulate"], base, CF)


@pytest.mark.parametrize("flavor", ["conda", "mamba"])
def test_conda_refuses_base_spelled_with_other_case(flavor, conda_exe, request):
    request.getfixturevalue(f"{flavor}_exe")
    root = conda_root_prefix(conda_exe)
    swapped = Path(str(root).swapcase())
    try:
        same = swapped != root and os.path.samefile(swapped, root)
    except OSError:
        same = False
    if not same:
        pytest.skip("the filesystem is case-sensitive: a differently cased base path is another path")
    with pytest.raises(UnsafeTargetError, match="base environment"):
        get_installer(flavor).dry_run(["tabulate"], InstallTarget.from_prefix(swapped, "conda"), CF)


@pytest.mark.parametrize("flavor", ["conda", "mamba"])
def test_conda_install_refuses_the_real_base_environment(flavor, conda_exe, request):
    """The requirement cannot be solved: were the guard ever to regress, the tool would fail and change nothing."""
    request.getfixturevalue(f"{flavor}_exe")
    base = InstallTarget.from_prefix(conda_root_prefix(conda_exe), "conda")
    with pytest.raises(UnsafeTargetError, match="base environment"):
        get_installer(flavor).install(["davos-no-such-package-0123"], base, CF, live=False)


@pytest.mark.parametrize("flavor", ["conda", "mamba"])
def test_conda_refuses_non_conda_targets(flavor, venv_target, request):
    request.getfixturevalue(f"{flavor}_exe")  # a venv holds nothing a guard failure could damage
    inst = get_installer(flavor)
    with pytest.raises(UnsafeTargetError, match="not a conda environment"):
        inst.dry_run(["tabulate"], venv_target, CF)
    with pytest.raises(UnsafeTargetError, match="not a conda environment"):
        inst.install(["tabulate"], venv_target, CF, live=False)


@pytest.mark.parametrize("flavor", ["conda", "mamba"])
def test_conda_refuses_python_change(flavor, conda_target):
    with pytest.raises(UnsafeTargetError, match="would change the Python interpreter"):
        get_installer(flavor).dry_run(["python=3.12"], conda_target(flavor), CF)


@pytest.mark.parametrize("flavor", ["conda", "mamba"])
def test_conda_install_pins_the_targets_python(flavor, conda_target):
    target = conda_target(flavor, "pin")
    inst = get_installer(flavor)
    # a normal install still works with the pin ...
    inst.install(["tabulate=0.9.0"], target, CF, live=False)
    assert _tabulate_metas(target)
    # ... and an install that would move Python is refused by the solver, not carried out
    with pytest.raises(InstallerError):
        inst.install(["python=3.12"], target, CF, live=False)
    assert list((target.prefix / "conda-meta").glob("python-3.11.*.json"))
    assert not list((target.prefix / "conda-meta").glob("python-3.12.*.json"))


@pytest.mark.parametrize("flavor", ["conda", "mamba"])
def test_conda_unsatisfiable_request_raises_with_the_reason(flavor, conda_target):
    with pytest.raises(InstallerError) as exc:
        get_installer(flavor).dry_run(["davos-no-such-package-0123"], conda_target(flavor), CF)
    text = str(exc.value)
    assert "davos-no-such-package-0123" in text
    assert "log_history" not in text and '"success"' not in text  # the reason, not the raw JSON


def test_conda_avail_is_a_read_only_bool():
    from davos import config
    from davos.core.exceptions import DavosConfigError

    found = find_conda("conda") is not None or find_conda("mamba") is not None
    assert config.conda_avail is found
    with pytest.raises(DavosConfigError, match="read-only"):
        config.conda_avail = not found


@pytest.mark.parametrize("flavor", ["conda", "mamba"])
def test_conda_requirement_after_double_dash_is_not_an_option(flavor, conda_target):
    # Without `--`, `--dry-run` would be taken as an option and nothing would be installed (exit 0).
    target = conda_target(flavor, "double-dash")
    with pytest.raises(InstallerError):
        get_installer(flavor).install(["tabulate=0.9.0", "--dry-run"], target, CF, live=False)
    assert not _tabulate_metas(target)


@pytest.mark.parametrize("flavor", ["conda", "mamba"])
def test_conda_relative_prefix_is_made_absolute(flavor, conda_target, monkeypatch):
    # mamba reads a relative `--prefix` as an environment name
    target = conda_target(flavor, "relative")
    monkeypatch.chdir(target.prefix.parent)
    relative = InstallTarget(
        python=target.python,
        prefix=Path(target.prefix.name),
        site_packages=target.site_packages,
        kind="conda",
    )
    plan = get_installer(flavor).dry_run(["tabulate=0.9.0"], relative, CF)
    assert PlannedChange("tabulate", None, "0.9.0") in plan.changes


@pytest.mark.parametrize("flavor", ["conda", "mamba"])
def test_conda_ignores_redirecting_and_noop_env_vars(flavor, conda_target, monkeypatch, request):
    """Real tools, a decoy environment as every redirect target (see the comment on CONDA_DROP_ENV)."""
    exe = request.getfixturevalue(f"{flavor}_exe")
    target, decoy = conda_target(flavor, "env-target"), conda_target(flavor, "env-decoy")
    noop = f"{flavor.upper()}_DOWNLOAD_ONLY"
    # proof that the variable matters: with it, the raw tool exits 0 and installs nothing
    raw = [str(exe), "install", "--prefix", str(target.prefix), "--yes", *CF, "--", "tabulate=0.9.0"]
    subprocess.run(raw, check=True, capture_output=True, env={**os.environ, noop: "true"})
    assert not _tabulate_metas(target)
    for var in CONDA_DROP_ENV:
        value = "true" if var.endswith(("_ONLY", "_RUN", "_JSON")) else str(decoy.prefix)
        monkeypatch.setenv(var, value)
    inst = get_installer(flavor)
    assert PlannedChange("tabulate", None, "0.9.0") in inst.dry_run(["tabulate=0.9.0"], target, CF).changes
    inst.install(["tabulate=0.9.0"], target, CF, live=False)
    assert _tabulate_metas(target)
    assert not _tabulate_metas(decoy)


@pytest.mark.parametrize("flavor", ["conda", "mamba"])
def test_conda_prefix_wins_over_rc_file(flavor, conda_target, monkeypatch, tmp_path, request):
    """A CONDARC naming other environment locations does not move an install (verified, not assumed)."""
    request.getfixturevalue(f"{flavor}_exe")
    target, decoy = conda_target(flavor, "rc-target"), conda_target(flavor, "rc-decoy")
    rc = tmp_path / "condarc.yml"
    rc.write_text(
        f"envs_dirs: ['{(tmp_path / 'decoy-envs').as_posix()}']\n"
        f"default_activation_env: '{decoy.prefix.as_posix()}'\n"
        f"pkgs_dirs: ['{(tmp_path / 'decoy-pkgs').as_posix()}']\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("CONDARC", str(rc))
    inst = get_installer(flavor)
    inst.install(["tabulate=0.9.0"], target, CF, live=False)
    assert _tabulate_metas(target)
    assert not _tabulate_metas(decoy)
    assert not (tmp_path / "decoy-envs").exists()


@pytest.mark.parametrize("flavor", ["conda", "mamba"])
def test_conda_settings_reach_nothing_outside_the_target(
    flavor, conda_target, monkeypatch, tmp_path, request, capfd
):  # R29-F2
    """No menu shortcuts, and the installed files name the target, whatever .condarc and the variables say."""
    request.getfixturevalue(f"{flavor}_exe")
    target, decoy = conda_target(flavor, "rc-target"), conda_target(flavor, "rc-decoy")
    rc = tmp_path / "condarc.yml"
    rc.write_text(f"shortcuts: true\ntarget_prefix_override: '{decoy.prefix.as_posix()}'\n", encoding="utf-8")
    monkeypatch.setenv("CONDARC", str(rc))
    monkeypatch.setenv("CONDA_PKGS_DIRS", str(tmp_path / "pkgs"))
    monkeypatch.setenv("CONDA_TARGET_PREFIX_OVERRIDE", str(decoy.prefix))
    monkeypatch.setenv("MAMBA_RELOCATE_PREFIX", str(decoy.prefix))
    for var in ("CONDA_SHORTCUTS", "MAMBA_SHORTCUTS"):
        monkeypatch.setenv(var, "true")
    inst = get_installer(flavor)
    exe = find_conda(flavor)
    show = ["config", "--show"] if flavor == "conda" else ["config", "list"]
    shown = inst._run([str(exe), *show, "shortcuts"], live=False, set_env=inst._subprocess_env(None)).stdout
    assert shown.split()[:2] == ["shortcuts:", "False" if flavor == "conda" else "false"]
    channel = local_conda_channel(tmp_path / "channel")
    args = ("--override-channels", "--channel", channel, "--no-deps", "-vvvv")
    capfd.readouterr()
    inst.install(["davos-conda-probe"], target, args, live=True)
    log = "".join(capfd.readouterr())
    if flavor == "conda":  # (the line that names the script comes from the same code, at the same level)
        assert "creating python entry point" in log and "making menu" not in log
    script = target.prefix / ("Scripts/davos-conda-probe.exe" if os.name == "nt" else "bin/davos-conda-probe")
    ran_in = subprocess.run([str(script)], capture_output=True, text=True, check=True).stdout.strip()
    assert same_path(ran_in, target.prefix)
    written = (target.prefix / "share" / "davos-conda-probe.txt").read_text(encoding="utf-8")
    assert same_path(written, target.prefix)


def test_every_registered_installer_drops_something():
    for name in _INSTALLER_CLASSES:
        drop = get_installer(name).drop_env
        assert drop
        assert all(v and v == v.upper() for v in drop)
    assert get_installer("mamba").drop_env == get_installer("conda").drop_env == CONDA_DROP_ENV
    assert set(installer_env(["PATH"])) == {k for k in os.environ if k.upper() != "PATH"}


def test_an_installer_without_drop_env_is_refused_at_class_creation():
    with pytest.raises(TypeError, match="drop_env"):

        class Forgetful(Installer):  # pylint: disable=unused-variable
            name = "pip"

    with pytest.raises(TypeError, match="drop_env"):

        class Empty(Installer):  # pylint: disable=unused-variable
            name = "pip"
            drop_env = ()

    with pytest.raises(TypeError, match="drop_env"):

        class Emptied(get_installer("conda").__class__):  # pylint: disable=unused-variable
            drop_env = ()

    with pytest.raises(TypeError, match="drop_env"):

        class NotStrings(Installer):  # pylint: disable=unused-variable
            name = "pip"
            drop_env = ("A", 1)  # type: ignore[assignment]


@pytest.mark.parametrize(
    ("kind", "os_name", "expected"),
    [
        ("conda", "nt", PurePath("python.exe")),
        ("venv", "nt", PurePath("Scripts", "python.exe")),
        ("conda", "posix", PurePath("bin", "python")),
        ("venv", "posix", PurePath("bin", "python")),
    ],
)
def test_python_relative_path(kind, os_name, expected):
    assert _python_relative_path(kind, os_name) == expected


def test_from_prefix_python_is_the_real_interpreter(conda_target):
    target = conda_target("conda")
    out = subprocess.run(
        [str(target.python), "-c", "import sys; print(sys.prefix)"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert Path(out).resolve() == target.prefix.resolve()
