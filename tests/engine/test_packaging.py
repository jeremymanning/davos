import subprocess
import sys
import zipfile
from importlib import metadata
from pathlib import Path

import pytest

from .helpers import run_installer

REPO = Path(__file__).resolve().parents[2]

def test_version():
    assert metadata.version("davos") == "0.3.0.dev0"

def test_requires_python_and_runtime_deps():
    md = metadata.metadata("davos")
    assert md["Requires-Python"] == ">=3.11"
    assert [r for r in metadata.requires("davos") if "extra ==" not in r] == ["packaging"]

def test_classifiers():
    cls = metadata.metadata("davos").get_all("Classifier")
    for minor in range(11, 16):
        assert f"Programming Language :: Python :: 3.{minor}" in cls
    assert not any(f"Python :: 3.{m}" in c for c in cls for m in range(6, 11))

def test_legacy_files_removed():
    assert not (REPO / "setup.cfg").exists()
    assert not (REPO / "davos/implementations/ipython_pre7.py").exists()
    assert not (REPO / "tests/test_ipython_pre7.ipynb").exists()


def test_davos_wheel_is_the_working_tree(davos_wheel):
    """What the tests install has exactly the modules and stubs of `davos/`, as they are now."""
    with zipfile.ZipFile(davos_wheel) as wheel:
        built = {n: wheel.read(n) for n in wheel.namelist() if n.startswith("davos/")}
    assert built == {p.relative_to(REPO).as_posix(): p.read_bytes() for p in (REPO / "davos").rglob("*")
                     if p.suffix in (".py", ".pyi") or p.name == "py.typed"}


def test_a_failed_install_shows_the_installers_message(tmp_path):
    missing = tmp_path / "missing-1.0-py3-none-any.whl"
    with pytest.raises(AssertionError, match="exited with 1:\n(?s:.)*ERROR: .*missing-1.0-py3-none-any.whl"):
        run_installer([sys.executable, "-m", "pip", "install", "--target", str(tmp_path / "target"), str(missing)])


# F7: a user's type-checked script, against davos as a user installs it (a
# wheel built from this tree, with its stubs and py.typed, in a fresh venv)
USER_SCRIPT = '''\
from pathlib import Path

import davos

davos.active = True
davos.allow_outside_project = False
davos.auto_rerun = True
davos.bubbles = False
davos.confirm_install = False
davos.noninteractive = False
davos.restart_timeout = 10
davos.restart_timeout = 2.5
davos.suppress_stdout = True
davos.project = "my-project"
davos.project = Path("analysis.ipynb")
davos.project = davos.Project("my-project")
davos.project = None
davos.pip_executable = "/usr/bin/pip"
davos.pip_executable = Path("/usr/bin/pip")
davos.configure(project=Path("analysis.ipynb"), restart_timeout=5)

active: bool = davos.active
outside: bool = davos.allow_outside_project
rerun: bool = davos.auto_rerun
bubbles: bool = davos.bubbles
confirm: bool = davos.confirm_install
noninteractive: bool = davos.noninteractive
timeout: float = davos.restart_timeout
quiet: bool = davos.suppress_stdout
conda: bool = davos.conda_avail
environment: str = davos.environment
explicit: bool = davos.pip_executable_explicit
smuggled: dict[str, str] = davos.smuggled
names: list[str] = [p.name for p in davos.all_projects]
print(davos.pip_executable, davos.project, davos.ipython_shell)
current = davos.config.project
if current is not None:
    print(current.name)
print(davos.get_project(Path("analysis.ipynb")), davos.Project(Path("analysis.ipynb")))
'''

# what mypy must still reject: read-only fields, wrong types, unknown names
WRONG_SCRIPT = '''\
import davos

davos.environment = "Python"
davos.all_projects = []
davos.smuggled = {}
davos.restart_timeout = "30"
davos.auto_rerun = 1.5
davos.no_such_option = True
print(davos.no_such_field)
'''


def test_user_script_config_access_type_checks(ipython_venv, tmp_path):
    python = ipython_venv("mypy==2.4.1")
    (tmp_path / "mypy.ini").write_text("[mypy]\nstrict = True\n")

    def mypy(source: str) -> subprocess.CompletedProcess[str]:
        script = tmp_path / "user_script.py"
        script.write_text(source)
        return subprocess.run(
            [str(python), "-m", "mypy", "--config-file", str(tmp_path / "mypy.ini"),
             "--cache-dir", str(tmp_path / "mypy-cache"), str(script)],
            capture_output=True, text=True, cwd=tmp_path, check=False,
        )

    ok = mypy(USER_SCRIPT)
    assert ok.returncode == 0, ok.stdout + ok.stderr
    wrong = mypy(WRONG_SCRIPT)
    errors = [line.split(": error: ")[0].rsplit(":", 1)[-1] for line in wrong.stdout.splitlines() if ": error: " in line]
    # one error on each line from the 3rd on
    assert errors == [str(n) for n in range(3, 10)], wrong.stdout
