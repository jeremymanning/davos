"""Packages imported from a Project whose files are then deleted or moved (`remove()`, `rename()`, or by others)."""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from .helpers import Kernel, run_in_kernel
from .test_namespaces import _wheel
from .test_restart import LOOP_NOTE, NO_WAIT, WAITING, last_json, markers
from .test_sources import _project


@pytest.fixture
def index(tmp_path) -> Path:
    """Wheels: `gadget` (two versions), two packages that need it, and a part of the namespace package `nsgone`."""
    folder = tmp_path / "index"
    folder.mkdir()
    for version in ("1.0", "2.0"):
        _wheel(folder, "gadget", version, {
            "gadget/__init__.py": f"VERSION = {version!r}\ndef late():\n    from . import later\n    return later.X\n",
            "gadget/sub.py": "Y = 1\n", "gadget/later.py": "X = 1\n"})
    for name in ("needs_gadget", "also_needs_gadget"):
        _wheel(folder, name, "1.0", {f"{name}.py": "from gadget import VERSION\n"}, "gadget")
    _wheel(folder, "other", "1.0", {"other.py": "VERSION = '1.0'\n"})
    _wheel(folder, "nsgone_part", "1.0", {"nsgone/part.py": "VERSION = '1.0'\n"})
    return folder


@pytest.fixture
def run(run_script, index) -> Callable[..., Any]:
    """Runs code that fills `out` in a new process, and returns that."""
    setup = f"""
import davos, json, os, pathlib, shutil, sys, warnings
davos.suppress_stdout = True
out = {{}}
def pip(requirement):
    return f'pip: {{requirement}} --no-index --find-links={index}'
def attempt(name, onion=None):
    try:
        found = davos.smuggle(name, onion)
    except Exception as e:
        return [type(e).__name__, str(e)]
    return ['ok', str(getattr(found, '__file__', found))]
def recorded(action):
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        action()
    return [str(w.message) for w in caught]
"""

    def _run(code: str, python: Path | str = sys.executable, env: dict[str, str] | None = None) -> Any:
        r = run_script(f"{setup}{code}\nprint(json.dumps(out))\n", python=python, env=env)
        assert r.returncode == 0, r.stderr
        return json.loads(r.stdout.splitlines()[-1])

    return _run


def gone(module: str, file: str, name: str) -> list[str]:
    return ["SmugglerError",
            f"{module} was imported from {file}, which no longer exists (e.g., because its Project was removed or "
            f"renamed). Restart the interpreter, then smuggle {name} again."]


def stale_warning(project: str, done: str, names: str) -> str:
    return (f"The files of Project {project!r} were {done}, and what was imported from them may stop working: {names}. "
            "Restart the interpreter before using it again.")


# what is done to the Project `first`, and what the warning says of it (none for what davos doesn't do itself)
ACTIONS = {
    "remove": ("p.remove(yes=True)", "deleted"),
    "rename": ("p.rename('second')", "moved"),
    "remove-inactive": ("davos.project = 'another'; p.remove(yes=True)", "deleted"),
    "rename-inactive": ("davos.project = 'another'; p.rename('second')", "moved"),
    "deleted-by-others": ("shutil.rmtree(p.env_dir)", None),
}


@pytest.mark.parametrize("action", ACTIONS)
def test_smuggling_again_says_to_restart(run, action):
    """Every form of smuggle, for a package imported from files that are gone."""
    code, done = ACTIONS[action]
    out = run(f"""
davos.project = 'first'
p = davos.project
out['first'] = attempt('gadget.sub', pip('gadget==1.0'))[0]
import gadget
out['file'], out['sub'] = gadget.__file__, gadget.sub.__file__
def act():
    {code}
out['warnings'] = recorded(act)
out['again'] = [attempt(name, onion) for name in ('gadget', 'gadget.sub', 'gadget.late', 'gadget.VERSION')
                for onion in (pip('gadget==1.0'), pip('gadget==2.0'), None)]
out['exists'] = os.path.exists(out['file'])
# a package not imported yet is installed, as before
out['other'] = attempt('other', pip('other'))
out['in_project'] = out['other'][1].startswith(str(davos.project.env_dir)) and os.path.exists(out['other'][1])
""")
    assert out["first"] == "ok" and out["exists"] is False
    assert out["warnings"] == ([] if done is None else [stale_warning("first", done, "gadget")])
    names = ("gadget", "gadget.sub", "gadget.late", "gadget.VERSION")
    assert out["again"] == [gone("gadget", out["file"], name) for name in names for _ in range(3)]
    if done is None:
        # davos rebuilds no environment that someone else has damaged
        assert out["other"][0] == "ProjectEnvironmentError" and "incomplete" in out["other"][1], out
    else:
        assert out["other"][0] == "ok" and out["in_project"], out


# what another object for the Project in use does to it, and what the warning says
OTHER_OBJECT = {"remove": ("remove(yes=True)", "deleted"), "rename": ("rename('second')", "moved")}


@pytest.mark.parametrize("in_use", ["in use", "deactivated by hand"])
@pytest.mark.parametrize("action", OTHER_OBJECT)
def test_the_project_in_use_changed_through_another_object(run, tmp_path, action, in_use):  # R30-F3
    """`davos.project` is as if its own method had been called: its packages, child processes, warnings, smuggles."""
    code, done = OTHER_OBJECT[action]
    script = f"""
import importlib.util, subprocess
def see():
    child = 'import importlib.util as u; spec = u.find_spec("gadget"); print(spec and spec.origin)'
    spec = importlib.util.find_spec('other')
    return dict(
        name=davos.project.name, env=davos.project.env_exists(), active=davos.project._active,
        on_path=[entry for entry in sys.path if os.environ['DAVOS_HOME'] in entry],
        plain=spec and spec.origin, gone=[entry for entry in sys.path if 'projects' in entry and not os.path.exists(entry)],
        child=subprocess.run([sys.executable, '-c', child], capture_output=True, text=True).stdout.strip(),
        variable=os.environ.get('DAVOS_CHILD_PROJECT', '').split(chr(10))[2:], smuggled=dict(davos.config.smuggled))
davos.project = 'first'
out['setup'] = [attempt('gadget', pip('gadget==1.0'))[0], davos.project.target and attempt('other', pip('other'))[0]]
del sys.modules['other']
if {in_use == "deactivated by hand"}:
    davos.project.deactivate()
p = THROUGH
out['same object'] = p is davos.project
out['warnings'] = recorded(lambda: p.{code})
out['in use'] = see()
out['again'] = attempt('gadget', pip('gadget==1.0'))
# the next install and the packages that are there are the Project's own
davos.project.activate()
out['other'] = attempt('other', pip('other'))
out['after'] = see()
"""
    own, other = (run(script.replace("THROUGH", through), env={"DAVOS_HOME": str(tmp_path / "home" / str(i))})
                  for i, through in enumerate(("davos.project", "davos.get_project('first')")))
    assert own.pop("same object") is True and other.pop("same object") is False
    assert own["setup"] == ["ok", "ok"] and own["warnings"] == [stale_warning("first", done, "gadget")]
    assert own["again"][0] == "SmugglerError" and own["other"][0] == "ok"
    for seen in (own["in use"], own["after"]):
        assert seen["name"] == ("second" if action == "rename" else "first") and seen["gone"] == []
    assert own["in use"]["active"] is (in_use == "in use")
    renamed_in_use = action == "rename" and in_use == "in use"
    assert bool(own["in use"]["on_path"]) is bool(own["in use"]["plain"]) is bool(own["in use"]["variable"]) is renamed_in_use
    assert ("gadget.py" in own["in use"]["child"] or "gadget/__init__.py" in own["in use"]["child"]) is renamed_in_use
    # (the two ran with homes of their own)
    assert json.loads(json.dumps(other).replace("/home/1/", "/home/0/")) == own


@pytest.mark.skipif(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), reason="needs permissions that bind")
@pytest.mark.parametrize("action", OTHER_OBJECT)
def test_failing_through_another_object_keeps_the_project_in_use(run, action):  # R30-F3
    """Nothing was deleted or moved: a plain `import` from the Project still works."""
    out = run(f"""
davos.project = 'first'
out['setup'] = attempt('gadget', pip('gadget==1.0'))[0]
del sys.modules['gadget']
in_use, before = davos.project, list(sys.path)
projects = in_use.project_dir.parent
# (neither listed, so not deleted, nor can the folder's entry be changed)
in_use.project_dir.chmod(0o300)
projects.chmod(0o500)
try:
    davos.get_project('first').{OTHER_OBJECT[action][0]}
    out['error'] = None
except OSError as e:
    out['error'] = type(e).__name__
finally:
    projects.chmod(0o755)
    in_use.project_dir.chmod(0o755)
import gadget
out['found'] = [davos.project is in_use, in_use.name, in_use._active, sys.path == before, gadget.VERSION]
""")
    assert out == {"setup": "ok", "error": "PermissionError", "found": [True, "first", True, True, "1.0"]}


def test_a_moved_notebooks_project_is_used_right_after_the_rename(nb_env, tmp_path, index):  # R30-F3
    """The notebook is opened at its new path, and its Project linked to that: a plain `import` finds the packages."""
    onion = f"--no-index --find-links={index}"
    old, new = Path(nb_env["JPY_SESSION_NAME"]), tmp_path / "moved.ipynb"
    run_in_kernel(["import davos\ndavos.suppress_stdout = True",
                   f"smuggle gadget  # pip: gadget==2.0 {onion}\nsmuggle other  # pip: other {onion}"], nb_env)
    old.rename(new)
    out = run_in_kernel(["import davos, json, subprocess, sys, warnings", f"""
in_use = davos.project
with warnings.catch_warnings(record=True) as caught:
    warnings.simplefilter('always')
    davos.get_project({str(old)!r}).rename({str(new)!r})
import gadget
child = subprocess.run([sys.executable, '-c', 'import other; print(other.__file__)'], capture_output=True, text=True)
env = str(davos.project.env_dir)
print(json.dumps([davos.project is in_use, davos.project.name, gadget.VERSION, gadget.__file__.startswith(env),
                  child.stdout.startswith(env), [str(w.message) for w in caught],
                  [p.name for p in davos.all_projects]]))
"""], nb_env | {"JPY_SESSION_NAME": str(new)})
    assert json.loads(out.splitlines()[-1]) == [True, str(new), "2.0", True, True, [], [str(new)]]


@pytest.mark.parametrize("action", ["p.remove(yes=True)", "p.rename('second')"])
def test_after_the_advised_restart_it_works(run, action):
    """A new process installs the package again (`remove()`), or finds it in the renamed Project."""
    run(f"davos.project = 'first'\np = davos.project\nattempt('gadget', pip('gadget==1.0'))\n{action}")
    out = run("davos.project = 'second'\nout['again'] = attempt('gadget', pip('gadget==1.0'))\n"
              "import gadget\nout['late'] = gadget.late()")
    assert out["again"][0] == "ok" and out["late"] == 1


@pytest.mark.parametrize("action", ["p.remove(yes=True)", "p.rename('second')"])
def test_what_is_loaded_from_elsewhere_is_unaffected(run, tmp_path, action):
    """The environment's packages, the standard library, and an editable checkout outside the Project: no warning,
    and the same modules when smuggled again. In the usual order (nothing imported yet) nothing is said either."""
    checkout = _project(tmp_path / "checkout", "checkout")
    out = run(f"""
davos.project = 'first'
p = davos.project
onions = {{'json': None, 'tqdm': 'pip: tqdm', 'packaging.version': None, 'samever': 'pip: -e {checkout}'}}
before = {{name: attempt(name, onion) for name, onion in onions.items()}}
modules = {{name: sys.modules[name] for name in onions}}
out['before'] = before
p.ensure_env()
out['warnings'] = recorded(lambda: {action})
out['same'] = {{name: attempt(name, onion) == before[name] and sys.modules[name] is modules[name]
               for name, onion in onions.items()}}
""")
    assert {result[0] for result in out["before"].values()} == {"ok"}, out
    assert out["warnings"] == []
    assert set(out["same"].values()) == {True}, out


@pytest.mark.parametrize("action", ["p.remove(yes=True)", "p.rename('second')"])
def test_what_pth_files_import_is_not_named(run, index, plain_venv, uv_exe, tmp_path, action):  # R28-M1
    """setuptools' `_distutils_hack` and the finder it writes for an editable install: nobody imported them, and
    smuggling again works. What was really imported is named, also from a namespace package that a `.pth` file makes."""
    checkout = tmp_path / "checkout"
    (checkout / "flatpkg").mkdir(parents=True)
    (checkout / "flatpkg" / "__init__.py").write_text("X = 1\n")
    (checkout / "pyproject.toml").write_text(
        '[build-system]\nrequires = ["setuptools"]\nbuild-backend = "setuptools.build_meta"\n'
        '[project]\nname = "flatpkg"\nversion = "0.1"\n[tool.setuptools]\npackages = ["flatpkg"]\n')
    _wheel(index, "nspth_part", "1.0", {
        "nspth/part.py": "X = 1\n",
        "nspth_part-nspkg.pth": "import sys, types; sys.modules.setdefault('nspth', types.ModuleType('nspth'))"
                                ".__path__ = [sys._getframe(1).f_locals['sitedir'] + '/nspth']\n"})
    out = run(f"""
import importlib.util
assert importlib.util.find_spec('setuptools') is None  # the environment running davos has none
davos.project = 'first'
p = davos.project
def smuggle_all():
    return [attempt('flatpkg', 'uv: -e {checkout}'), attempt('no_such_module', 'uv: setuptools==75.8.0')[0]]
def imported():
    return sorted(n for n in sys.modules if n == '_distutils_hack' or n.startswith('__editable__'))
out['first'] = smuggle_all()
out['imported'] = imported()
out['warnings'] = recorded(lambda: {action})
out['again'] = smuggle_all()
davos.project.remove(yes=True)
davos.project = 'third'
attempt('nspth.part', pip('nspth-part').replace('pip:', 'uv:'))
import nspth.part
p = davos.project
out['named'] = recorded(lambda: p.remove(yes=True))
""", plain_venv, {"PATH": f"{uv_exe.parent}{os.pathsep}{os.environ['PATH']}"})
    assert out["first"][0] == ["ok", str(checkout / "flatpkg" / "__init__.py")], out
    assert out["imported"] == ["__editable___flatpkg_0_1_finder", "_distutils_hack"]
    assert out["warnings"] == []
    assert out["again"] == out["first"]
    assert out["named"] == [stale_warning("third", "deleted", "nspth")]


def test_module_in_a_zip_file_is_gone_when_the_zip_file_is(run):  # R28-M2
    out = run("""
import zipfile
davos.project = 'first'
p = davos.project
p.ensure_env()
archive = p.site_packages_dir / 'zipped.zip'
with zipfile.ZipFile(archive, 'w') as z:
    z.writestr('zmod.py', 'X = 1')
    z.writestr('zpkg/__init__.py', '')
    z.writestr('zpkg/sub.py', '')
sys.path.append(str(archive))
import zmod, zpkg.sub
out['file'] = zmod.__file__
out['there'] = [attempt(name) for name in ('zmod', 'zpkg.sub')]
out['warnings'] = recorded(lambda: p.remove(yes=True))
out['gone'] = attempt('zmod')
""")
    assert [result[0] for result in out["there"]] == ["ok", "ok"], out
    assert out["warnings"] == [stale_warning("first", "deleted", "zmod, zpkg")]
    assert out["gone"] == gone("zmod", out["file"], "zmod")


def test_lazy_module_whose_file_is_gone(run):  # R28-M3
    """A module that loads itself on first use (`importlib.util.LazyLoader`) gets the same error."""
    out = run("""
import importlib.util
davos.project = 'first'
p = davos.project
p.ensure_env()
file = p.site_packages_dir / 'lazymod.py'
file.write_text('X = 1')
spec = importlib.util.spec_from_file_location('lazymod', file)
spec.loader = importlib.util.LazyLoader(spec.loader)
module = sys.modules['lazymod'] = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
out['file'] = str(file)
out['warnings'] = recorded(lambda: p.remove(yes=True))
out['gone'] = attempt('lazymod')
""")
    assert out["warnings"] == [stale_warning("first", "deleted", "lazymod")]
    assert out["gone"] == gone("lazymod", out["file"], "lazymod")


def test_each_call_warns_only_about_what_it_did(run):  # R28-M4
    out = run("""
davos.project = 'first'
p = davos.project
attempt('gadget', pip('gadget==1.0'))
out['remove'] = recorded(lambda: p.remove(yes=True))
out['remove again'] = recorded(lambda: p.remove(yes=True))
attempt('other', pip('other'))
out['rename'] = recorded(lambda: p.rename('second'))
out['remove renamed'] = recorded(lambda: p.remove(yes=True))
davos.project = 'first'
out['remove new'] = recorded(lambda: davos.project.remove(yes=True))
davos.project = 'third'
p = davos.project
p.ensure_env()
(p.site_packages_dir / 'mine.py').write_text('')
import mine
shutil.rmtree(p.env_dir)
out['deleted by others'] = recorded(lambda: p.remove(yes=True))
""")
    assert out == {
        "remove": [stale_warning("first", "deleted", "gadget")], "remove again": [],
        "rename": [stale_warning("first", "moved", "other")], "remove renamed": [], "remove new": [],
        "deleted by others": []}


def test_after_a_rename_that_only_changes_case_remove_still_warns(run):  # R29-F1
    """The modules keep the old spelling in `__file__`, which still names their files on macOS."""
    out = run("""
davos.project = 'first'
p = davos.project
attempt('gadget', pip('gadget==1.0'))
import gadget
out['rename'] = recorded(lambda: p.rename('FIRST'))
out['there'] = os.path.exists(gadget.__file__)
out['folder'] = p.project_dir.name
out['remove'] = recorded(lambda: p.remove(yes=True))
out['gone'] = not os.path.exists(gadget.__file__)
""")
    assert out["folder"] == "FIRST" and out["gone"]
    if out["there"]:  # a file system that ignores case
        assert out["rename"] == [] and out["remove"] == [stale_warning("FIRST", "deleted", "gadget")]
    else:
        assert out["rename"] == [stale_warning("first", "moved", "gadget")] and out["remove"] == []


def test_modules_reached_through_links_are_named(run, tmp_path):  # R29-F1
    """What counts is the folder: reached through a link to it, or itself holding links to elsewhere."""
    out = run(f"""
outside = pathlib.Path({str(tmp_path / 'outside')!r})
(outside / 'folder').mkdir(parents=True)
for name in ('linkedfile.py', 'folder/infolder.py', 'unrelated.py'):
    (outside / name).write_text('')
davos.project = 'first'
p = davos.project
p.ensure_env()
site = p.site_packages_dir
(site / 'linkedfile.py').symlink_to(outside / 'linkedfile.py')
(site / 'folder').symlink_to(outside / 'folder')
(site / 'real').mkdir()
(site / 'real' / 'throughlink.py').write_text('')
(outside / 'link').symlink_to(site / 'real')
sys.path += [str(site / 'folder'), str(outside / 'link'), str(outside)]
import infolder, linkedfile, throughlink, unrelated
out['files'] = [m.__file__ for m in (infolder, linkedfile, throughlink, unrelated)]
out['warnings'] = recorded(lambda: p.remove(yes=True))
out['exist'] = [os.path.exists(file) for file in out['files']]
""")
    assert out["exist"] == [False, False, False, True], out
    assert out["warnings"] == [stale_warning("first", "deleted", "infolder, linkedfile, throughlink")]


@pytest.mark.parametrize("error", ["PermissionError", "KeyboardInterrupt"])
def test_remove_that_fails_part_way_names_what_is_gone(run, error):  # R29-F3
    """Each call, also the one that fails, names what it took away."""
    out = run(f"""
import signal
davos.project = 'first'
p = davos.project
attempt('gadget', pip('gadget==1.0'))
(p.project_dir / 'kept').mkdir()
(p.project_dir / 'kept' / 'stays.py').write_text('')
sys.path.append(str(p.project_dir / 'kept'))
import gadget, stays
def stop(event, args):
    # once gadget's files are deleted: the user interrupts, or nothing more can be deleted in the environment
    if event == 'os.rmdir' and os.path.basename(args[0]) == 'gadget' and 'failed' not in out:
        if {error!r} == 'KeyboardInterrupt':
            signal.raise_signal(signal.SIGINT)
        else:
            p.env_dir.chmod(0o500)
sys.addaudithook(stop)
def act():
    try:
        p.remove(yes=True)
    except BaseException as e:
        out['error'] = type(e).__name__
out['failed'] = recorded(act)
out['there'] = {{m.__name__: os.path.exists(m.__file__) for m in (gadget, stays)}}
p.env_dir.chmod(0o700)
out['removed'] = recorded(lambda: p.remove(yes=True))
""")
    assert out["error"] == error and out["there"]["gadget"] is False, out
    # (the file system's order decides whether `kept` was deleted before the environment)
    if out["there"]["stays"]:
        assert out["failed"] == [stale_warning("first", "partly deleted", "gadget")]
        assert out["removed"] == [stale_warning("first", "deleted", "stays")]
    else:
        assert out["failed"] == [stale_warning("first", "partly deleted", "gadget, stays")]
        assert out["removed"] == []


@pytest.mark.parametrize(("action", "done"), [("p.remove(yes=True)", "deleted"), ("p.rename('second')", "moved")])
def test_dependencies_are_named_when_their_files_go(run, action, done):
    """`gadget` was never smuggled by name. The warning names it, and smuggling it by name raises the error."""
    out = run(f"""
davos.project = 'first'
p = davos.project
attempt('needs_gadget', pip('needs-gadget'))
import gadget
out['file'] = gadget.__file__
out['warnings'] = recorded(lambda: {action})
out['gadget'] = attempt('gadget')
out['also'] = attempt('also_needs_gadget', pip('also-needs-gadget'))
""")
    assert out["warnings"] == [stale_warning("first", done, "gadget, needs_gadget")]
    assert out["gadget"] == gone("gadget", out["file"], "gadget")
    if done == "deleted":
        # another package that would install it again
        assert out["also"][0] == "ImportedPackageConflictError" and "Restart the interpreter" in out["also"][1], out
    else:
        assert out["also"][0] == "ok", out


def test_namespace_package_is_installed_again(run):
    """A namespace package has no file of its own; its parts left with the Project, so it is installed again."""
    out = run("""
davos.project = 'first'
p = davos.project
onion = pip('nsgone-part')
out['first'] = attempt('nsgone', onion)[0]
p.remove(yes=True)
out['again'] = attempt('nsgone', onion)[0]
import nsgone.part
out['exists'] = os.path.exists(nsgone.part.__file__)
""")
    assert out == {"first": "ok", "again": "ok", "exists": True}


@pytest.mark.parametrize("action", ["p.remove(yes=True)", "p.rename('second')"])
def test_failed_remove_or_rename_changes_nothing(run, action):
    """The Project's lock is held by another process: no warning, and the package is used as before."""
    out = run(f"""
import subprocess
from davos.core.project import LOCK_FILENAME
davos.project = 'first'
p = davos.project
attempt('gadget', pip('gadget==1.0'))
before = dict(davos.config.smuggled)
hold = ("import sys\\nfrom pathlib import Path\\nfrom davos.core.project import _exclusive_lock\\n"
        "with _exclusive_lock(Path(sys.argv[1])):\\n    print('held', flush=True)\\n    sys.stdin.read()\\n")
holder = subprocess.Popen([sys.executable, '-c', hold, str(p.project_dir / LOCK_FILENAME)], text=True,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE)
assert holder.stdout.readline() == 'held\\n'
def act():
    try:
        {action}
    except Exception as e:
        out['error'] = type(e).__name__
try:
    out['warnings'] = recorded(act)
finally:
    holder.communicate()
out['kept'] = davos.config.smuggled == before
out['again'] = attempt('gadget', pip('gadget==1.0'))
import gadget
out['late'] = gadget.late()
""")
    assert out["error"] == "ProjectEnvironmentError" and out["warnings"] == [] and out["kept"]
    assert out["again"][0] == "ok" and Path(out["again"][1]).is_file() and out["late"] == 1


def _notebook_attempt(line: str) -> str:
    return (f"t = time.monotonic()\ntry:\n    {line}\nexcept davos.core.exceptions.SmugglerError as e:\n    err = e\n"
            "else:\n    err = None\n"
            "print(json.dumps({'kind': type(err).__name__, 'msg': str(err), 'notes': getattr(err, '__notes__', []),\n"
            "                  'elapsed': time.monotonic() - t}))")


def test_auto_rerun_asks_for_no_restart(nb_env, index):
    """Rerunning these cells would remove the Project again, so the error comes without a restart."""
    smuggle = f"smuggle gadget  # pip: gadget==1.0 --no-index --find-links={index}"
    with Kernel(nb_env) as k:
        folder = Path(k.run(["import davos, json, time\ndavos.auto_rerun = True; davos.restart_timeout = 60\n"
                             "print(davos.project.project_dir)"]).splitlines()[-1])
        k.run([smuggle, "davos.project.remove(yes=True)"])
        res = last_json(k.run([_notebook_attempt(smuggle)]))
        assert markers(folder) == []
    assert res["kind"] == "SmugglerError" and res["notes"] == [], res
    assert re.search(r"no longer exists .* Restart the interpreter, then smuggle gadget again\.$", str(res["msg"])), res
    assert res["elapsed"] < NO_WAIT, res


def test_auto_rerun_restarts_once_for_a_removed_dependency(nb_env, index):
    """A package that would install the dependency again is a conflict as any other: one restart, then the loop note."""
    def smuggle(name: str) -> str:
        return f"smuggle {name}  # pip: {name} --no-index --find-links={index}"

    cells = ["import davos, json, time\ndavos.auto_rerun = True; davos.restart_timeout = 120", smuggle("needs_gadget"),
             "davos.project.remove(yes=True)"]
    last = _notebook_attempt(smuggle("also_needs_gadget"))
    with Kernel(nb_env) as k:
        k.run(cells)
        k.read(k.start(last), until=WAITING)
        k.restart()
        k.run(cells)
        res = last_json(k.run([last]))
    assert res["kind"] == "ImportedPackageConflictError" and res["notes"] == [LOOP_NOTE], res
    assert res["elapsed"] < NO_WAIT, res
