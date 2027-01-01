"""Smuggling into namespace packages that are imported already (Colab's kernel imports `google` at every start)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest

from davos.core.namespaces import is_shared_init

from .helpers import REPO

PKGUTIL = "__path__ = __import__('pkgutil').extend_path(__path__, __name__)\n"
PKG_RESOURCES = ("try:\n    import pkg_resources\n    pkg_resources.declare_namespace(__name__)\n"
                 "except ImportError:\n    import pkgutil\n    __path__ = pkgutil.extend_path(__path__, __name__)\n")
# each namespace (by its name) and the `__init__.py` of the distribution that has one. In `nsplain` it is an ordinary
# one, and the other distributions add to it without an `__init__.py` of their own.
NAMESPACES = {"nspkgutil": PKGUTIL, "nspkgres": PKG_RESOURCES, "nsplain": "", "nsnative": None}


def _wheel(folder: Path, name: str, version: str, files: dict[str, str], requires: str = "") -> Path:
    """A real wheel of pure-Python `files`."""
    info = f"{name}-{version}.dist-info"
    files = {**files,
             f"{info}/METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
                                 + (f"Requires-Dist: {requires}\n" if requires else ""),
             f"{info}/WHEEL": "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n"}
    files[f"{info}/RECORD"] = "".join(f"{f},,\n" for f in (*files, f"{info}/RECORD"))
    wheel = folder / f"{name}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as z:
        for file, text in files.items():
            z.writestr(file, text)
    return wheel


def _module(version: str) -> str:
    return f"VERSION = {version!r}\n"


@pytest.fixture(scope="module")
def wheels(tmp_path_factory) -> Path:
    """What is installed beside davos (`installed/`), and what can be smuggled (`index/`)."""
    root = tmp_path_factory.mktemp("wheels")
    installed, index = root / "installed", root / "index"
    installed.mkdir()
    index.mkdir()
    for ns, init in NAMESPACES.items():
        shared = {} if init is None else {f"{ns}/__init__.py": init, f"{ns}/cloud/__init__.py": init}
        _wheel(installed, f"{ns}_core", "1.0", {**shared, f"{ns}/core.py": _module("1.0"),
                                                f"{ns}/cloud/first.py": _module("1.0")})
        for folder, version in ((installed, "1.0"), (index, "2.0")):
            _wheel(folder, f"{ns}_part", version, {f"{ns}/part/__init__.py": "from .sub import VERSION\n",
                                                   f"{ns}/part/sub.py": _module(version)})
            _wheel(folder, f"{ns}_moved", version, {f"{ns}/cloud/moved.py": _module(version)})
            # a module that only version 1.0 has
            _wheel(folder, f"{ns}_less", version, {f"{ns}/less.py": _module(version), **(
                {f"{ns}/gone.py": _module(version)} if version == "1.0" else {})})
        # single-file modules, one level down and two
        _wheel(index, f"{ns}_new", "2.0", {f"{ns}/new.py": _module("2.0")})
        _wheel(index, f"{ns}_deep", "2.0", {f"{ns}/cloud/deep.py": _module("2.0")})
        _wheel(index, f"needs_{ns}", "2.0", {f"needs_{ns}.py": f"from {ns}.cloud.dep import VERSION\n"}, f"{ns}-dep")
        # dependencies that are also installed beside davos, at version 1.0
        for dep in ("part", "moved"):
            module = f"{ns}.part" if dep == "part" else f"{ns}.cloud.moved"
            _wheel(index, f"{ns}_needs_{dep}", "2.0", {f"{ns}_needs_{dep}.py": f"from {module} import VERSION\n"},
                   f"{ns}-{dep}==2.0")
        _wheel(index, f"{ns}_dep", "2.0", {f"{ns}/cloud/dep.py": _module("2.0")})
    # what setuptools' `namespace_packages` adds to a wheel
    _wheel(index, "nspkgutil_pth", "2.0", {
        "nspkgutil/cloud/frompth.py": _module("2.0"),
        "nspkgutil_pth-nspkg.pth": "".join(
            "import sys, types, os;p = os.path.join(sys._getframe(1).f_locals['sitedir'], *%r);"
            "importlib = __import__('importlib.util');__import__('importlib.machinery');"
            "m = sys.modules.setdefault(%r, importlib.util.module_from_spec(importlib.machinery.PathFinder.find_spec(%r, "
            "[os.path.dirname(p)])));m = m or sys.modules.setdefault(%r, types.ModuleType(%r));"
            "mp = (m or []) and m.__dict__.setdefault('__path__',[]);(p not in mp) and mp.append(p)\n"
            % (tuple(name.split(".")), *[name] * 4) for name in ("nspkgutil", "nspkgutil.cloud"))})
    # every distribution of a namespace may ship its `__init__.py`, also where the imported one has none
    _wheel(index, "nsnative_old", "2.0", {"nsnative/__init__.py": PKGUTIL, "nsnative/old.py": _module("2.0")})
    for folder, version in ((installed, "1.0"), (index, "2.0")):
        _wheel(folder, "nspkgutil", version, {"nssearch/__init__.py": _module(version)})
        _wheel(folder, "ordinary", version, {"ordinary/__init__.py": "def version():\n    from .late import VERSION\n"
                                             "    return VERSION\n", "ordinary/late.py": _module(version),
                                             "ordinary/data/late2.py": _module(version)})
        # an ordinary package that lets others extend it
        _wheel(folder, "openpkg", version, {"openpkg/__init__.py": PKGUTIL + "class Something:\n    pass\n",
                                            "openpkg/late.py": _module(version)})
        _wheel(folder, "openpkg_plugin", version, {"openpkg/plugin.py": _module(version)})
        # version 2.0 no longer has the package's `__init__.py`: Python takes the one of 1.0 for the package
        _wheel(folder, "dropsinit", version, {"dropsinit/part.py": _module(version), **(
            {"dropsinit/__init__.py": "X = 1\n"} if version == "1.0" else {})})
        _wheel(folder, "editable_probe", version, {"editable_probe/__init__.py": _module("wheel")})
        # its own copy of `ordinary`, as setuptools has of what it needs
        _wheel(folder, "vendors", version, {
            "vendors/__init__.py": "import os, sys\nsys.path.insert(0, os.path.join(os.path.dirname(__file__), 'own'))\n"
                                   "from ordinary.late import VERSION\n",
            "vendors/own/ordinary/__init__.py": "", "vendors/own/ordinary/late.py": _module("own"),
            "vendors/own/ordinary-0.5.dist-info/METADATA": "Metadata-Version: 2.1\nName: ordinary\nVersion: 0.5\n"})
        _wheel(folder, "aliased", version, {"aliased/__init__.py": "import sys, json as sub\nsys.modules['aliased.sub'] = sub\n",
                                            "aliased/sub.py": _module(version)})
    _wheel(installed, "only_beside", "1.0", {"only_beside.py": _module("1.0")})
    _wheel(index, "needs_dropsinit", "2.0", {"needs_dropsinit.py": "from dropsinit.part import VERSION\n"}, "dropsinit==2.0")
    _wheel(index, "meta_ordinary", "2.0", {}, "ordinary==2.0")
    for name, requires in (("needs_ordinary", "meta-ordinary"), ("likes_ordinary", "ordinary>=1")):
        _wheel(index, name, "2.0", {f"{name}.py": "from ordinary.late import VERSION\n"}, requires)
    _wheel(index, "sloppy", "2.0", {"sloppy.py": "", "localpkg/helper.py": _module("2.0")})
    return root


@pytest.fixture(scope="module")
def ns_python(tmp_path_factory, wheels) -> Path:
    """A Python with davos and the `installed/` wheels."""
    venv = tmp_path_factory.mktemp("ns-python") / "venv"
    subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True)
    python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    for what in ([str(REPO)], ["--no-index", *map(str, sorted((wheels / "installed").iterdir()))]):
        subprocess.run([str(python), "-m", "pip", "install", "--disable-pip-version-check", *what],
                       check=True, capture_output=True, text=True)
    return python


PRELUDE = """
import importlib, json, sys
out = {{}}
def paths(*names):
    return {{n: list(sys.modules[n].__path__) for n in names}}
def smuggle(name, dist, version='2.0'):
    try:
        m = davos.smuggle(name, f'pip: {{dist}}=={{version}} --no-index --find-links={index}')
    except Exception as e:
        return [type(e).__name__, str(e)]
    return [m.VERSION if hasattr(m, 'VERSION') else None, m.__file__.startswith(str(davos.project.env_dir))]
"""


@pytest.fixture
def ns_run(ns_python, wheels, run_script, tmp_path):
    def _run(code: str, **kwargs: Any) -> dict[str, Any]:
        r = run_script(PRELUDE.format(index=wheels / "index") + code + "\nprint(json.dumps(out))\n", python=ns_python,
                       **kwargs)
        assert r.returncode == 0, r.stderr
        return json.loads(r.stdout.splitlines()[-1])

    return _run


@pytest.mark.parametrize("ns", NAMESPACES)
def test_smuggling_into_an_imported_namespace(ns_run, ns):
    """R21-I1: new parts, parts installed beside davos at another version, and dependencies are found in the Project;
    what was imported before still works; deactivating gives the `__path__`s back; the next process finds them too."""
    smuggles = f"""
out['new'] = smuggle('{ns}.new', '{ns}-new')
out['deep'] = smuggle('{ns}.cloud.deep', '{ns}-deep')
out['needs'] = smuggle('needs_{ns}', 'needs-{ns}')
out['part'] = smuggle('{ns}.part', '{ns}-part')
out['again'] = smuggle('{ns}.part', '{ns}-part')
import {ns}.core
out['core'] = {ns}.core.VERSION
"""
    res = ns_run(f"""
import {ns}.core, {ns}.cloud.first
before, objects = paths('{ns}', '{ns}.cloud'), [{ns}.__path__, {ns}.cloud.__path__]
import davos
davos.project = 'one'
{smuggles}
project, during = davos.project, paths('{ns}', '{ns}.cloud')
out['first'] = [p.startswith(str(project.env_dir)) for p in (during['{ns}'][0], during['{ns}.cloud'][0])]
davos.project = 'two'
out['switched'] = paths('{ns}', '{ns}.cloud') == before
davos.project = 'one'
out['back'] = paths('{ns}', '{ns}.cloud') == during
davos.project = None
out['off'] = paths('{ns}', '{ns}.cloud') == before
out['same'] = [{ns}.__path__ is objects[0], {ns}.cloud.__path__ is objects[1]]
""")
    found = {"new": ["2.0", True], "deep": ["2.0", True], "needs": ["2.0", True], "part": ["2.0", True],
             "again": ["2.0", True], "core": "1.0"}
    assert res == {**found, "first": [True, True], "switched": True, "back": True, "off": True, "same": [True, True]}
    # a rerun (restart): everything is installed already, and the namespace is imported first again
    assert ns_run(f"import {ns}.core, {ns}.cloud.first\nimport davos\ndavos.project = 'one'\n{smuggles}") == found
    # ... or only by what is smuggled
    assert ns_run(f"import davos\ndavos.project = 'one'\n{smuggles}") == found


def test_projects_off(ns_python, ns_run, wheels):
    """With Projects off, packages land beside the imported ones, where the namespace's `__path__` already points."""
    code = """
import {ns}.core, {ns}.cloud.first
before = paths('{ns}', '{ns}.cloud')
import davos
davos.project = None
env = __import__('pathlib').Path(sys.prefix)
def off(name, dist):
    m = davos.smuggle(name, f'pip: {{dist}}==2.0 --no-index --find-links={index}')
    return [m.VERSION, env in __import__('pathlib').Path(m.__file__).parents]
out['{ns}'] = [off('{ns}.new', '{ns}-new'), off('{ns}.cloud.deep', '{ns}-deep'), off('{ns}.part', '{ns}-part'),
               paths('{ns}', '{ns}.cloud') == before]
"""
    pip = [str(ns_python), "-m", "pip", "--disable-pip-version-check"]
    try:
        for ns in NAMESPACES:
            res = ns_run(code.format(ns=ns, index=wheels / "index"), env={"DAVOS_ALLOW_OUTSIDE_PROJECT": "1"})
            assert res == {ns: [["2.0", True]] * 3 + [True]}
    finally:  # (the other tests share this Python)
        subprocess.run([*pip, "uninstall", "-qy", *(f"{ns}-{d}" for ns in NAMESPACES for d in ("new", "deep", "part"))],
                       check=True, capture_output=True)
        subprocess.run([*pip, "install", "-q", "--no-index", *(str(next((wheels / "installed").glob(f"{ns}_part-*")))
                                                                for ns in NAMESPACES)], check=True, capture_output=True)


def test_distribution_named_like_the_namespace(ns_run):
    """Hosted Colab has a distribution `google` whose only module is `googlesearch`: `import google` isn't it."""
    res = ns_run("import nspkgutil.core\nimport davos\nfrom davos.core import engine\n"
                 "out['startup'] = engine.imported_at_startup('nspkgutil')\n"
                 "out['loaded'] = engine.loaded_version('nspkgutil')\nout['search'] = smuggle('nssearch', 'nspkgutil')")
    assert res == {"startup": False, "loaded": None, "search": ["2.0", True]}


def test_undeclared_namespace_imported_after_the_project(ns_run):
    """Python itself finds only the first directory of such a package; davos links it when the import fails."""
    res = ns_run("import davos\nout['new'] = smuggle('nsplain.new', 'nsplain-new')\n"
                 "out['deep'] = smuggle('nsplain.cloud.deep', 'nsplain-deep')")
    assert res == {"new": ["2.0", True], "deep": ["2.0", True]}


@pytest.mark.parametrize("ns", NAMESPACES)
def test_part_beside_davos_when_nothing_is_imported(ns_run, ns):
    """R22-I1: the Project's version is loaded, whatever imports it, and nothing is imported ahead of time."""
    first = f"""
import davos
out['part'] = smuggle('{ns}.part', '{ns}-part')
out['moved'] = smuggle('{ns}.cloud.moved', '{ns}-moved')
out['again'] = smuggle('{ns}.part', '{ns}-part')
"""
    assert ns_run(first) == {"part": ["2.0", True], "moved": ["2.0", True], "again": ["2.0", True]}
    assert ns_run(first) == {"part": ["2.0", True], "moved": ["2.0", True], "again": ["2.0", True]}
    # a dependency
    for dep in ("part", "moved"):
        needs = f"import davos\ndavos.project = 'deps'\nout['needs'] = smuggle('{ns}_needs_{dep}', '{ns}-needs-{dep}')"
        assert ns_run(needs) == ns_run(needs) == {"needs": ["2.0", True]}
    # a plain import, after the package was smuggled and without that
    plain = f"""
import {ns}.part, {ns}.cloud.moved, {ns}.core
out['plain'] = [{ns}.part.VERSION, {ns}.cloud.moved.VERSION, {ns}.core.VERSION]
"""
    res = ns_run(f"import davos\nout['ahead'] = '{ns}' in sys.modules\ndavos.smuggle('{ns}', 'pip: {ns}-core==1.0')\n{plain}")
    assert res == {"ahead": False, "plain": ["2.0", "2.0", "1.0"]}
    assert ns_run(f"import davos\n{plain}") == {"plain": ["2.0", "2.0", "1.0"]}
    # with the Project off again, the versions beside davos are found, and davos's finder is gone (only that one is
    # counted: importing an older setuptools' `pkg_resources` adds one too)
    count = ("out.setdefault('finders', []).append(sum(type(f).__module__ == 'davos.core.namespaces' "
             "for f in sys.meta_path))\n")
    assert ns_run(f"import davos\n{count}davos.project = None\n{plain}\n{count}") == {
        "plain": ["1.0"] * 3, "finders": [1, 0]}


def test_repeated_smuggle_after_switching_projects(ns_run):
    res = ns_run("""
import davos
for project in ('one', 'two', 'one'):
    davos.project = project
    out[project] = [*out.get(project, []), smuggle('nsplain.part', 'nsplain-part')[0]]
""")
    assert res == {"one": ["2.0", "2.0"], "two": ["2.0"]}


@pytest.mark.parametrize("first", ["", "import openpkg\n"])
def test_plugin_that_is_also_beside_davos(ns_run, first):
    """R22-I1: in a package with code of its own, which its `__init__` lets others extend."""
    code = f"{first}import davos\nout['plugin'] = smuggle('openpkg.plugin', 'openpkg-plugin')\n" \
           "import openpkg.late\nout['late'] = openpkg.late.VERSION"
    assert ns_run(code) == ns_run(code) == {"plugin": ["2.0", True], "late": "1.0"}


def test_version_that_python_cannot_load_is_an_error(ns_run):
    """R22-I1: never another version without a word. The same error again when it is repeated, and in the next process."""
    code = """
import davos
out['first'] = smuggle('dropsinit.part', 'dropsinit')
out['again'] = smuggle('dropsinit.part', 'dropsinit')
out['dependency'] = smuggle('needs_dropsinit', 'needs-dropsinit')
out['dependency again'] = smuggle('needs_dropsinit', 'needs-dropsinit')
"""
    for res in (ns_run(code), ns_run(code)):
        for kind, message in res.values():
            assert kind == "SmugglerError", message
            assert "dropsinit 2.0" in message and "dropsinit 1.0" in message and "already imported" not in message
            assert "Restart" not in message  # (it would not help)


@pytest.mark.parametrize("ns", NAMESPACES)
def test_module_that_only_the_other_version_has_is_an_error(ns_run, ns):
    res = ns_run(f"""
import davos
out['less'] = smuggle('{ns}.less', '{ns}-less')
out['gone'] = smuggle('{ns}.gone', '{ns}-less')
out['less again'] = smuggle('{ns}.less', '{ns}-less')
""")
    assert res["less"] == res["less again"] == ["2.0", True]
    kind, message = res["gone"]
    assert kind == "SmugglerError" and f"{ns}-less 2.0" in message and f"{ns}-less 1.0" in message, message


def test_other_version_imported_before_a_satisfied_smuggle(ns_run):
    """What the onion's distribution only depends on is compared too, if it is what is smuggled."""
    assert ns_run("import davos\nout['x'] = smuggle('ordinary', 'meta-ordinary')") == {"x": [None, True]}
    kind, message = ns_run("import ordinary\nimport davos\nout['x'] = smuggle('ordinary', 'meta-ordinary')")["x"]
    assert kind == "ImportedPackageConflictError" and "ordinary 1.0 is already imported" in message


def test_dependency_imported_before_at_another_version(ns_run):
    """In a new process the installer has nothing to do, so no plan shows the conflict the first run would have had."""
    code = """
import davos
out['needs'] = smuggle('needs_ordinary', 'needs-ordinary')
out['likes'] = smuggle('likes_ordinary', 'likes-ordinary')
"""
    assert ns_run(code) == {"needs": ["2.0", True], "likes": ["2.0", True]}
    res = ns_run("import ordinary\n" + code)
    assert res["needs"][0] == "ImportedPackageConflictError" and "ordinary 1.0 is already imported" in res["needs"][1]
    assert res["likes"] == ["1.0", True]  # (1.0 meets its requirement, as if pip had been asked)


def test_local_file_in_the_way_is_an_error(ns_run, tmp_path):
    """The notebook's own package has a module of the same name."""
    (tmp_path / "localpkg").mkdir()
    (tmp_path / "localpkg" / "__init__.py").write_text("")
    (tmp_path / "localpkg" / "helper.py").write_text("VERSION = 'local'\n")
    kind, message = ns_run("import davos\nout['x'] = smuggle('localpkg.helper', 'sloppy')")["x"]
    assert kind == "SmugglerError" and str(tmp_path / "localpkg" / "helper.py") in message


def test_no_false_error(ns_run, wheels):
    """Satisfied beside davos; no list of files; a module that stands for another one; a package's own copy of another."""
    res = ns_run("""
import davos
out['beside'] = smuggle('only_beside', 'only-beside', '1.0')
out['aliased'] = davos.smuggle('aliased.sub', 'pip: aliased==1.0').__name__
out['part'] = smuggle('nsplain.part', 'nsplain-part', '1.0')
import importlib.metadata
record = importlib.metadata.distribution('only-beside')._path / 'RECORD'
text = record.read_text()
record.unlink()
try:
    out['no list'] = smuggle('only_beside', 'only-beside', '1.0')
finally:
    record.write_text(text)
davos.project.ensure_env()
from davos.core import engine
engine._install(engine.SmuggleRequest('ordinary', engine._parse('ordinary', 'pip: ordinary==2.0 --no-index --find-links='
                                                                + INDEX), False))
out['own copy'] = smuggle('vendors', 'vendors', '1.0')
""".replace("INDEX", repr(str(wheels / "index"))))
    assert res == {"own copy": ["own", False], "beside": ["1.0", False], "aliased": "json", "part": ["1.0", False], "no list": ["1.0", False]}


@pytest.mark.parametrize("version", ["1.0", "2.0"])
@pytest.mark.parametrize("layout", ["flat", "src"])
def test_editable_install_wins_over_the_version_beside_davos(ns_run, tmp_path, layout, version):
    """setuptools adds the one layout through a finder on `sys.meta_path`, the other through a `.pth` file's path."""
    project = tmp_path / "checkout"
    package = project / ("src" if layout == "src" else "") / "editable_probe"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("VERSION = 'checkout'\n")
    (project / "pyproject.toml").write_text(
        f'[project]\nname = "editable-probe"\nversion = "{version}"\n[build-system]\nrequires = ["setuptools>=77"]\n'
        'build-backend = "setuptools.build_meta"\n')
    smuggle = f"out['x'] = davos.smuggle('editable_probe', 'pip: -e {project}').VERSION\n"
    fresh = "sys.modules.pop('editable_probe')\nimport editable_probe\n"
    code = f"""
import davos
before = list(sys.meta_path), list(sys.path)
{smuggle}
davos.project = 'other'
out['left'] = [f for f in sys.meta_path if f not in before[0] and '__editable__' in getattr(f, '__module__', '')]
{fresh}out['other'] = editable_probe.VERSION
davos.project = first
{fresh}out['back'] = editable_probe.VERSION
davos.project = 'other'
# (repeated: what is loaded already stays)
{smuggle.replace("'x'", "'repeated'")}
""".replace("before = ", "first = davos.project\nbefore = ")
    assert ns_run(code) == {"x": "checkout", "left": [], "other": "wheel", "back": "checkout", "repeated": "checkout"}
    assert ns_run(f"import davos, editable_probe\nout['plain'] = editable_probe.VERSION\n{smuggle}") == {
        "plain": "checkout", "x": "checkout"}


@pytest.mark.parametrize("ns", NAMESPACES)
def test_imported_part_of_a_namespace_is_a_conflict(ns_run, ns):
    """R21-I1, M1: what is imported of a distribution counts, not that its namespace is."""
    res = ns_run(f"""
import {ns}.core, {ns}.part
import davos
from davos.core import engine
out['loaded'] = [engine.loaded_version(d) for d in ('{ns}-core', '{ns}-part')]
out['part'] = smuggle('{ns}.part', '{ns}-part')
out['env'] = davos.project.freeze()
out['new'] = smuggle('{ns}.new', '{ns}-new')
""")
    kind, message = res["part"]
    assert kind == "ImportedPackageConflictError" and f"{ns}-part 1.0 is already imported" in message
    assert f"change {ns}-part in the environment that runs this code." in message, message
    assert res["loaded"] == ["1.0", "1.0"] and res["env"] == "" and res["new"] == ["2.0", True]


@pytest.mark.parametrize("ns", NAMESPACES)
def test_part_of_a_namespace_that_is_not_imported(ns_run, ns):
    """R21-M1: no conflict, and no part in the advice that the package was imported."""
    res = ns_run(f"""
import {ns}.core
import davos
from davos.core import engine
out['loaded'] = [engine.loaded_version(d) for d in ('{ns}-core', '{ns}-part')]
out['startup'] = [engine.imported_at_startup(d) for d in ('{ns}-core', '{ns}-part')]
target = davos.project.ensure_env()
out['pins'] = sorted(d for d in engine._imported_parent_pins(target, engine._parse('x', 'uv: x')) if 'ns' in d)
import {ns}.part
out['after'] = [engine.loaded_version('{ns}-part'), engine.imported_at_startup('{ns}-part')]
out['conflict'] = smuggle('{ns}.part', '{ns}-part')
""")
    assert res["loaded"] == ["1.0", None] and res["startup"] == [True, False] and res["pins"] == [f"{ns}-core"]
    assert res["after"] == ["1.0", False]
    # a restart helps with this one
    assert res["conflict"][0] == "ImportedPackageConflictError" and "Restart the interpreter, or smuggle this before " \
        f"importing {ns}-part." in res["conflict"][1]


def test_native_namespace_and_a_part_with_an_init_file(ns_run):
    """Python takes the Project's `__init__.py` for another package, and stops following `sys.path`."""
    res = ns_run("import nsnative.core, nsnative.part\nbefore, own = paths('nsnative'), nsnative.__path__\nimport davos\n"
                 "out['old'] = smuggle('nsnative.old', 'nsnative-old')\nimport nsnative.cloud.first\n"
                 "davos.project = None\nout['off'] = [paths('nsnative') == before, nsnative.__path__ is own]")
    assert res == {"old": ["2.0", True], "off": [True, True]}


def test_pth_file_that_adds_to_a_namespace(ns_run):
    """A `*-nspkg.pth` file appends to the `__path__` by itself: davos puts the Project first, and undoes it too."""
    res = ns_run("""
import nspkgutil.core, nspkgutil.cloud.first
before = paths('nspkgutil', 'nspkgutil.cloud')
import davos
out['pth'] = smuggle('nspkgutil.cloud.frompth', 'nspkgutil-pth')
env = str(davos.project.env_dir)
out['paths'] = [[p.startswith(env) for p in v] for v in paths('nspkgutil', 'nspkgutil.cloud').values()]
davos.project = None
out['off'] = paths('nspkgutil', 'nspkgutil.cloud') == before
""")
    assert res == {"pth": ["2.0", True], "paths": [[True, False]] * 2, "off": True}


def test_ordinary_package_never_gets_a_project_directory(ns_run):
    """Two versions of one package must not mix: not its submodules, nor a folder in it without an `__init__.py`."""
    res = ns_run("import davos\nout['ordinary'] = smuggle('ordinary', 'ordinary')\n"
                 "out['openpkg'] = smuggle('openpkg', 'openpkg')\nout['plugin'] = smuggle('openpkg.plugin', 'openpkg-plugin')")
    assert res == {"ordinary": [None, True], "openpkg": [None, True], "plugin": ["2.0", True]}
    res = ns_run("""
import ordinary, openpkg
before = paths('ordinary', 'openpkg')
import davos
out['unchanged'] = paths('ordinary', 'openpkg') == before
import openpkg.late, ordinary.data.late2
out['versions'] = [ordinary.version(), openpkg.late.VERSION, ordinary.data.late2.VERSION]
out['ordinary'], out['openpkg'] = smuggle('ordinary', 'ordinary')[0], smuggle('openpkg', 'openpkg')[0]
""")
    assert res == {"unchanged": True, "versions": ["1.0"] * 3, "ordinary": "ImportedPackageConflictError",
                   "openpkg": "ImportedPackageConflictError"}


def test_plugin_of_an_imported_package_that_others_may_extend(ns_run):
    res = ns_run("import openpkg\nimport davos\nout['plugin'] = smuggle('openpkg.plugin', 'openpkg-plugin')\n"
                 "import openpkg.late\nout['late'] = openpkg.late.VERSION")
    assert res == {"plugin": ["2.0", True], "late": "1.0"}


def test_the_notebooks_own_package_is_no_namespace(ns_run, tmp_path):
    """A package that no distribution installed keeps its `__path__`, though a smuggled one has files below its name."""
    (tmp_path / "localpkg").mkdir()
    (tmp_path / "localpkg" / "__init__.py").write_text("")
    res = ns_run("import localpkg\nbefore = paths('localpkg')\nimport davos\nout['sloppy'] = smuggle('sloppy', 'sloppy')\n"
                 "out['unchanged'] = paths('localpkg') == before")
    assert res == {"sloppy": [None, True], "unchanged": True}


@pytest.mark.parametrize(("source", "shared"), [
    (PKGUTIL, True), (PKG_RESOURCES, True),
    ('# Copyright\n"""Google namespace package."""\n' + PKGUTIL, True),
    ("from pkgutil import extend_path\n__path__ = extend_path(__path__, __name__)\n__version__ = '1'\n", True),
    ("__import__('pkg_resources').declare_namespace(__name__)\n", True),
    (PKGUTIL + "from .core import x\n", False), (PKGUTIL + "import os\n", False),
    ("", False), ('"""extend_path and declare_namespace"""\n', False), ("__path__ = []\n", False),
    ("def f():\n", False), ("x = '\xe9'\n", False),
])
def test_is_shared_init(tmp_path, source, shared):
    init = tmp_path / "__init__.py"
    init.write_bytes(source.encode("latin-1"))
    assert is_shared_init(init) is shared
    assert not is_shared_init(tmp_path / "none" / "__init__.py")
