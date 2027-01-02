"""The engine pipeline behind `davos.smuggle()`: real installs into real Projects."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import zipapp
from importlib import metadata
from pathlib import Path

import pytest

from davos.core.engine import _check_landed, find_conflicts, is_satisfied
from davos.core.exceptions import TheNightIsDarkAndFullOfErrors, UnsafeTargetError
from davos.core.installers import get_installer
from davos.core.installers.base import InstallPlan, PlannedChange
from davos.core.onion import Onion

from .helpers import create_conda_env, git_project, local_wheel, parent_version, run_installer, tree_state


def test_function_installs_into_script_project(run_script, tmp_path):
    r = run_script("import davos\nm = davos.smuggle('tabulate', 'pip: tabulate==0.9.0')\n"
                   "print(m.__version__); print(m.__file__); print(davos.config.project.name)")
    version, file, name = r.stdout.strip().splitlines()[-3:]
    assert version == "0.9.0" and file.startswith(str(tmp_path / "davos-home" / "projects"))
    assert name == str((tmp_path / "script.py").resolve())


def test_running_environment_untouched(run_script):
    before = parent_version("tqdm")
    assert run_script("import davos\ndavos.smuggle('tqdm', 'pip: tqdm==4.66.4')").returncode == 0
    assert parent_version("tqdm") == before


def test_second_run_installs_nothing(run_script):
    code = "import davos\ndavos.smuggle('tabulate', 'pip: tabulate==0.9.0')"
    assert "Successfully installed tabulate-0.9.0" in run_script(code).stdout
    assert "Successfully installed" not in run_script(code).stdout


def test_conflict_with_imported_package(run_script):
    r = run_script("import tqdm, davos\nfrom davos.core.exceptions import ImportedPackageConflictError\n"
                   "try:\n    davos.smuggle('tqdm', 'pip: tqdm==4.66.4')\n"
                   "except ImportedPackageConflictError as e:\n    print('CONFLICT', e.conflicts[0])\n"
                   "p = davos.config.project\nprint(dict(p.installed_packages).get('tqdm') if p.env_exists() else None)")
    v = metadata.version("tqdm")
    assert f"CONFLICT PlannedChange(name='tqdm', old_version='{v}', new_version='4.66.4')" in r.stdout
    assert r.stdout.strip().splitlines()[-1] == "None"


@pytest.mark.parametrize(
    ("code", "advice"),
    [
        # imported after davos: smuggling first is possible
        ("import davos\nimport tqdm\nname, onion = 'tqdm', 'pip: tqdm==4.66.4'\n",
         "Restart the interpreter, or smuggle this before importing tqdm."),
        # imported by davos itself while `import davos` ran
        ("import davos\nname, onion = 'packaging', 'pip: packaging==24.0'\n",
         "packaging was imported before davos was (by davos itself, IPython, or code that ran first), "
         "so it can't be smuggled before importing packaging: change packaging in the environment that "
         "runs this code."),
    ],
)
def test_conflict_message_advice(run_script, code, advice):
    r = run_script(code + "from davos.core.exceptions import ImportedPackageConflictError\n"
                   "try:\n    davos.smuggle(name, onion)\n"
                   "except ImportedPackageConflictError as e:\n    print('MESSAGE', e)\n")
    assert r.returncode == 0, r.stderr
    assert "MESSAGE" in r.stdout and advice in r.stdout, r.stdout
    other = "smuggle this before importing" if "Restart" not in advice else "was imported before davos was"
    assert other not in r.stdout


def test_find_conflicts_same_version_is_not_conflict():
    import tqdm  # noqa: F401  (loaded in this process at the kernel-requirements version)
    v = metadata.version("tqdm")
    assert find_conflicts(InstallPlan((PlannedChange("tqdm", None, v),))) == ()
    assert find_conflicts(InstallPlan((PlannedChange("tqdm", v, "4.66.4"),))) == (PlannedChange("tqdm", v, "4.66.4"),)


def test_bare_smuggle_does_not_overwrite_cache_key(run_script):
    r = run_script("import davos\ndavos.smuggle('tabulate', 'pip: tabulate==0.9.0')\ndavos.smuggle('tabulate')\n"
                   "print(davos.config.smuggled['tabulate'])")
    assert r.stdout.strip().splitlines()[-1] == "pip;tabulate==0.9.0"


def test_is_satisfied_cases():
    v = metadata.version("tqdm")
    assert is_satisfied(Onion.bare("os"))                                       # stdlib
    assert is_satisfied(Onion.parse(f"pip: tqdm=={v}"))                         # matching version
    assert not is_satisfied(Onion.parse("pip: tqdm==0.0.1"))                    # non-matching version
    for opt in ("--force-reinstall", "--ignore-installed", "--upgrade"):
        assert not is_satisfied(Onion.parse(f"pip: {opt} tqdm=={v}"))           # force options
    assert not is_satisfied(Onion.parse("pip: git+https://github.com/ContextLab/davos.git#egg=davos"))   # VCS never satisfied


def test_editable_install_is_importable(run_script, tmp_path):
    src = tmp_path / "src"; (src / "davos_editable_probe").mkdir(parents=True)
    (src / "davos_editable_probe" / "__init__.py").write_text("VALUE = 7\n")
    (src / "pyproject.toml").write_text('[project]\nname = "davos-editable-probe"\nversion = "0.1"\n'
                                        '[build-system]\nrequires = ["setuptools>=77"]\nbuild-backend = "setuptools.build_meta"\n')
    r = run_script(f"import davos\nm = davos.smuggle('davos_editable_probe', 'pip: -e {src}')\nprint(m.VALUE)")
    assert r.stdout.strip().splitlines()[-1] == "7"                              # needs refresh_site() after install (F11a)


def test_cache_hit_skips_resolution(run_script):
    # without its metadata, tabulate is not installed: looking it up again would install it again. (Its own files stay: a
    # module whose files are gone is an error, see test_stale_modules.py.)
    r = run_script("import shutil, davos\ndavos.smuggle('tabulate', 'pip: tabulate==0.9.0 -v')\n"
                   "info = davos.config.project.site_packages_dir / 'tabulate-0.9.0.dist-info'\n"
                   "shutil.rmtree(info)\n"
                   "davos.smuggle('tabulate', 'pip: --verbose tabulate==0.9.0')\n"
                   "print(info.exists(), davos.config.smuggled['tabulate'])")
    assert r.stdout.strip().splitlines()[-1] == "False pip;tabulate==0.9.0;--verbose", r.stderr


def test_dist_name_differs_from_import_name(run_script):
    # 2.8.2 differs from the python-dateutil that jupyter_client pulls into .venv, so run 1 must install
    code = "import davos\nprint(davos.smuggle('dateutil', 'pip: python-dateutil==2.8.2').__name__)"
    first = run_script(code)
    assert "Successfully installed" in first.stdout and first.stdout.strip().endswith("dateutil")
    assert "Successfully installed" not in run_script(code).stdout


def test_onion_with_quotes_extras_and_operators(scratch_venv, run_script):
    # scratch_venv has no wcwidth (the .venv has it via IPython), so the extra must land in the Project
    r = run_script("import davos\nm = davos.smuggle('tabulate', \"pip: 'tabulate[widechars]>=0.8,<0.10'\")\n"
                   "print(m.__version__, [n for n, _ in davos.config.project.installed_packages])", python=scratch_venv)
    assert r.stdout.strip().splitlines()[-1] == "0.9.0 ['tabulate', 'wcwidth']"


def test_fallback_pip_to_uv_without_pip(uv_exe, plain_venv, run_script):
    r = run_script("import davos\nprint(davos.smuggle('tabulate', 'pip: tabulate==0.9.0').__version__)", python=plain_venv)
    assert r.stdout.strip().endswith("0.9.0") and "InstallerFallbackWarning" in r.stderr


def test_fallback_refused_when_options_present(plain_venv, run_script):
    r = run_script("import davos\ndavos.smuggle('tabulate', 'pip: --no-deps tabulate==0.9.0')", python=plain_venv)
    assert "InstallerUnavailableError" in r.stderr and "--no-deps" in r.stderr


def test_no_installer_available(plain_venv, run_script):
    r = run_script("import davos\ndavos.smuggle('tabulate')", python=plain_venv, env={"PATH": ""})
    assert "InstallerUnavailableError" in r.stderr and "pip" in r.stderr and "uv" in r.stderr


def test_install_with_unusable_home_raises(run_script, tmp_path):
    bad = tmp_path / "f"; bad.write_text("")
    r = run_script("import davos\ndavos.smuggle('tabulate', 'pip: tabulate==0.9.0')", env={"DAVOS_HOME": str(bad)})
    assert "ProjectEnvironmentError" in r.stderr and str(bad) in r.stderr


def test_projects_off_install_after_opt_in(scratch_venv, run_script):
    r = run_script("import davos\ndavos.config.allow_outside_project = True\ndavos.project = None\n"
                   "print(davos.smuggle('tabulate', 'pip: tabulate==0.9.0').__file__)", python=scratch_venv)
    assert r.stdout.strip().splitlines()[-1].startswith(str(Path(scratch_venv).parents[1]))


def test_submodule_and_top_level():
    import os, davos
    assert davos.smuggle("os.path") is os.path and davos.smuggle("os.path", top_level=True) is os


def test_smuggle_davos_raises():
    import davos
    with pytest.raises(TheNightIsDarkAndFullOfErrors):
        davos.smuggle("davos")


def test_bubbles_setting_exists_and_is_inert(run_script):
    r = run_script("import davos\ndavos.config.bubbles = False\nprint(davos.config.bubbles, type(davos.core.loaders.get_loader()).__name__)")
    assert r.stdout.strip() == "False UnbubbledLoader"


# ---------------------------------------------------------------------------
# carried from earlier task reviews
# ---------------------------------------------------------------------------


def test_uv_reinstall_of_imported_dependency_is_not_a_conflict(uv_exe, run_script):
    # uv does not see the parent environment through `_davos_parent.pth`, so its
    # plan for python-dateutil also lists six at the parent's (already imported)
    # version; that reinstall must not count as a conflict
    six_version = metadata.version("six")
    r = run_script("import six, davos\n"
                   "m = davos.smuggle('dateutil', 'uv: python-dateutil==2.8.2')\n"
                   "from importlib import metadata\n"
                   "print(metadata.version('python-dateutil'), six.__version__, m.__file__)")
    assert r.returncode == 0, r.stderr
    version, six_loaded, file = r.stdout.strip().splitlines()[-1].split()
    assert (version, six_loaded) == ("2.8.2", six_version)
    assert "davos-home" in file


def test_failed_dry_run_reports_the_installers_reason(run_script):
    r = run_script("import davos\ndavos.smuggle('tabulate', 'pip: tabulate==0.0.0.999')")
    assert r.returncode != 0
    assert "InstallerError" in r.stderr
    assert "No matching distribution found for tabulate==0.0.0.999" in r.stderr


def test_failed_uv_dry_run_reports_the_installers_reason(uv_exe, run_script):
    r = run_script("import davos\ndavos.smuggle('tabulate', 'uv: tabulate==0.0.0.999')")
    assert r.returncode != 0
    assert "InstallerError" in r.stderr
    assert "tabulate==0.0.0.999" in r.stderr and "unsatisfiable" in r.stderr


def test_pip_config_that_installs_outside_the_project_is_refused_first(run_script, tmp_path):
    # `target` in a pip configuration file (not an environment variable davos
    # can drop) would move the install out of the Project: refused before
    # pip writes anything
    outside = tmp_path / "outside"
    conf = tmp_path / "pip.conf"
    conf.write_text(f"[install]\ntarget = {outside}\n")
    r = run_script("import davos\ntry:\n    davos.smuggle('tabulate', 'pip: tabulate==0.9.0')\n"
                   "finally:\n    p = davos.config.project\n"
                   "    print(dict(p.installed_packages).get('tabulate') if p.env_exists() else None)\n",
                   env={"PIP_CONFIG_FILE": str(conf)})
    assert "UnsafeTargetError" in r.stderr and f"install.target = {outside}" in r.stderr and str(conf) in r.stderr
    assert r.stdout.strip().splitlines()[-1] == "None"
    assert not outside.exists()


def test_check_landed_names_what_is_missing(venv_target):
    # the backstop after every install, on a real environment
    pip = get_installer("pip")
    pip.install(["tabulate==0.9.0"], venv_target, (), live=False)
    _check_landed(pip, InstallPlan((PlannedChange("tabulate", None, "0.9.0"),)), venv_target)
    _check_landed(pip, InstallPlan((PlannedChange("tabulate", None, None),)), venv_target)  # presence only
    with pytest.raises(UnsafeTargetError) as exc:
        _check_landed(pip, InstallPlan((PlannedChange("tabulate", None, "0.8.10"),
                                        PlannedChange("wcwidth", None, None))), venv_target)
    assert "tabulate 0.8.10, wcwidth is not installed" in str(exc.value)


def _local_project(root: Path, name: str) -> Path:
    src = root / f"{name}-src"
    (src / name).mkdir(parents=True)
    (src / name / "__init__.py").write_text("VALUE = 7\n")
    (src / "pyproject.toml").write_text(f'[project]\nname = "{name.replace("_", "-")}"\nversion = "0.1"\n'
                                        '[build-system]\nrequires = ["setuptools>=77"]\n'
                                        'build-backend = "setuptools.build_meta"\n')
    return src


def test_uv_editable_install_is_importable(uv_exe, run_script, tmp_path):
    # uv's dry run has no version for an editable requirement
    src = _local_project(tmp_path, "davos_uv_editable_probe")
    r = run_script(f"import davos\nm = davos.smuggle('davos_uv_editable_probe', 'uv: -e {src}')\n"
                   "print(m.VALUE, m.__file__)")
    assert r.returncode == 0, r.stderr
    value, file = r.stdout.strip().splitlines()[-1].split()
    assert value == "7" and file == str(src / "davos_uv_editable_probe" / "__init__.py")


def test_uv_local_path_install_is_importable(uv_exe, run_script, tmp_path):
    # ... nor for a local path
    src = _local_project(tmp_path, "davos_uv_path_probe")
    r = run_script(f"import davos\nm = davos.smuggle('davos_uv_path_probe', 'uv: {src}')\n"
                   "print(m.VALUE, m.__file__)")
    assert r.returncode == 0, r.stderr
    value, file = r.stdout.strip().splitlines()[-1].split()
    assert value == "7" and file.startswith(str(tmp_path / "davos-home" / "projects"))


def test_unknown_new_version_of_imported_package_is_a_conflict():
    import tqdm  # noqa: F401
    v = metadata.version("tqdm")
    assert find_conflicts(InstallPlan((PlannedChange("tqdm", v, None),))) == (PlannedChange("tqdm", v, None),)
    assert find_conflicts(InstallPlan((PlannedChange("davos-not-imported-probe", None, None),))) == ()


def test_namespace_package_counts_only_where_the_dist_is_installed(run_script, tmp_path):
    # `nspkg` is a namespace package imported from dir1 (dist nsa 1.0). nsc's
    # metadata (dir3) also claims `nspkg`, but no portion of the imported
    # namespace comes from dir3, so changing nsc changes nothing imported.
    portion = tmp_path / "dir1" / "nspkg"
    portion.mkdir(parents=True)
    (portion / "a.py").write_text("")
    for root, dist in ((tmp_path / "dir1", "nsa"), (tmp_path / "dir3", "nsc")):
        info = root / f"{dist}-1.0.dist-info"
        info.mkdir(parents=True)
        (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {dist}\nVersion: 1.0\n")
        (info / "top_level.txt").write_text("nspkg\n")
    r = run_script(f"import sys\nsys.path[:0] = [{str(tmp_path / 'dir1')!r}, {str(tmp_path / 'dir3')!r}]\n"
                   "import nspkg.a\n"
                   "from davos.core.engine import find_conflicts\n"
                   "from davos.core.installers.base import InstallPlan, PlannedChange\n"
                   "print(find_conflicts(InstallPlan((PlannedChange('nsc', None, '2.0'),))))\n"
                   "print(find_conflicts(InstallPlan((PlannedChange('nsa', '1.0', '2.0'),))))")
    assert r.stdout.strip().splitlines()[-2:] == [
        "()", "(PlannedChange(name='nsa', old_version='1.0', new_version='2.0'),)"], r.stderr


# ---------------------------------------------------------------------------
# Task 12 fix round 1
# ---------------------------------------------------------------------------


def test_check_landed_ignores_parent_visible_packages(venv_target, tmp_path):
    # a package the target only sees through `_davos_parent.pth` (as pip's
    # `user = true` would leave it in the user site) was not installed into it
    parent = tmp_path / "parent-site"
    info = parent / "fake_a-1.0.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: fake-a\nVersion: 1.0\n")
    (venv_target.site_packages / "_davos_parent.pth").write_text(f"{parent}\n")
    pip = get_installer("pip")
    with pytest.raises(UnsafeTargetError, match="fake-a 1.0 is not installed"):
        _check_landed(pip, InstallPlan((PlannedChange("fake-a", None, "1.0"),)), venv_target)
    with pytest.raises(UnsafeTargetError, match="fake-a is not installed"):
        _check_landed(pip, InstallPlan((PlannedChange("fake-a", None, None),)), venv_target)


@pytest.fixture(scope="module")
def conda_davos_python(tmp_path_factory, conda_exe, davos_wheel):
    """A conda-forge Python 3.11 (with pip and msgpack-python) that has davos installed."""
    prefix = tmp_path_factory.mktemp("conda-davos") / "env"
    create_conda_env(conda_exe, prefix, ["python=3.11", "pip", "msgpack-python"])
    python = prefix / ("python.exe" if os.name == "nt" else "bin/python")
    run_installer([str(python), "-m", "pip", "install", "--disable-pip-version-check", str(davos_wheel)])
    return python


def test_pip_user_config_refused_in_conda_project(conda_davos_python, run_script, tmp_path):
    # a conda Project (unlike a venv) lets pip install with `--user`: `user =
    # true` in pip's configuration must be refused before anything is written
    userbase = tmp_path / "userbase"
    conf = tmp_path / "pip.conf"
    conf.write_text("[install]\nuser = true\n")
    r = run_script("import davos\ntry:\n    davos.smuggle('tabulate', 'pip: tabulate==0.9.0')\n"
                   "finally:\n    p = davos.config.project\n"
                   "    print(p.kind, dict(p.installed_packages).get('tabulate') if p.env_exists() else None)\n",
                   python=conda_davos_python,
                   env={"PIP_CONFIG_FILE": str(conf), "PYTHONUSERBASE": str(userbase)})
    assert "UnsafeTargetError" in r.stderr and "install.user = true" in r.stderr and str(conf) in r.stderr
    assert r.stdout.strip().splitlines()[-1] == "conda None"
    assert not userbase.exists()


def test_editable_vcs_checkout_stays_in_conda_project(conda_davos_python, run_script, tmp_path):
    # outside a virtualenv pip checks editable VCS requirements out into
    # `<cwd>/src`: in a conda Project the checkout must stay in the Project
    repo = git_project(tmp_path, "davos_vcs_probe")
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    r = run_script("import davos\n"
                   f"m = davos.smuggle('davos_vcs_probe', 'pip: -e git+{repo.as_uri()}#egg=davos-vcs-probe')\n"
                   "p = davos.config.project\nprint(m.VALUE); print(m.__file__); print(p.kind); print(p.env_dir)",
                   python=conda_davos_python, cwd=cwd)
    assert r.returncode == 0, r.stderr
    value, file, kind, env_dir = r.stdout.strip().splitlines()[-4:]
    assert (value, kind) == ("7", "conda")
    assert Path(file).resolve().is_relative_to(Path(env_dir).resolve() / "src")
    assert list(cwd.iterdir()) == []


def test_conda_package_named_unlike_its_python_dist_conflicts(conda_davos_python, run_script):
    # conda's `msgpack-python` is the Python distribution `msgpack`: changing it
    # while `msgpack` is imported is a conflict, though the names differ
    r = run_script("import msgpack, davos\n"
                   "from davos.core.exceptions import ImportedPackageConflictError\n"
                   "try:\n    davos.smuggle('msgpack', 'conda: msgpack-python=1.0.7')\n"
                   "except ImportedPackageConflictError as e:\n"
                   "    print('CONFLICT', [c.name for c in e.conflicts])\n"
                   "print('INSTALLED', [name for name, _ in davos.project.installed_packages if 'msgpack' in name])",
                   python=conda_davos_python)
    assert "CONFLICT ['msgpack']" in r.stdout, r.stderr
    assert r.stdout.strip().splitlines()[-1] == "INSTALLED []"


@pytest.mark.parametrize("flavor", ["conda", "mamba"])
def test_conda_respects_imported_parent_version(flavor, conda_parent, run_script, request):
    """E12: ecdsa needs six>=1.9; the conda solver must keep the parent's imported six 1.16.0."""
    request.getfixturevalue(f"{flavor}_exe")  # the flavor under test must be the one that runs
    py = conda_parent("six=1.16.0")
    r = run_script(f"import six, davos\ne = davos.smuggle('ecdsa', '{flavor}: ecdsa')\n"
                   "import importlib.metadata as m\nprint(six.__version__, m.version('six'), e.__name__)", python=py)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split()[-3:] == ["1.16.0", "1.16.0", "ecdsa"]


def test_pip_in_conda_project_leaves_the_parents_packages_alone(conda_parent, run_script):
    """pip installs another six into a conda Project; the parent's six stays (pip counted it as the Project's)."""
    py = conda_parent("six=1.16.0")
    r = run_script("import davos\nm = davos.smuggle('six', 'pip: six==1.17.0')\n"
                   "print(m.__version__, m.__file__.startswith(str(davos.config.project.env_dir)))", python=py)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split()[-2:] == ["1.17.0", "True"]
    assert "Not uninstalling six" in r.stdout and "Uninstalling six" not in r.stdout, r.stdout
    parent = subprocess.run([str(py), "-c", "import six; print(six.__version__)"],
                            capture_output=True, text=True, check=True).stdout.strip()
    assert parent == "1.16.0"


@pytest.mark.parametrize("flavor", ["conda", "mamba"])
def test_conda_keeps_the_users_own_pins(flavor, conda_parent, run_script, request):
    """A `pinned_packages` value the user set in the environment still applies next to davos's pins."""
    request.getfixturevalue(f"{flavor}_exe")
    py = conda_parent("six=1.16.0")
    r = run_script(f"import six, davos\ne = davos.smuggle('ecdsa', '{flavor}: ecdsa')\n"
                   "import importlib.metadata as m\nprint(six.__version__, m.version('six'), m.version('ecdsa'))",
                   python=py, env={f"{flavor.upper()}_PINNED_PACKAGES": "ecdsa==0.18.0"})
    assert r.returncode == 0, r.stderr
    assert r.stdout.split()[-3:] == ["1.16.0", "1.16.0", "0.18.0"]


@pytest.mark.parametrize("flavor", ["conda", "mamba"])
def test_conda_dependency_needing_another_imported_version_fails_with_the_solvers_reason(
    flavor, conda_parent, run_script, request
):
    """cattrs 24.1 needs attrs>=23.1; the parent's imported attrs 22.1.0 must be kept: the solver says why not."""
    request.getfixturevalue(f"{flavor}_exe")
    py = conda_parent("attrs=22.1.0")
    r = run_script("import attr, davos\n"
                   "from davos.core.exceptions import InstallerError\n"
                   "try:\n"
                   f"    davos.smuggle('cattrs', '{flavor}: cattrs=24.1')\n"
                   "except InstallerError as e:\n"
                   "    print('ERR', str(e).replace(chr(10), ' '))\n"
                   "    print('NOTES', e.__notes__)\n"
                   "p = davos.config.project\n"
                   "print('LOADED', attr.__version__)\n"
                   "print('INSTALLED', sorted(dict(p.installed_packages)) if p.env_exists() else [])", python=py)
    assert r.returncode == 0, r.stderr
    err = next((line for line in r.stdout.splitlines() if line.startswith("ERR")), "")
    assert "attrs" in err and "23.1.0" in err, r.stdout
    assert (f"NOTES ['davos asked {flavor} to keep attrs==22.1.0: already imported, at that version, from "
            f"the environment running this code (which {flavor} does not see).']") in r.stdout
    lines = r.stdout.strip().splitlines()
    assert lines[-2] == "LOADED 22.1.0"
    assert "cattrs" not in lines[-1] and "'attrs'" not in lines[-1], lines[-1]


def test_conda_parent_pins_from_the_parents_conda_records(conda_parent):
    """Only distributions a parent conda record installed, at the loaded version, by conda name."""
    from davos.core.installers.conda import conda_parent_pins

    py = conda_parent("six=1.16.0")
    prefix = py.parent if os.name == "nt" else py.parents[1]
    versions = subprocess.run([str(py), "-c", "import importlib.metadata as m; "
                               "print(m.version('six'), m.version('davos'), m.version('packaging'))"],
                              capture_output=True, text=True, check=True).stdout.split()
    loaded = dict(zip(("six", "davos", "packaging"), versions))
    assert loaded["six"] == "1.16.0"
    pins = conda_parent_pins(loaded, prefix, ["ecdsa"])
    # davos was pip-installed: conda has no record of it
    assert pins["six"] == "1.16.0" and "davos" not in pins
    # a requested package is never pinned (any spec form)
    assert conda_parent_pins({"six": "1.16.0"}, prefix, ["conda-forge::six>=1.17"]) == {}
    assert conda_parent_pins({"six": "1.16.0"}, prefix, ["SIX=1.17"]) == {}
    # a loaded version that isn't the recorded one (e.g. pip replaced it) is not pinned
    assert conda_parent_pins({"six": "1.17.0"}, prefix, ["ecdsa"]) == {}
    assert conda_parent_pins({}, prefix, ["ecdsa"]) == {}


def test_pip_in_a_conda_projects_own_python_leaves_the_parent_alone(conda_parent, run_script):
    """davos run by a conda Project's own Python, outside Projects: pip must not remove the parent's six."""
    # its own parent environment: a failure must not change the one other tests share
    py = conda_parent("six=1.16.0 toolz")
    r = run_script("import davos\np = davos.config.project\np.ensure_env()\nprint(p.kind, p.python)", python=py)
    assert r.returncode == 0, r.stderr
    kind, project_python = r.stdout.split()[-2:]
    assert kind == "conda"
    r = run_script("import davos\ndavos.config.project = None\n"
                   "m = davos.smuggle('six', 'pip: six==1.17.0')\nprint(m.__version__)",
                   python=project_python, env={"DAVOS_ALLOW_OUTSIDE_PROJECT": "1"})
    assert r.returncode == 0, r.stderr
    assert r.stdout.split()[-1] == "1.17.0"
    assert "Not uninstalling six" in r.stdout and "Uninstalling six" not in r.stdout, r.stdout
    parent = subprocess.run([str(py), "-c", "import six; print(six.__version__)"],
                            capture_output=True, text=True, check=True).stdout.strip()
    assert parent == "1.16.0"


@pytest.mark.parametrize("flavor", ["conda", "mamba"])
def test_pips_python_setting_never_moves_a_conda_projects_install(
    flavor, conda_parent, conda_target, run_script, request, tmp_path
):  # R29-F2
    """`python` in pip's configuration names another environment: pip installs into the Project all the same."""
    exe = request.getfixturevalue(f"{flavor}_exe")
    py = conda_parent("six=1.16.0")
    env, _, _ = _temporary_conda_home(tmp_path, seeded=False)
    if flavor == "mamba":  # (as in test_conda_project_is_not_registered)
        env.update({"CONDA_EXE": "", "MAMBA_EXE": str(exe), "PATH": os.defpath})
    r = run_script("import davos\np = davos.config.project\np.ensure_env()\nprint(p.kind, p.env_dir)", python=py, env=env)
    assert r.returncode == 0, r.stderr
    kind, project_env = r.stdout.split()[-2:]
    assert kind == "conda"
    # (a conda environment: conda-forge's pip finds its certificates in no other)
    target = conda_target(flavor, name="pips-python-setting")
    other, other_python = target.prefix, target.python
    named = tmp_path / "named.conf"
    user = tmp_path / "home" / ("pip/pip.ini" if os.name == "nt" else ".pip/pip.conf")
    env["APPDATA"] = str(tmp_path / "home")
    site = Path(project_env) / ("pip.ini" if os.name == "nt" else "pip.conf")
    # the user's ordinary options, which must keep working: without them pip doesn't find the package
    wheels = tmp_path / "wheels"
    ordinary = f"[global]\nno-index = true\nfind-links = {wheels}\n"
    python = f"python = {other_python}\n"
    cases: dict[str, tuple[Path, str, dict[str, str]]] = {
        "global": (named, ordinary + python, {"PIP_CONFIG_FILE": str(named)}),
        "install": (named, f"{ordinary}[install]\n{python}", {"PIP_CONFIG_FILE": str(named)}),
        "environment_dir": (named, f"{ordinary}python = {other}\n", {"PIP_CONFIG_FILE": str(named)}),
        "not_there": (named, f"{ordinary}python = {tmp_path / 'missing'}\n", {"PIP_CONFIG_FILE": str(named)}),
        "user": (user, ordinary + python, {}),
        "site": (site, ordinary + python, {}),
        "variable": (named, ordinary, {"PIP_CONFIG_FILE": str(named), "PIP_PYTHON": str(other_python)}),
    }
    parent_prefix = py.parent if os.name == "nt" else py.parents[1]
    before = tree_state(other), tree_state(parent_prefix / "conda-meta"), _package_names(py)
    for case, (conf, text, variables) in cases.items():
        name = f"davos_probe_{case}"
        local_wheel(wheels, name)
        conf.parent.mkdir(parents=True, exist_ok=True)
        conf.write_text(text)
        r = run_script(f"import davos\nm = davos.smuggle({name!r}, 'pip: {name}==1.0')\nprint(m.VALUE, m.__file__)",
                       python=py, env={**env, **variables})
        conf.unlink()
        assert tree_state(other) == before[0], case
        assert r.returncode == 0, (case, r.stderr)
        value, file = r.stdout.split()[-2:]
        assert value == "7" and Path(file).is_relative_to(project_env), case
    assert (tree_state(parent_prefix / "conda-meta"), _package_names(py)) == before[1:]


def _package_names(python: Path) -> str:
    """The distributions `python` has, with their versions."""
    return subprocess.run([str(python), "-I", "-c", "import importlib.metadata as m; "
                           "print(sorted((d.name, d.version) for d in m.distributions()))"],
                          capture_output=True, text=True, check=True).stdout


def test_zipapp_pip_into_conda_project_is_a_clear_error(conda_parent, run_script, tmp_path):
    """A pip zipapp can't run pip's `__pip-runner__.py` in a conda Project: InstallerError says why."""
    py = conda_parent("six=1.16.0")
    pip_dir = Path(subprocess.run([str(py), "-c", "import pip, os; print(os.path.dirname(pip.__file__))"],
                                  capture_output=True, text=True, check=True).stdout.strip())
    # built like https://bootstrap.pypa.io/pip/pip.pyz: pip plus a `__main__.py` running it
    build = tmp_path / "pyz-build"
    shutil.copytree(pip_dir, build / "pip", ignore=shutil.ignore_patterns("__pycache__"))
    (build / "__main__.py").write_text("import os, runpy, sys\nsys.path.insert(0, os.path.dirname(__file__))\n"
                                       "runpy.run_module('pip', run_name='__main__')\n")
    pyz = tmp_path / "pip.pyz"
    zipapp.create_archive(build, pyz, interpreter=str(py))
    pyz.chmod(pyz.stat().st_mode | stat.S_IXUSR)
    assert subprocess.run([str(pyz), "--version"], capture_output=True, text=True,
                          check=True).stdout.startswith("pip ")
    r = run_script("import davos\nfrom davos.core.exceptions import InstallerError\n"
                   f"davos.config.pip_executable = {str(pyz)!r}\n"
                   "try:\n    davos.smuggle('six', 'pip: six==1.17.0')\n"
                   "except InstallerError as e:\n    print('ERR', str(e).replace(chr(10), ' '))\n"
                   "print('INSTALLED', dict(davos.config.project.installed_packages).get('six'))", python=py)
    assert r.returncode == 0, r.stderr
    err = next((line for line in r.stdout.splitlines() if line.startswith("ERR")), "")
    assert f"pip runs from inside the file {pyz} (a zipapp" in err, r.stdout + r.stderr
    assert "needs pip installed as a package directory" in err
    assert r.stdout.strip().splitlines()[-1] == "INSTALLED None"


def test_conda_spec_crash_shows_condas_own_reason(conda_parent, run_script):
    """conda crashes on `numpy|pandas` with `--json`; the InstallerError shows conda's reason, not only the crash."""
    py = conda_parent("six=1.16.0")
    r = run_script("import davos\nfrom davos.core.exceptions import InstallerError\n"
                   "try:\n    davos.smuggle('numpy', 'conda: numpy|pandas')\n"
                   "except InstallerError as e:\n    print('ERR', str(e).replace(chr(10), ' '))", python=py)
    assert r.returncode == 0, r.stderr
    err = next((line for line in r.stdout.splitlines() if line.startswith("ERR")), "")
    assert "Invalid spec 'numpy|pandas': package name contains invalid characters (|)" in err, r.stdout


def test_conda_parent_pins_use_the_conda_name(conda_davos_python):
    """conda's `msgpack-python` installed the Python distribution `msgpack`: pinned by its conda name."""
    from davos.core.installers.conda import conda_parent_pins

    prefix = conda_davos_python.parent if os.name == "nt" else conda_davos_python.parents[1]
    loaded = subprocess.run([str(conda_davos_python), "-c", "import importlib.metadata as m; print(m.version('msgpack'))"],
                            capture_output=True, text=True, check=True).stdout.strip()
    assert conda_parent_pins({"msgpack": loaded}, prefix, ["ecdsa"]) == {"msgpack-python": loaded}
    # requested by its conda name: not pinned
    assert conda_parent_pins({"msgpack": loaded}, prefix, ["msgpack-python>=1"]) == {}


def test_conda_parent_records_are_read_again_when_conda_meta_changes(conda_parent, tmp_path):
    """The parsed records are cached per process; a record added or removed is seen."""
    from davos.core.installers.conda import conda_parent_pins

    py = conda_parent("six=1.16.0")
    source = (py.parent if os.name == "nt" else py.parents[1]) / "conda-meta"
    six_record = next(source.glob("six-1.16.0-*.json"))
    prefix = tmp_path / "env"
    (prefix / "conda-meta").mkdir(parents=True)
    assert conda_parent_pins({"six": "1.16.0"}, prefix, ["ecdsa"]) == {}
    shutil.copy(six_record, prefix / "conda-meta" / six_record.name)
    assert conda_parent_pins({"six": "1.16.0"}, prefix, ["ecdsa"]) == {"six": "1.16.0"}
    assert conda_parent_pins({"six": "1.16.0"}, prefix, ["ecdsa"]) == {"six": "1.16.0"}
    (prefix / "conda-meta" / six_record.name).unlink()
    assert conda_parent_pins({"six": "1.16.0"}, prefix, ["ecdsa"]) == {}


# a registry entry whose environment is gone: conda prunes such entries when
# it rewrites the file (`conda info --json` did)
STALE_ENTRY = "/nonexistent/davos-stale-env"


def _temporary_conda_home(tmp_path: Path, seeded: bool) -> tuple[dict[str, str], Path, tuple[bytes, int] | None]:
    """A temporary HOME for conda/mamba: (environment, its ~/.conda/environments.txt, (bytes, mtime_ns) before).

    `seeded`: the registry exists, holds `STALE_ENTRY`, and has an old mtime.
    """
    home = tmp_path / "home"
    home.mkdir()
    env = {"HOME": str(home), "USERPROFILE": str(home)}
    condarc = Path.home() / ".condarc"
    if condarc.is_file():  # the user's conda settings (channels), which the temporary HOME hides
        env["CONDARC"] = str(condarc)
    registry = home / ".conda" / "environments.txt"
    if not seeded:
        return env, registry, None
    registry.parent.mkdir()
    registry.write_text(f"{STALE_ENTRY}\n")
    os.utime(registry, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
    return env, registry, (registry.read_bytes(), registry.stat().st_mtime_ns)


# conda touches ~/.conda/environments.txt in every transaction it carries out
# (create or install, not a dry run), whatever `register_envs` is: conda
# 26.9.4 conda/core/path_actions.py `RegisterEnvironmentLocationAction.verify`
# calls `touch(user_environments_txt_file, mkdir=True)` unconditionally; only
# `register_env` checks `context.register_envs`. No setting stops it. The
# file's contents stay the same (an empty file if there was none).
_CONDA_TOUCHES = {("conda", "install"), ("conda", "create")}


@pytest.mark.parametrize("call", ["version", "base", "dry_run", "install"])
@pytest.mark.parametrize("flavor", ["conda", "mamba"])
def test_conda_calls_leave_the_environments_registry_alone(flavor, call, conda_target, run_script, request, tmp_path):
    """Each conda/mamba command davos runs leaves ~/.conda/environments.txt as it was (temporary HOME)."""
    request.getfixturevalue(f"{flavor}_exe")
    target = conda_target(flavor, name="registry-install" if call == "install" else "main")
    env, registry, before = _temporary_conda_home(tmp_path, seeded=True)
    assert before is not None
    code = {
        "version": f"print(repr(get_installer('{flavor}').unavailable_reason()))",
        "base": f"print(conda_root_prefix(find_conda('{flavor}')))",
        "dry_run": f"print(get_installer('{flavor}').dry_run(['toolz'], target, []))",
        "install": f"get_installer('{flavor}').install(['toolz'], target, [], live=False); print('INSTALLED')",
    }[call]
    r = run_script("from pathlib import Path\nfrom davos.core.installers import get_installer\n"
                   "from davos.core.installers.base import InstallTarget\n"
                   "from davos.core.installers.conda import conda_root_prefix, find_conda\n"
                   f"target = InstallTarget.from_prefix(Path({str(target.prefix)!r}), 'conda', python_version='3.11')\n"
                   + code, env=env)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip(), r.stderr
    assert registry.read_bytes() == before[0]
    if (flavor, call) not in _CONDA_TOUCHES:
        assert registry.stat().st_mtime_ns == before[1]


@pytest.mark.parametrize("seeded", [True, False], ids=["seeded-registry", "no-registry"])
@pytest.mark.parametrize("flavor", ["conda", "mamba"])
def test_conda_project_is_not_registered(flavor, seeded, conda_parent, run_script, request, tmp_path):
    """Creating a conda Project and installing into it write nothing into ~/.conda/environments.txt."""
    exe = request.getfixturevalue(f"{flavor}_exe")
    py = conda_parent("six=1.16.0")
    env, registry, before = _temporary_conda_home(tmp_path, seeded)
    if flavor == "mamba":  # conda (davos's first choice) not found: mamba makes the Project
        env.update({"CONDA_EXE": "", "MAMBA_EXE": str(exe), "PATH": os.defpath})
    r = run_script(f"import davos\nm = davos.smuggle('tabulate', '{flavor}: tabulate')\n"
                   "p = davos.config.project\nimport json\n"
                   "print(p.kind, json.loads(p.metadata_file.read_text())['created_with'], m.__name__)",
                   python=py, env=env)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split()[-3:] == ["conda", flavor, "tabulate"]
    if before is not None:
        assert registry.read_bytes() == before[0]
        if flavor == "mamba":
            assert registry.stat().st_mtime_ns == before[1]
    elif flavor == "mamba":
        assert not registry.exists()
    else:  # conda creates the file, empty (`_CONDA_TOUCHES`)
        assert registry.read_bytes() == b""


# a broken `_davos_parent.pth` -> (the error, the text it must contain)
BROKEN_LINKS = {
    "no-absolute-line": ("UnsafeTargetError", "{pth}: it lists no absolute directory"),
    "unreadable": ("UnsafeTargetError", "{pth}: it can't be read"),
    "itself": ("UnsafeTargetError", "{pth}: it links the environment to itself"),
    # the Project's Python can't even start (site.py fails on it): pip never runs
    "undecodable": ("InstallerError", "Fatal Python error: init_import_site: Failed to import the site module"),
}


@pytest.mark.parametrize("link", list(BROKEN_LINKS))
def test_pip_refuses_a_conda_project_with_a_broken_parent_link(link, conda_parent, run_script):
    """Without a usable parent link pip would count the parent's packages as the Project's own: refused."""
    py = conda_parent("six=1.16.0 toolz")
    r = run_script("import davos\np = davos.config.project\np.ensure_env()\nprint(p.site_packages_dir)", python=py)
    assert r.returncode == 0, r.stderr
    site_packages = Path(r.stdout.split()[-1])
    pth = site_packages / "_davos_parent.pth"
    good = pth.read_bytes()
    if link == "unreadable":
        pth.chmod(0)
        assert not os.access(pth, os.R_OK), "precondition: this user can read a mode-000 file (root?)"
    else:
        pth.write_bytes({"no-absolute-line": b"relative/dir\n# comment\n", "undecodable": b"\xff\xfe/bad\n",
                         "itself": f"{site_packages}\n".encode()}[link])
    error, text = BROKEN_LINKS[link]
    try:
        r = run_script(f"import davos\nfrom davos.core.exceptions import {error}\n"
                       "try:\n    davos.smuggle('six', 'pip: six==1.17.0')\n"
                       f"except {error} as e:\n    print('REFUSED', str(e).replace(chr(10), ' '))",
                       python=py)
    finally:
        pth.chmod(0o644)
        pth.write_bytes(good)
    assert r.returncode == 0, r.stderr
    refused = next((line for line in r.stdout.splitlines() if line.startswith("REFUSED")), "")
    expected = text.format(pth=pth)
    if error == "UnsafeTargetError":
        expected = f"davos will not run pip in the conda environment of {expected}"
    assert expected in refused, r.stdout + r.stderr
    if link == "undecodable":  # `import davos` warned instead of raising
        assert "davos could not process the .pth files of Project" in r.stderr, r.stderr
    assert not list(site_packages.glob("six*")), list(site_packages.iterdir())
    parent = subprocess.run([str(py), "-c", "import six; print(six.__version__)"],
                            capture_output=True, text=True, check=True).stdout.strip()
    assert parent == "1.16.0"


def test_conda_spec_without_pip_equivalent_is_not_a_usable_fallback(scratch_venv, run_script):
    # a venv (with pip) is no conda environment, so conda and mamba are not
    # usable; the pip fallback can't take a `|` spec: no installer, clear error
    # (a venv explicitly: the suite itself may run on a conda Python)
    r = run_script("import davos\ndavos.smuggle('numpy', 'conda: numpy|pandas')", python=scratch_venv)
    assert "InstallerUnavailableError" in r.stderr
    assert "pip: the conda spec has no pip equivalent" in r.stderr and "OnionArgumentError" not in r.stderr


def test_installer_unavailable_error_reason_is_only_the_reason(plain_venv, run_script):
    r = run_script("import davos\nfrom davos.core.exceptions import InstallerUnavailableError\n"
                   "try:\n    davos.smuggle('tabulate')\n"
                   "except InstallerUnavailableError as e:\n"
                   "    print(e.installer); print(e.reason); print(str(e))",
                   python=plain_venv, env={"PATH": ""})
    installer, reason, message = r.stdout.strip().splitlines()[-3:]
    assert installer == "pip" and reason.startswith("pip is not usable") and "uv" not in reason
    assert reason in message and "uv: " in message


def test_conflict_message_for_a_startup_dependency():
    """A dependency (not the smuggled package) imported before davos: both ways out are named."""
    from davos.core.engine import _conflict_error

    err = _conflict_error("deprecation", (PlannedChange("packaging", "26.4", "24.0"),))
    assert str(err) == (
        "packaging 26.4 is already imported; smuggling deprecation would change it to 24.0. "
        "packaging was imported before davos was (by davos itself, IPython, or code that ran first), "
        "so it can't be smuggled before importing packaging: change packaging in the environment that "
        "runs this code, or smuggle a version of deprecation that works with packaging 26.4. "
        "davos itself uses packaging, so packaging 26.4 is fixed for this session."
    )


def test_conflict_message_names_the_package_imported_before_davos(run_script):
    """A dependency the user's code imported before davos (six for ecdsa, E12): the advice names six."""
    r = run_script(
        "import six\nimport davos\n"
        "from davos.core.engine import _conflict_error\n"
        "from davos.core.installers.base import PlannedChange\n"
        "print(_conflict_error('ecdsa', (PlannedChange('six', '1.16.0', '1.17.0'),)))"
    )
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == (
        "six 1.16.0 is already imported; smuggling ecdsa would change it to 1.17.0. "
        "six was imported before davos was (by davos itself, IPython, or code that ran first), "
        "so it can't be smuggled before importing six: change six in the environment that "
        "runs this code, or smuggle a version of ecdsa that works with six 1.16.0. "
        "If this code imports six itself before importing davos, import davos first and "
        "smuggle six instead."
    )


def test_deferred_advice_names_the_smuggled_package_apart_from_the_imported_one(run_script):
    """T1: yaspin's smuggle would change the imported termcolor: the advice that stays when a note follows
    must not read as 'smuggle termcolor before importing termcolor'."""
    r = run_script(
        "import davos\n"
        "from davos.core.engine import _conflict_error, defer_restart_advice\n"
        "from davos.core.installers.base import PlannedChange\n"
        "e = _conflict_error('yaspin', (PlannedChange('termcolor', '3.3.0', '2.3.0'),))\n"
        "print(str(e))\n"
        "defer_restart_advice(e)\n"
        "print(str(e))"
    )
    assert r.returncode == 0, r.stderr
    before, after = r.stdout.strip().splitlines()[-2:]
    assert before.endswith("Restart the interpreter, or smuggle this before importing termcolor."), before
    assert after == (
        "termcolor 3.3.0 is already imported; smuggling yaspin would change it to 2.3.0 "
        "(running this smuggle before termcolor is imported avoids this)."
    ), after


# ---------------------------------------------------------------------------
# uv and the parent environment's imported packages (final review)
# ---------------------------------------------------------------------------
_UV_REPRO = (
    "import davos, packaging\n"
    "from davos.core.exceptions import ImportedPackageConflictError, InstallerError\n"
    "def attempt(name, onion=None):\n"
    "    try:\n"
    "        m = davos.smuggle(name, onion)\n"
    "    except (ImportedPackageConflictError, InstallerError) as e:\n"
    "        print('ERR', onion, type(e).__name__, str(e).replace(chr(10), ' '))\n"
    "    else:\n"
    "        print('OK', onion, m.__file__)\n"
)


def test_uv_resolves_around_imported_parent_packages(ipython_venv, run_script):
    """A kernel without pip: uv must not plan to replace the imported packaging (davos imports it)."""
    python = ipython_venv("packaging==24.0")  # a `uv venv` (no pip) with davos and packaging 24.0
    r = run_script(_UV_REPRO + "for onion in (None, 'uv: deprecation==2.1.0', 'pip: deprecation==2.1.0'):\n"
                   "    attempt('deprecation', onion)\n"
                   "print('LOADED', packaging.__version__)", python=python)
    assert r.returncode == 0, r.stderr
    lines = r.stdout.strip().splitlines()
    results = [line for line in lines if line.startswith(("OK", "ERR"))]
    assert len(results) == 3 and all(line.startswith("OK") and "davos-home" in line for line in results), r.stdout
    assert lines[-1] == "LOADED 24.0"


def test_uv_requested_change_of_imported_package_is_still_a_conflict(ipython_venv, run_script):
    python = ipython_venv("packaging==24.0")
    r = run_script(_UV_REPRO + "attempt('packaging', 'uv: packaging==25.0')\n", python=python)
    assert "ERR uv: packaging==25.0 ImportedPackageConflictError packaging 24.0 is already imported" in r.stdout, (
        r.stdout + r.stderr)


def test_uv_dependency_needing_another_imported_version_fails_with_the_resolvers_reason(
    ipython_venv, run_script, tmp_path
):
    python = ipython_venv("packaging==24.0")
    src = _local_project(tmp_path, "davos_needs_new_packaging")
    pyproject = src / "pyproject.toml"
    pyproject.write_text(pyproject.read_text().replace('version = "0.1"\n',
                                                       'version = "0.1"\ndependencies = ["packaging>=25"]\n'))
    r = run_script(_UV_REPRO + f"attempt('davos_needs_new_packaging', 'uv: {src}')\n"
                   "try:\n"
                   f"    davos.smuggle('davos_needs_new_packaging', 'uv: {src}')\n"
                   "except InstallerError as e:\n"
                   "    print('NOTES', e.__notes__)\n"
                   "p = davos.config.project\n"
                   "print('INSTALLED', dict(p.installed_packages) if p.env_exists() else {})", python=python)
    err = next(line for line in r.stdout.splitlines() if line.startswith("ERR"))
    assert "InstallerError" in err and "packaging" in err and "24.0" in err, r.stdout
    assert ("NOTES ['davos asked uv to keep packaging==24.0: already imported, at that version, from the "
            "environment running this code (which uv does not see).']") in r.stdout
    assert "davos-needs-new-packaging" not in r.stdout.strip().splitlines()[-1]


# ----------------------------------------------------------------------
# Final review 20 (M3): each site-packages directory is read once per step
# ----------------------------------------------------------------------
_COUNT_READS = """
import collections, os, sys
import davos, pytest, tqdm, jupyter_client, nbformat, tornado, zmq, traitlets, packaging
from davos.core import engine
from davos.core.installers import base
from davos.core.installers.base import InstallPlan, PlannedChange
from davos.core.onion import Onion
target = davos.project.ensure_env()
IN_THE_PROJECT
reads, on = collections.Counter(), False
def hook(event, args):
    if on and event == 'open' and isinstance(args[0], str) and '-info' in args[0]:
        reads[args[0]] += 1
sys.addaudithook(hook)
def counted(call, *, again=False):
    global on
    reads.clear()
    if not again:
        base._read_metadata.clear()
    on = True
    try:
        value = call()
    finally:
        on = False
    metadata = {f: n for f, n in reads.items() if f.endswith(('METADATA', 'PKG-INFO'))}
    others = {os.path.dirname(f) for f in reads if not f.endswith(('METADATA', 'PKG-INFO'))}
    return value, max(metadata.values(), default=0), len(metadata), len(others)
pins, *count = counted(lambda: engine._imported_parent_pins(target, Onion.parse('uv: no-such-dist')))
print('PINS', len(pins) >= 8, *count)
plan = InstallPlan(tuple(PlannedChange(name, None, '9999') for name in pins))
conflicts, *count = counted(lambda: engine.find_conflicts(plan))
print('CONFLICTS', [(c.name, c.old_version) for c in conflicts] == list(pins.items()), *count)
_, *count = counted(lambda: davos.smuggle('tqdm', 'pip: tqdm'))
print('NOTHING', True, *count)
davos.config.smuggled.clear()
_, *count = counted(lambda: davos.smuggle('tqdm', 'pip: tqdm'), again=True)
print('AGAIN', True, *count)
"""


_TERMCOLOR_URL = ("https://files.pythonhosted.org/packages/67/e1/434566ffce04448192369c1a282931cf4ae593e91907558eaecd2e9f2801/"
                  "termcolor-2.3.0-py3-none-any.whl")


@pytest.mark.parametrize("first", [
    "",
    "davos.smuggle('termcolor', 'pip: termcolor==2.3.0 --ignore-installed')",
    # (this one has a `direct_url.json`, as conda's pip has)
    f"davos.smuggle('termcolor', 'pip: {_TERMCOLOR_URL} --ignore-installed')",
], ids=["empty", "index", "url"])
def test_each_site_packages_directory_is_read_once(run_script, first):
    """Counted with the interpreter's own audit events: the METADATA of each distribution is opened a fixed number of
    times, however many distributions are imported; a smuggle that installs nothing reads only its own one's files, whatever the Project has (a conda one has pip from the start)."""
    r = run_script(_COUNT_READS.replace("IN_THE_PROJECT", first))
    assert r.returncode == 0, r.stderr
    found = {line.split()[0]: line.split()[1:] for line in r.stdout.splitlines() if line.split()[0].isupper()}
    # (`packages_distributions()` opens it once per module; once per imported distribution would be over 60)
    for step, most in (("PINS", 9), ("CONFLICTS", 8), ("NOTHING", 2)):
        right, times, dists, _ = found[step]
        assert right == "True" and int(dists) > 20 and int(times) <= most, r.stdout
    assert int(found["NOTHING"][3]) == 1, r.stdout
    assert found["AGAIN"] == ["True", "0", "0", "1"], r.stdout  # (no METADATA has changed)


def test_modules_of_one_distribution_are_those_of_all():
    """`_modules_of()` (one distribution's files) finds what `importlib.metadata.packages_distributions()` does."""
    from davos.core import engine

    by_dist = engine._modules_by_dist()
    assert len(by_dist) > 20
    for name, modules in by_dist.items():
        # (Python 3.11's finds no extension modules at the top level)
        found = engine._modules_of(name)[name]
        assert found == modules or (sys.version_info < (3, 12) and found > modules), name
    assert engine._modules_of("davos-no-such-dist") == by_dist


def _python_with_davos(davos_wheel: Path, version: str, folder: Path, uv: Path) -> Path | None:
    """A virtual environment of Python `version` with davos (`None` if that Python isn't installed here)."""
    if subprocess.run([str(uv), "python", "find", "--no-config", "--no-python-downloads", "--system", version],
                      capture_output=True, check=False).returncode:
        return None
    python = folder / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    subprocess.run([str(uv), "venv", "--no-config", "--no-python-downloads", "-q", "--python", version, "--seed", str(folder)],
                   check=True)
    run_installer([str(uv), "pip", "install", "--no-config", "-q", "--python", str(python), str(davos_wheel), "six==1.16.0"])
    return python


def test_incomplete_metadata_never_stops_a_smuggle(davos_wheel, uv_exe, run_script, tmp_path):  # R21-M3
    """What an interrupted install leaves behind, in the environment and in the Project: a smuggle that needs no
    install works, and so does everything else that reads metadata (and no warning is given, e.g. as an error).

    With each Python installed here, as they differ in what they do with such metadata (CI has a job for each)."""
    code = """
import pathlib, sysconfig, sys, warnings
warnings.simplefilter('error', DeprecationWarning)
def leave_behind(folder):
    for name, files in {
        'empty': {}, 'noname': {'METADATA': b'Metadata-Version: 2.1\\nVersion: 1.0\\n'},
        'nover': {'METADATA': b'Metadata-Version: 2.1\\nName: nover\\n'},
        'latin': {'METADATA': b'Metadata-Version: 2.1\\nName: lat\\xe9\\nVersion: 1.0\\n'},
        'top': {'top_level.txt': b'six\\n'}, 'record': {'RECORD': b'six.py,,\\n'},
        'badrecord': {'METADATA': b'Metadata-Version: 2.1\\nName: badrecord\\nVersion: 1.0\\n', 'RECORD': b'six\\xe9.py,,\\n'},
        # beside the complete one
        'six': {},
    }.items():
        info = pathlib.Path(folder) / f'{name}-1.0.dist-info'
        info.mkdir()
        for file, content in files.items():
            (info / file).write_bytes(content)
leave_behind(sysconfig.get_path('purelib'))
import davos
from davos.core import engine
from davos.core.installers.base import InstallPlan, PlannedChange
davos.project.ensure_env()
leave_behind(davos.project.site_packages_dir)
print(davos.smuggle('six', 'pip: six==1.16.0').__version__, engine.loaded_version('six'))
print(davos.project.installed_packages, [(c.name, c.old_version) for c in engine.find_conflicts(InstallPlan((
    PlannedChange('six', None, '1.17.0'), PlannedChange('nover', None, '1.0'), PlannedChange('empty', None, '1.0'))))])
print(engine._imported_parent_pins(davos.project.ensure_env(), engine._parse('x', 'uv: x')).get('six'))
davos.project = None
print(davos.smuggle('six', 'pip: six').__version__, 'nover' in engine.installed_view())
"""
    versions = dict.fromkeys(["{}.{}".format(*sys.version_info), "3.11", "3.12", "3.13", "3.14", "3.15"])
    pythons = {v: _python_with_davos(davos_wheel, v, tmp_path / v, uv_exe) for v in versions}
    assert list(pythons.values())[0] is not None
    for version, python in pythons.items():
        if python is not None:
            r = run_script(code, python=python, env={"DAVOS_HOME": str(tmp_path / f"home-{version}")})
            assert r.returncode == 0, (version, r.stderr)
            assert r.stdout.splitlines() == ["1.16.0 1.16.0", "[('badrecord', '1.0')] [('six', '1.16.0')]", "1.16.0",
                                             "1.16.0 False"], (version, r.stdout)


def test_what_was_just_installed_is_seen(run_script):
    """No answer is kept between smuggles: the installed and the loaded version are right after each install."""
    r = run_script(
        "import davos\nfrom davos.core import engine\n"
        "from davos.core.exceptions import ImportedPackageConflictError\n"
        "def seen():\n    return engine.installed_view().get('termcolor'), engine.loaded_version('termcolor')\n"
        # the Project's parent can have a termcolor of its own (as Colab does)
        "from importlib import metadata\n"
        "parent = [d.version for d in metadata.distributions(name='termcolor')]\n"
        "assert seen() == (parent[0] if parent else None, None), parent\n"
        "davos.smuggle('termcolor', 'pip: termcolor==2.3.0')\nprint(seen())\n"
        "try:\n    davos.smuggle('termcolor', 'pip: termcolor==2.4.0')\n"
        "except ImportedPackageConflictError as e:\n    print([(c.old_version, c.new_version) for c in e.conflicts])\n"
        "from davos.core.installers import get_installer\n"
        "get_installer('pip').install(['termcolor==2.4.0'], davos.project.ensure_env(), (), live=False)\nprint(seen())\n",
    )
    assert r.returncode == 0, r.stderr
    lines = [line for line in r.stdout.splitlines() if line[0] in "(["]
    assert lines == ["('2.3.0', '2.3.0')", "[('2.3.0', '2.4.0')]", "('2.4.0', '2.4.0')"], r.stdout
