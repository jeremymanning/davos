"""Child processes that run the same Python see the active Project (joblib's workers, multiprocessing, `!python`)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from davos.core.childsite import VARIABLE, _is_package_manager, _program
from davos.core.installers.uv import find_uv

from .helpers import REPO, Kernel, require_or_skip
from .test_namespaces import _wheel
from .test_sources import _project, _python_with_davos

PARALLEL = """
from sklearn.datasets import load_iris
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import cross_val_score
def where(_):
    import os, joblib
    return joblib.__file__, os.getpid()
def check():
    import joblib
    scores = cross_val_score(LogisticRegression(max_iter=500), *load_iris(return_X_y=True), cv=4, n_jobs=2)
    found = joblib.Parallel(n_jobs=2)(joblib.delayed(where)(i) for i in range(4))
    assert {file for file, _ in found} == {joblib.__file__} and os.getpid() not in {pid for _, pid in found}
    assert joblib.__file__.startswith(str(davos.project.env_dir))
    print('SCORES', len(scores), scores.min() > 0.8)
"""


@pytest.fixture(scope="module")
def child_python(tmp_path_factory, davos_wheel) -> Path:
    """A Python with davos in an environment of its own."""
    return _python_with_davos(davos_wheel, tmp_path_factory.mktemp("child-python") / "venv")


@pytest.fixture
def links(tmp_path) -> Path:
    """A folder with wheels of `gadget` 1.0 and 2.0."""
    folder = tmp_path / "links"
    folder.mkdir()
    for version in ("1.0", "2.0"):
        _wheel(folder, "gadget", version, {"gadget/__init__.py": f"VERSION = {version!r}\n"})
    return folder


SETUP = """
import davos, json, os, subprocess, sys
davos.suppress_stdout = True
out = {}
def child(code, *options, python=sys.executable, **env):
    r = subprocess.run([python, *options, '-c', code], capture_output=True, text=True, env={**os.environ, **env})
    return [r.returncode, r.stdout.strip(), r.stderr.strip()]
GADGET = 'import gadget; print(gadget.VERSION)'
"""


@pytest.fixture
def run(child_python, run_script) -> Callable[..., Any]:
    """Runs code that fills `out` in a new process, and returns that."""
    def _run(code: str, *, python: Path = child_python, **env: str) -> Any:
        r = run_script(f"{SETUP}{code}\nprint(json.dumps(out))\n", python=python, env=env)
        assert r.returncode == 0, r.stderr
        return json.loads(r.stdout.splitlines()[-1])

    return _run


def _gadget(links: Path, version: str) -> str:
    return f"davos.smuggle('gadget', 'pip: gadget=={version} --no-index --find-links={links}')\n"


def test_joblib_workers_in_a_script(run_script, child_python):
    """`n_jobs=2` with scikit-learn and joblib only in the Project."""
    code = f"import os, davos\ndavos.smuggle('sklearn', 'pip: scikit-learn')\n{PARALLEL}\nif __name__ == '__main__':\n    check()\n"
    for _ in range(2):  # (the second time, nothing is installed)
        r = run_script(code, python=child_python)
        assert r.returncode == 0 and "SCORES 4 True" in r.stdout, r.stderr


def test_joblib_workers_in_a_notebook(nb_env):
    """Also after a restart; and a worker whose function smuggles uses the notebook's Project."""
    cells = ["import os, davos", "smuggle sklearn  # pip: scikit-learn", PARALLEL + "check()",
             "def name(_):\n    import davos\n    return davos.project.name\n"
             "import joblib\nprint('SAME', set(joblib.Parallel(n_jobs=2)([joblib.delayed(name)(0)] * 2)) == {davos.project.name})"]
    with Kernel(nb_env) as k:
        for attempt in range(2):
            if attempt:
                k.restart()
            out = k.run(cells, timeout=600)
            assert "SCORES 4 True" in out and "SAME True" in out, out


def test_shell_command_in_a_notebook(nb_env, tmp_path, links):
    """`!python script.py`."""
    (tmp_path / "script.py").write_text("import gadget, sys\nprint('CHILD', gadget.VERSION, 'davos' in sys.modules)\n")
    with Kernel(nb_env) as k:
        k.run(["import davos", f"smuggle gadget  # pip: gadget==1.0 --no-index --find-links={links}"])
        assert "CHILD 1.0 False" in k.run([f'import sys\n!"{{sys.executable}}" "{tmp_path / "script.py"}"'])


def test_multiprocessing_spawn(run_script, child_python, links):
    r = run_script(
        "import davos, multiprocessing\n"
        "def version(_):\n    import gadget\n    return gadget.VERSION\n"
        "if __name__ == '__main__':\n"
        f"    {_gadget(links, '1.0')}"
        "    with multiprocessing.get_context('spawn').Pool(2) as pool:\n        print('POOL', pool.map(version, range(2)))\n",
        python=child_python)
    assert r.returncode == 0 and "POOL ['1.0', '1.0']" in r.stdout, r.stderr


def test_order_options_and_other_programs(run, links, child_python, tmp_path):
    """The Project's version comes before the environment's; `-I`, `-E` and other Pythons are as without davos."""
    pip = [str(child_python), "-m", "pip", "--disable-pip-version-check", "-q"]
    subprocess.run([*pip, "install", "--no-index", f"--find-links={links}", "gadget==2.0"], check=True)
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(tmp_path / "other")], check=True)
    other = tmp_path / "other" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    older = shutil.which("python3", path="/usr/bin") or str(other)
    try:
        out = run(f"""
for name, options in (('before', []), ('isolated', ['-I'])):
    out[name] = child(GADGET, *options)
{_gadget(links, '1.0')}
for name, options in (('plain', []), ('-I', ['-I']), ('-E', ['-E']), ('-s', ['-s']), ('-P', ['-P'])):
    out[name] = child(GADGET, *options)
PATH = 'import sys; print(sys.path)'
for python in {[str(other), older]!r}:
    there = {{k: v for k, v in os.environ.items() if k not in ('PYTHONPATH', {VARIABLE!r})}}
    without = subprocess.run([python, '-c', PATH], capture_output=True, text=True, env=there)
    out[python] = child(PATH, python=python) == [0, without.stdout.strip(), without.stderr.strip()]
out['path'] = child('import sys, json; print(json.dumps(sys.path))')[1]
out['project'] = str(davos.project.site_packages_dir)
""")
    finally:
        subprocess.run([*pip, "uninstall", "-y", "gadget"], check=True)
    assert out["before"] == out["isolated"] == out["-I"] == out["-E"] == [0, "2.0", ""]
    assert out["plain"] == out["-s"] == out["-P"] == [0, "1.0", ""]
    assert out[str(other)] is True and out[older] is True
    path = json.loads(out["path"])
    assert path[:2] == ["", out["project"]] and len(path) == len(set(path))
    assert not any("child-processes" in entry for entry in path)


def test_follows_the_project(run, links, tmp_path):
    """Switching, turning Projects off, a deleted Project and an existing `PYTHONPATH`; nothing is ever printed."""
    (tmp_path / "mine").mkdir()
    (tmp_path / "mine/mine.py").write_text("")
    out = run(f"""
davos.project = 'one'
{_gadget(links, '1.0')}
both = 'import gadget, mine; print(gadget.VERSION)'
out['one'] = child(both)
del sys.modules['gadget']
davos.project = 'two'
out['two before'] = child(both)
{_gadget(links, '2.0')}
out['two'] = child(both)
davos.use_default_project()
davos.use_default_project()
del sys.modules['gadget']
{_gadget(links, '1.0')}out['default'] = child(both)
davos.use_default_project()
out['default again'] = child(both)
davos.project = 'one'
out['one again'] = child(both)
davos.project = None
out['off'] = child('import mine, importlib.util; print(importlib.util.find_spec("gadget"))')
out['PYTHONPATH'] = os.environ['PYTHONPATH']
out['left'] = {VARIABLE!r} in os.environ
davos.project = 'one'
env = dict(os.environ)
davos.get_project('one').remove(yes=True)
out['deleted'] = child('import mine; print(1)', **env)
import shutil
shutil.rmtree(os.environ['DAVOS_HOME'])
out['all deleted'] = child('import mine; print(1)', **env)
""", PYTHONPATH=str(tmp_path / "mine"))
    assert out["one"] == out["one again"] == out["default"] == out["default again"] == [0, "1.0", ""] and out["two"] == [0, "2.0", ""]
    assert out["two before"][0] == 1 and "No module named 'gadget'" in out["two before"][2]
    assert out["off"] == [0, "None", ""] and out["PYTHONPATH"] == str(tmp_path / "mine") and out["left"] is False
    assert out["deleted"] == out["all deleted"] == [0, "1", ""]


def test_editable_installs(run, tmp_path):
    """A directory on the path, and the finder that setuptools writes for another layout."""
    one = _project(tmp_path / "one", "editable")
    two = tmp_path / "two"
    (two / "lib").mkdir(parents=True)
    (two / "lib/__init__.py").write_text("WHERE = 'finder'\n")
    (two / "pyproject.toml").write_text(
        '[build-system]\nrequires = ["setuptools>=64"]\nbuild-backend = "setuptools.build_meta"\n'
        '[project]\nname = "widgetlib"\nversion = "1.0"\n'
        '[tool.setuptools]\npackages = ["widgetlib"]\npackage-dir = {widgetlib = "lib"}\n')
    out = run(f"""
davos.smuggle('samever', 'pip: -e {one}')
davos.smuggle('widgetlib', 'pip: -e {two}')
out['x'] = child('import samever, widgetlib; print(samever.WHERE, widgetlib.WHERE)')
""")
    assert out["x"] == [0, "editable finder", ""]


def _checkouts(folder: Path) -> list[Path]:
    """Two projects, always version 1.0: one for which setuptools writes a finder, one with a `src` folder."""
    for name, package, layout in (("widgetlib", "lib", 'packages = ["widgetlib"]\npackage-dir = {widgetlib = "lib"}'),
                                  ("srclib", "src/srclib", 'package-dir = {"" = "src"}\npackages = ["srclib"]')):
        (folder / name / package).mkdir(parents=True)
        (folder / name / package / "__init__.py").write_text(f"WHERE = {folder.name!r}\n")
        (folder / name / "pyproject.toml").write_text(
            '[build-system]\nrequires = ["setuptools>=64"]\nbuild-backend = "setuptools.build_meta"\n'
            f'[project]\nname = "{name}"\nversion = "1.0"\n[tool.setuptools]\n{layout}\n')
    return [folder / "widgetlib", folder / "srclib"]


def test_editable_installs_also_beside_davos(run, child_python, tmp_path):
    """R26-M1: of two checkouts with one name and version, a child loads the one the notebook does."""
    beside, mine = _checkouts(tmp_path / "beside"), _checkouts(tmp_path / "mine")
    pip = [str(child_python), "-m", "pip", "--disable-pip-version-check", "-q"]
    subprocess.run([*pip, "install", *(f"--editable={folder}" for folder in beside)], check=True)
    where = "import widgetlib, srclib; print(widgetlib.WHERE, srclib.WHERE)"
    try:
        out = run(f"""
out['before'] = child({where!r})
davos.smuggle('widgetlib', 'pip: -e {mine[0]}')
davos.smuggle('srclib', 'pip: -e {mine[1]}')
import widgetlib, srclib
out['notebook'] = [widgetlib.WHERE, srclib.WHERE]
out['child'] = child({where!r})
here = os.path.dirname(os.path.abspath(__file__))
out['path'] = [p for p in sys.path if p != here]
out['child path'] = json.loads(child('import sys, json; print(json.dumps(sys.path[1:]))')[1])
""")
    finally:
        subprocess.run([*pip, "uninstall", "-y", "widgetlib", "srclib"], check=True)
    assert out["before"] == [0, "beside beside", ""]
    assert out["notebook"] == ["mine", "mine"] and out["child"] == [0, "mine mine", ""]
    assert out["child path"] == out["path"] and len(set(out["path"])) == len(out["path"])
    assert str(mine[1] / "src") in out["path"] and str(beside[1] / "src") in out["path"]


PYTHONPATHS = [None, "", ":", ":/not/there", "/not/there:", "/a::/b", "::/a", "/a:/b:/a"]


@pytest.mark.parametrize("value", [v and v.replace(":", os.pathsep) for v in PYTHONPATHS])
def test_pythonpath_is_kept(run, value):
    """R26-M2: every entry, an empty one (the working directory) too, and the variable itself afterwards."""
    out = run(f"""
value, sep = {value!r}, os.pathsep
def set_to(new):
    os.environ.pop('PYTHONPATH', None)
    if new is not None:
        os.environ['PYTHONPATH'] = new
def path():    # a child's `sys.path`, without the Project
    found = json.loads(child('import sys, json; print(json.dumps(sys.path))')[1])
    return [p for p in found if p != str(davos.project and davos.project.site_packages_dir)]
def project(name):
    davos.project = name
    if name and not davos.project.env_exists():
        davos.project.ensure_env()
davos.project = None
set_to(value)
before = path()
for name in ('one', 'two', 'two', 'one'):
    project(name)
    assert {VARIABLE!r} in os.environ
    assert path() == before, (name, os.environ['PYTHONPATH'])
project(None)
out['after'] = os.environ.get('PYTHONPATH')
assert path() == before

# changed while a Project is active: what the user set is what stays, and what children see
project('one')
ours = os.environ['PYTHONPATH']
for new, then in (('/x' + sep + ours, '/x' + (sep + value if value else '')),
                  (ours + sep + '/x', (value + sep if value else '') + '/x'),
                  (ours + sep + sep + '/x', (value + sep if value else '') + sep + '/x'),
                  ('/x' + sep + sep + '/y', '/x' + sep + sep + '/y'), ('', ''), (None, None)):
    set_to(new)
    project('two')
    seen = path()
    project(None)
    assert os.environ.get('PYTHONPATH') == then, (new, then, os.environ.get('PYTHONPATH'))
    assert seen == path(), (new, seen)
    set_to(value)
    project('one')
    assert os.environ['PYTHONPATH'] == ours
""")
    assert out["after"] == value


@pytest.mark.skipif(os.name == "nt", reason="there, each build has a folder of its own")
def test_another_build_of_the_same_version(run, links, davos_wheel, tmp_path):
    """R26-M4: the free-threaded Python, in the same prefix, can't load the Project's extension modules."""
    uv = find_uv()
    if uv is None:
        require_or_skip("uv", "the two builds of Python are installed with it")
    env = {**os.environ, "UV_PYTHON_INSTALL_DIR": str(tmp_path / "pythons"), "UV_CACHE_DIR": str(tmp_path / "cache")}
    subprocess.run([str(uv), "python", "install", "--no-config", "--no-bin", "3.13", "3.13t"], check=True, env=env)
    root, threaded = (next(path for path in (tmp_path / "pythons").glob("cpython-3.13.*") if ("freethreaded" in path.name) is free)
                      for free in (False, True))
    # as Linux distributions have them: side by side
    for path in [threaded / "bin/python3.13t", *(threaded / "lib").glob("*3.13t*")]:
        path.rename(root / path.relative_to(threaded))
    python = _python_with_davos(davos_wheel, tmp_path / "venv", base=root / "bin/python3.13")
    subprocess.run([str(root / "bin/python3.13t"), "-m", "venv", "--without-pip", str(tmp_path / "venv")], check=True)
    out = run(f"""
{_gadget(links, '1.0')}
other = os.path.join(os.path.dirname(sys.executable), 'python3.13t')
WHICH = 'import sys, sysconfig; print(sys.prefix, sys.implementation.cache_tag, sysconfig.get_config_var("Py_GIL_DISABLED"))'
PATH = 'import sys; print(sys.path)'
out['which'] = [child(WHICH), child(WHICH, python=other)]
out['gadget'] = [child(GADGET), child(GADGET, python=other)[0]]
there = {{k: v for k, v in os.environ.items() if k not in ('PYTHONPATH', {VARIABLE!r})}}
without = subprocess.run([other, '-c', PATH], capture_output=True, text=True, env=there)
out['as without'] = child(PATH, python=other) == [0, without.stdout.strip(), '']
""", python=python)
    shutil.rmtree(tmp_path / "pythons")  # (200 MB)
    prefix = str(tmp_path / "venv")
    assert out["which"] == [[0, f"{prefix} cpython-313 0", ""], [0, f"{prefix} cpython-313 1", ""]]
    assert out["gadget"] == [[0, "1.0", ""], 1] and out["as without"] is True


def test_hidden_sitecustomize_still_runs(run, links, tmp_path):
    """Homebrew and Debian ship one. It runs for every Python, and its errors are shown as always."""
    (tmp_path / "mine").mkdir()
    file = tmp_path / "mine/sitecustomize.py"
    file.write_text("import sys\nsys.mine = 'ran'\n")
    code = f"{_gadget(links, '1.0')}out['x'] = child('import sys, sitecustomize, gadget; print(sys.mine, sitecustomize.__file__)')"
    assert run(code, PYTHONPATH=str(tmp_path / "mine"))["x"] == [0, f"ran {file}", ""]
    file.write_text("import not_there\n")
    result = run(code.replace("sys.mine, ", ""), PYTHONPATH=str(tmp_path / "mine"))["x"]
    assert "Error in sitecustomize" in result[2] and "not_there" in result[2]


def test_pip_in_a_notebook_does_not_see_the_project(child_python, run, links):
    """`!pip` and `%pip` work on the environment, as without davos, and never on the Project."""
    script = child_python.with_name("pip.exe" if os.name == "nt" else "pip")
    options = f"'install', '-q', '--disable-pip-version-check', '--no-index', '--find-links={links}', 'gadget==2.0'"
    try:
        out = run(f"""
{_gadget(links, '1.0')}
site = davos.project.site_packages_dir
before = sorted(str(f) for f in site.rglob('*gadget*'))
for name, pip in (('module', [sys.executable, '-m', 'pip']), ('script', [{str(script)!r}])):
    r = subprocess.run([*pip, {options}], capture_output=True, text=True)
    there = subprocess.run([sys.executable, '-I', '-c', GADGET], capture_output=True, text=True).stdout.strip()
    subprocess.run([*pip, 'uninstall', '-qy', '--disable-pip-version-check', 'gadget'], check=True)
    out[name] = [r.returncode, r.stderr, there, child(GADGET, '-I')[0]]
out['same'] = before == sorted(str(f) for f in site.rglob('*gadget*')) and len(before) > 1
out['child'] = child(GADGET)
""")
    finally:
        subprocess.run([str(child_python), "-m", "pip", "uninstall", "-qy", "gadget"], check=True, capture_output=True)
    assert out == {"module": [0, "", "2.0", 1], "script": [0, "", "2.0", 1], "same": True, "child": [0, "1.0", ""]}


def test_davos_in_a_child(run, links, tmp_path):
    """A script has a Project of its own, as before; a worker (`-c`, `-m`) uses the one it got."""
    script = tmp_path / "other.py"
    script.write_text("import davos, sys, importlib.util\nprint(davos.project.name == __file__, importlib.util.find_spec('gadget'))\n")
    out = run(f"""
{_gadget(links, '1.0')}
r = subprocess.run([sys.executable, {str(script.resolve())!r}], capture_output=True, text=True)
out['script'] = [r.stdout.strip(), r.stderr]
out['worker'] = child("import davos, sys; import gadget; print(davos.project.name, len(sys.path) == len(set(sys.path)))")
out['name'] = davos.project.name
out['none'] = child("import davos; davos.project = None; import gadget")[0]
""")
    assert out["script"] == ["True None", ""] and out["worker"] == [0, f"{out['name']} True", ""] and out["none"] == 1


def test_conda_project(run, conda_parent, links):
    """The Project is a conda environment, and so is the one that runs davos."""
    out = run(f"{_gadget(links, '1.0')}out['x'] = child(GADGET)\nout['kind'] = davos.project.kind",
              python=conda_parent(""))
    assert out == {"x": [0, "1.0", ""], "kind": "conda"}


@pytest.mark.parametrize(("argv", "program", "manages"), [
    (["python", "-m", "pip", "install"], "pip", True),
    (["python", "-mpip"], "pip", True),
    (["python", "-X", "utf8", "-Wignore", "-Bum", "pip"], "pip", True),
    (["python", "--check-hash-based-pycs", "never", "/env/bin/pip3.11", "list"], "pip3.11", True),
    (["python", "/env/bin/conda"], "conda", True),
    (["python", "-c", "import pip", "-m", "pip"], "", False),
    (["python", "-"], "-", False),
    (["python", "pipeline.py"], "pipeline.py", False),
    (["python", "-m", "pipx"], "pipx", False),
    (["python"], "", False),
])
def test_program(argv, program, manages):
    assert (_program(argv), _is_package_manager(_program(argv))) == (program, manages)


def test_child_site_is_valid_in_other_pythons():
    """Every Python started from the notebook compiles it."""
    compile((REPO / "davos/core/childsite.py").read_text(), "childsite.py", "exec", dont_inherit=True)
    import ast
    ast.parse((REPO / "davos/core/childsite.py").read_text(), feature_version=(3, 4))
