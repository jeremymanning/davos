"""What a git, URL or path requirement asks for is what is installed and loaded, also at the same version number."""

from __future__ import annotations

import functools
import hashlib
import http.server
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from davos.core.installers.sources import Source, _end_group, _remote_commit, parse_direct, same_source, source_from
from davos.core.installers.uv import MIN_UV_VERSION

from .helpers import run_installer
from .test_namespaces import _wheel

INSTALLERS = ["pip", "uv"]

# a build backend without requirements: building needs no index, and takes no time
BACKEND = '''
import pathlib, zipfile
HERE = pathlib.Path(__file__).parent
INFO = "samever-1.0.dist-info"
def _build(folder, files):
    meta = ("Metadata-Version: 2.1\\nName: samever\\nVersion: 1.0\\nProvides-Extra: widget\\n"
            "Requires-Dist: gadget; extra == 'widget'\\n")
    files = {**files, f"{INFO}/METADATA": meta,
             f"{INFO}/WHEEL": "Wheel-Version: 1.0\\nGenerator: t\\nRoot-Is-Purelib: true\\nTag: py3-none-any\\n"}
    files[f"{INFO}/RECORD"] = "".join(f"{f},,\\n" for f in (*files, f"{INFO}/RECORD"))
    with zipfile.ZipFile(pathlib.Path(folder) / "samever-1.0-py3-none-any.whl", "w") as z:
        for file, text in files.items():
            z.writestr(file, text)
    return "samever-1.0-py3-none-any.whl"
def build_wheel(folder, config_settings=None, metadata_directory=None):
    return _build(folder, {"samever/__init__.py": (HERE / "samever/__init__.py").read_text()})
def build_editable(folder, config_settings=None, metadata_directory=None):
    return _build(folder, {"_samever.pth": str(HERE) + "\\n"})
def build_sdist(folder, config_settings=None):
    raise NotImplementedError
'''


def _project(folder: Path, where: str) -> Path:
    """A project with the package `samever` 1.0, whose `WHERE` is `where`."""
    (folder / "samever").mkdir(parents=True, exist_ok=True)
    (folder / "samever/__init__.py").write_text(f"WHERE = {where!r}\n")
    (folder / "backend.py").write_text(BACKEND)
    (folder / "pyproject.toml").write_text(
        '[build-system]\nrequires = []\nbuild-backend = "backend"\nbackend-path = ["."]\n')
    return folder


def _git(repo: Path, *args: str) -> str:
    identity = ["-c", "user.name=davos-tests", "-c", "user.email=davos-tests@example.invalid"]
    return subprocess.run(["git", "-C", str(repo), *identity, *args], check=True, capture_output=True,
                          text=True).stdout.strip()


class Repo:
    """A git repository with `samever` 1.0 in its top folder and in `sub/`, at two commits (`c1`, `c2`)."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        folder.mkdir()
        _git(folder, "init", "-q", "-b", "main")
        self.c1, self.c2 = self.commit("c1"), self.commit("c2")
        _git(folder, "branch", "old", self.c1)

    def commit(self, where: str) -> str:
        _project(self.folder, where)
        _project(self.folder / "sub", f"sub-{where}")
        _git(self.folder, "add", ".")
        _git(self.folder, "commit", "-q", "-m", where)
        return _git(self.folder, "rev-parse", "HEAD")

    def at(self, ref: str = "", fragment: str = "") -> str:
        return f"git+{self.folder.as_uri()}{ref and '@' + ref}{fragment and '#' + fragment}"


@pytest.fixture
def repo(tmp_path) -> Repo:
    if shutil.which("git") is None:
        pytest.skip("git is not installed: VCS requirements cannot be tested")
    return Repo(tmp_path / "repo")


def _python_with_davos(davos_wheel: Path, folder: Path, *pip: str, base: Path | str = sys.executable) -> Path:
    subprocess.run([str(base), "-m", "venv", str(folder)], check=True)
    python = folder / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    for what in ([str(davos_wheel)], pip):
        if what:
            run_installer([str(python), "-m", "pip", "install", "--disable-pip-version-check", *what])
    return python


@pytest.fixture(scope="module")
def src_python(tmp_path_factory, davos_wheel) -> Path:
    """A Python with davos and the pip that comes with it."""
    return _python_with_davos(davos_wheel, tmp_path_factory.mktemp("src-python") / "venv")


@pytest.fixture(scope="module")
def new_pip_python(tmp_path_factory, davos_wheel) -> Path:
    """A Python with davos and a pip that knows every form of `name[extra] @ <url>`.

    pip before 24.1 refuses it with `git+file:`, and pip before 25.3 after `-e`.
    """
    return _python_with_davos(davos_wheel, tmp_path_factory.mktemp("new-pip") / "venv", "pip>=25.3")


PRELUDE = """
import json, sys
RUNS = []
def _hook(event, args):
    if event == 'subprocess.Popen':
        RUNS.extend(a for a in map(str, args[1]) if a in ('install', 'ls-remote'))
sys.addaudithook(_hook)
out = {}
def smuggle(onion):
    RUNS.clear()
    try:
        m = davos.smuggle('samever', onion)
    except Exception as e:
        return [type(e).__name__, str(e)]
    return [m.WHERE, 'project' if m.__file__.startswith(str(davos.project and davos.project.env_dir)) else m.__file__]
"""

Run = Callable[..., dict[str, Any]]


@pytest.fixture
def src_run(src_python, run_script, request) -> Run:
    """Runs code in a new process that has `smuggle(onion)`, `RUNS` and `out`, and returns `out`."""
    def _run(code: str, *, python: Path = src_python, **env: str) -> dict[str, Any]:
        if "uv" in request.node.name:
            uv = request.getfixturevalue("uv_exe")
            env = {"PATH": f"{uv.parent}{os.pathsep}{os.environ['PATH']}", **env}
        r = run_script(f"{PRELUDE}{code}\nprint(json.dumps(out))\n", python=python, env=env)
        assert r.returncode == 0, r.stderr
        return json.loads(r.stdout.splitlines()[-1])

    return _run


@pytest.fixture
def beside(src_python) -> Iterator[Callable[..., None]]:
    """Installs `samever` beside davos (the other tests share this Python, so it is uninstalled again)."""
    pip = [str(src_python), "-m", "pip", "--disable-pip-version-check"]
    yield lambda *args: subprocess.run([*pip, "install", "-q", *args], check=True, capture_output=True)
    subprocess.run([*pip, "uninstall", "-qy", "samever", "gadget"], check=True, capture_output=True)


def _files(python: Path) -> dict[str, str]:
    """The files of `samever` in the environment of `python`, with their contents (hashed)."""
    site = next(python.parents[1].rglob("site-packages"))
    return {str(f): hashlib.sha256(f.read_bytes()).hexdigest() for p in site.glob("*samever*") for f in
            ([p] if p.is_file() else p.rglob("*")) if f.is_file() and "__pycache__" not in f.parts}


def _conflict(result: list[str], old: str, new: str) -> None:
    kind, message = result
    assert kind == "ImportedPackageConflictError", message
    assert old in message and new in message and "already imported" in message, message


@pytest.mark.parametrize("installer", INSTALLERS)
def test_changed_commit(src_run, repo, installer):
    """R24-I1: an error while the other commit is imported; otherwise the commit asked for is installed and loaded."""
    first, second = (f"{installer}: {repo.at(c)}" for c in (repo.c1, repo.c2))
    res = src_run(f"import davos\nout['first'] = smuggle({first!r})\nout['second'] = smuggle({second!r})\n"
                  f"out['again'] = smuggle({second!r})\nout['back'] = smuggle({first!r})")
    assert res["first"] == res["back"] == ["c1", "project"]
    for name in ("second", "again"):
        _conflict(res[name], f"samever 1.0 (git commit {repo.c1[:8]})", f"git commit {repo.c2[:8]}")
    # a new process; then not imported (any more) in the same one
    code = (f"import davos\nout['second'] = smuggle({second!r})\nout['runs'] = list(RUNS)\n"
            f"sys.modules.pop('samever')\nout['first'] = smuggle({first!r})")
    res = src_run(code)
    assert res.pop("runs")
    assert res == {"second": ["c2", "project"], "first": ["c1", "project"]}


@pytest.mark.parametrize("ref", ["full", "short", "branch", "tag", "annotated", "default"])
@pytest.mark.parametrize("installer", INSTALLERS)
def test_rerun_installs_nothing(src_run, repo, installer, ref):
    """R24-I1: the copy there is the requested one. A commit id is compared without the network."""
    _git(repo.folder, "tag", "v1")
    _git(repo.folder, "tag", "-a", "-m", "x", "v2")
    at = repo.at({"full": repo.c2, "short": repo.c2[:8], "branch": "main", "tag": "v1", "annotated": "v2",
                  "default": ""}[ref])
    code = f"""
import davos
out['first'] = smuggle('{installer}: {at}')
out['runs'] = list(RUNS)
out['cell again'] = smuggle('{installer}: {at}')
out['runs again'] = list(RUNS)
davos.config._smuggled.clear()
out['resolved again'] = smuggle('{installer}: {at}')
"""
    res = src_run(code)
    assert res.pop("runs") and res.pop("runs again") == []
    assert res == dict.fromkeys(("first", "cell again", "resolved again"), ["c2", "project"])
    res = src_run(code)
    assert res["runs"] == ([] if ref in ("full", "short") else ["ls-remote"])
    assert res["first"] == res["resolved again"] == ["c2", "project"]


@pytest.mark.parametrize("installer", INSTALLERS)
def test_moved_branch(src_run, repo, installer):
    """R24-I1: a new session gets the commit the branch names now."""
    code = f"import davos\nout['x'] = smuggle('{installer}: {repo.at('main')}')"
    assert src_run(code) == {"x": ["c2", "project"]}
    repo.commit("c3")
    assert src_run(code) == {"x": ["c3", "project"]}
    # imported before the smuggle (e.g. by a cell above)
    repo.commit("c4")
    _conflict(src_run(code.replace("davos\n", "davos, samever\n", 1))["x"], "samever 1.0 (git commit", "git")


@pytest.mark.parametrize("installer", INSTALLERS)
def test_subdirectory(src_run, repo, installer):
    """R24-I1: another folder of the same commit is another project."""
    top, sub = repo.at(repo.c2), repo.at(repo.c2, "subdirectory=sub")
    code = "import davos\nout['x'] = smuggle('{}: {}')\nout['runs'] = len(RUNS)"
    assert src_run(code.format(installer, top))["x"] == ["c2", "project"]
    assert src_run(code.format(installer, sub))["x"] == ["sub-c2", "project"]
    assert src_run(code.format(installer, sub)) == {"x": ["sub-c2", "project"], "runs": 0}


@pytest.mark.parametrize("copy", ["index", "checkout", "editable", "unrecorded"])
@pytest.mark.parametrize("installer", INSTALLERS)
def test_same_version_beside_davos(src_run, src_python, repo, beside, tmp_path, installer, copy):
    """R24-I1: the first smuggle in a new Project gets the commit too; the copy beside davos stays as it is."""
    if copy == "index":
        _wheel(tmp_path, "samever", "1.0", {"samever/__init__.py": "WHERE = 'beside'\n"})
        beside("--no-index", f"--find-links={tmp_path}", "samever")
    else:
        beside(*(["-e"] if copy == "editable" else []), str(_project(tmp_path / "other", "beside")))
    if copy == "unrecorded":
        next(src_python.parents[1].rglob("samever-1.0.dist-info/direct_url.json")).unlink()
    before = _files(src_python)
    onion = f"{installer}: {repo.at(repo.c2)}"
    # imported before: nothing can be loaded, so nothing is installed
    res = src_run(f"import samever, davos\nout['x'] = smuggle({onion!r})\nout['there'] = "
                  "__import__('os').path.exists(next(iter(davos.project.env_dir.rglob('site-packages'))) / 'samever')")
    _conflict(res["x"], "samever 1.0 (", f"git commit {repo.c2[:8]}")
    assert res["there"] is False
    code = f"import davos\nout['x'] = smuggle({onion!r})\nout['runs'] = len(RUNS)"
    res = src_run(code)
    assert res["x"] == ["c2", "project"] and res["runs"]
    assert src_run(code) == {"x": ["c2", "project"], "runs": 0}
    assert _files(src_python) == before


@pytest.mark.parametrize("ref", ["full", "main"])
@pytest.mark.parametrize("first", ["", "import samever\n"])
@pytest.mark.parametrize("installer", INSTALLERS)
def test_requested_copy_beside_davos(src_run, repo, beside, installer, ref, first):
    """R24-I1: then nothing is installed, and no restart is asked for."""
    beside(repo.at(repo.c2))
    onion = f"{installer}: {repo.at(repo.c2 if ref == 'full' else ref)}"
    res = src_run(f"{first}import davos\nout['x'] = smuggle({onion!r})\nout['runs'] = RUNS")
    assert res["x"][0] == "c2" and res["x"][1] != "project", res
    assert res["runs"] == ([] if ref == "full" else ["ls-remote"])


@pytest.fixture
def served(tmp_path) -> Iterator[tuple[Path, str]]:
    """A folder, and the URL at which a real HTTP server serves it."""
    folder = tmp_path / "served"
    folder.mkdir()
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(folder))
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield folder, f"http://127.0.0.1:{server.server_port}"
        server.shutdown()


@pytest.mark.parametrize("scheme", ["http", "file", "path"])
@pytest.mark.parametrize("installer", INSTALLERS)
def test_other_archive(src_run, served, installer, scheme):
    """R24-I1: a wheel replaced by one with another URL."""
    folder, url = served
    at = {}
    for name in ("one", "two"):
        (folder / name).mkdir()
        wheel = _wheel(folder / name, "samever", "1.0", {"samever/__init__.py": f"WHERE = {name!r}\n"})
        at[name] = {"http": f"{url}/{name}/{wheel.name}", "file": wheel.as_uri(), "path": str(wheel)}[scheme]
    code = "import davos\nout['x'] = smuggle('{}: {}')\nout['y'] = smuggle('{}: {}')"
    res = src_run(code.format(installer, at["one"], installer, at["two"]))
    assert res["x"] == ["one", "project"]
    _conflict(res["y"], "samever 1.0 (", "/two/")
    again = f"import davos\nout['x'] = smuggle('{installer}: {at['two']}')\nout['mtime'] = " \
            "__import__('os').stat(next(davos.project.env_dir.rglob('samever-1.0.dist-info'))).st_mtime_ns"
    res = src_run(again)
    assert res["x"] == ["two", "project"]
    assert src_run(again) == res  # (not installed again)


@pytest.mark.parametrize("editable", ["", "-e "])
@pytest.mark.parametrize("installer", INSTALLERS)
def test_other_directory(src_run, tmp_path, installer, editable):
    """R24-I1: another checkout at the same version, in the same Project (wave 23's concern)."""
    one, two = (_project(tmp_path / name, name) for name in ("one", "two"))
    code = "import davos\n" + "".join(f"out['{i}'] = smuggle('{installer}: {editable}{folder}')\n"
                                       for i, folder in enumerate((one, two, two, one)))
    res = src_run(code)
    where = "project" if not editable else str(one / "samever/__init__.py")
    assert res["0"] == res["3"] == ["one", where]
    for i in "12":
        _conflict(res[i], f"samever 1.0 ({one.resolve()})", str(two.resolve()))
    res = src_run(f"import davos\nout['x'] = smuggle('{installer}: {editable}{two}')")
    assert res["x"][0] == "two"


def test_changed_commit_of_an_editable_checkout(src_run, repo):
    """R24-I1: pip's dry run checks the other commit out, so the directory is the same one."""
    first, second = (f"pip: -e {repo.at(c, 'egg=samever')}" for c in (repo.c1, repo.c2))
    res = src_run(f"import davos\nout['first'] = smuggle({first!r})\nout['second'] = smuggle({second!r})\n"
                  f"out['again'] = smuggle({second!r})\nout['back'] = smuggle({first!r})")
    assert res["first"][0] == res["back"][0] == "c1"
    for name in ("second", "again"):
        _conflict(res[name], f"samever 1.0 (git commit {repo.c1[:8]})", f"1.0 (git commit {repo.c2[:8]})")
    res = src_run(f"import davos\nout['second'] = smuggle({second!r})\n"
                  f"out['option'] = smuggle({second + ' --no-deps'!r})")
    assert res["second"][0] == res["option"][0] == "c2"


@pytest.mark.parametrize("fragment", ["", "&subdirectory=sub"])
@pytest.mark.parametrize("ref", ["full", "short", "main", "v1"])
def test_imported_editable_checkout_is_left_alone(src_run, repo, ref, fragment):
    """R25-M2: another commit is refused before pip's dry run checks it out, so the old onion still works after it."""
    _git(repo.folder, "tag", "v1")
    if fragment:
        # (that of the top folder would import)
        for commit in ("c3", "c4"):
            (repo.folder / "sub/samever").mkdir(exist_ok=True)
            repo.commit(commit)
        repo.c1, repo.c2 = (_git(repo.folder, "rev-parse", r) for r in ("HEAD~1", "HEAD"))
        _git(repo.folder, "tag", "-f", "v1")
    at = {"full": repo.c2, "short": repo.c2[:8]}.get(ref, ref)
    first, second = (f"pip: -e {repo.at(c, 'egg=samever' + fragment)}" for c in (repo.c1, at))
    code = f"""
import davos, subprocess
def head():
    folder = davos.project.env_dir / 'src/samever'
    return subprocess.run(['git', '-C', str(folder), 'rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip()
for name, onion in (('first', {first!r}), ('second', {second!r}), ('back', {first!r}), ('other', {first + ' --no-deps'!r})):
    out[name] = smuggle(onion)
    out[name + ' head'] = head()
"""
    res = src_run(code)
    _conflict(res["second"], f"samever 1.0 (git commit {repo.c1[:8]})", f"1.0 (git commit {repo.c2[:8]})")
    assert {res[f"{name} head"] for name in ("first", "second", "back", "other")} == {repo.c1}
    assert res["first"] == res["back"] == res["other"] and res["first"][0].endswith("c3" if fragment else "c1"), res
    # not imported: the other commit is checked out and loaded; the branch or tag is then the one imported
    res = src_run(f"import davos\nout['x'] = smuggle({second!r})\nout['again'] = smuggle({second + ' --no-deps'!r})")
    assert res["x"] == res["again"] and res["x"][0].endswith("c4" if fragment else "c2"), res


def test_imported_editable_checkout_and_a_repository_that_is_gone(src_run, repo):
    """R25-M2: what a branch names can't be looked up: pip's own error, and the checkout stays as it is."""
    first, second = (f"pip: -e {repo.at(c, 'egg=samever')}" for c in (repo.c1, "main"))
    res = src_run(f"""
import davos, os, subprocess
out['first'] = smuggle({first!r})
os.rename({str(repo.folder)!r}, {str(repo.folder) + '-gone'!r})
out['second'] = smuggle({second!r})
folder = str(davos.project.env_dir / 'src/samever')
out['head'] = subprocess.run(['git', '-C', folder, 'rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip()
out['back'] = smuggle({first!r})
""")
    assert res["second"][0] == "InstallerError" and "git" in res["second"][1], res
    assert res["head"] == repo.c1 and res["first"] == res["back"] and res["first"][0] == "c1"


def test_uv_refuses_an_editable_repository(src_run, repo):
    """R25-M2: uv never has a checkout that an install could change."""
    res = src_run(f"import davos\nout['x'] = smuggle('uv: -e {repo.at(repo.c1, 'egg=samever')}')")
    assert res["x"][0] == "InstallerError" and "Git sources cannot be editable" in res["x"][1], res


@pytest.fixture(scope="module")
def oldest_uv(tmp_path_factory) -> Path:
    """The oldest uv that davos supports."""
    # (an environment of its own: with `--prefix`, pip uninstalls the uv of the running one)
    folder = tmp_path_factory.mktemp("oldest-uv") / "venv"
    subprocess.run([sys.executable, "-m", "venv", str(folder)], check=True)
    scripts = folder / ("Scripts" if os.name == "nt" else "bin")
    subprocess.run([str(scripts / "python"), "-m", "pip", "install", "-q", "--disable-pip-version-check",
                    f"uv=={MIN_UV_VERSION}"], check=True, capture_output=True)
    return scripts / ("uv.exe" if os.name == "nt" else "uv")


SOURCES = ["git+http", "git+file", "http zip", "http sdist"]


@pytest.fixture(params=["installed", "oldest"])
def unnamed(request, served, tmp_path, src_python) -> tuple[dict[str, str], Callable[..., None], Callable[..., str]]:
    """For a uv onion without the distribution's name: the environment, a function that fills uv's cache, and the URLs.

    What uv's plan says depends on its cache (each test has its own): a
    version only if uv has built that commit or archive before.
    """
    folder, url = served
    uv = request.getfixturevalue("uv_exe" if request.param == "installed" else "oldest_uv")
    env = {"PATH": f"{uv.parent}{os.pathsep}{os.environ['PATH']}", "UV_CACHE_DIR": str(tmp_path / "uv-cache")}
    repo = Repo(folder / "repo")
    _git(repo.folder, "update-server-info")  # (so that a plain HTTP server will do)
    for where in ("c1", "c2"):
        # (gadget is a dependency of these, not only an extra)
        project = _project(tmp_path / "archives" / where / "samever-1.0", where)
        backend = project / "backend.py"
        backend.write_text(backend.read_text().replace("; extra == 'widget'", ""))
        for kind in ("zip", "gztar"):
            shutil.make_archive(str(folder / f"samever-{where}"), kind, tmp_path / "archives" / where)

    def at(source: str, which: int) -> str:
        commit = (repo.c1, repo.c2)[which - 1]
        return {"git+http": f"git+{url}/repo/.git@{commit}", "git+file": repo.at(commit),
                "http zip": f"{url}/samever-c{which}.zip", "http sdist": f"{url}/samever-c{which}.tar.gz"}[source]

    def fill(*urls: str) -> None:
        for number, what in enumerate(urls):
            subprocess.run([str(uv), "pip", "install", "-q", "--no-config", "--no-deps", "--python", str(src_python),
                            "--target", str(tmp_path / f"fill{number}"), what],
                           check=True, capture_output=True, env={**os.environ, **env})

    return env, fill, at


RECORD = """
def record():
    site = next(iter(davos.project.env_dir.rglob('site-packages')))
    found = [f.read_text() for f in site.glob('samever-1.0.dist-info/direct_url.json')]
    return [found, (site / 'samever').exists(), (site / 'gadget').exists()]
"""


@pytest.mark.parametrize("cache", ["empty", "filled"])
@pytest.mark.parametrize("source", SOURCES)
def test_unnamed_url_with_uv(src_run, unnamed, tmp_path, source, cache):
    """R25-I1: an error while another copy is imported, whether or not uv's plan gives the version."""
    env, fill, at = unnamed
    _wheel(tmp_path, "gadget", "1.0", {"gadget/__init__.py": ""})
    options = f"--find-links={tmp_path}"
    first, second = (f"uv: {at(source, n)} {options}" for n in (1, 2))
    if cache == "filled":
        fill(at(source, 1), at(source, 2))
    res = src_run(f"""
import davos
{RECORD}
out['first'] = smuggle({first!r})
out['before'] = record()
out['second'] = smuggle({second!r})
out['after'] = record()
out['back'] = smuggle({first!r})
out['option'] = smuggle({first + ' --no-build-isolation'!r})
""", **env)
    assert res["first"] == res["back"] == res["option"] == ["c1", "project"], res
    _conflict(res["second"], "samever 1.0 (", repr(at(source, 2).rpartition("@")[2][:8])[1:-1])
    assert res["after"] == res["before"]
    # a new session: installed and loaded, then found without uv
    code = f"import davos\nout['x'] = smuggle({second!r})\nout['runs'] = len(RUNS)"
    res = src_run(code, **env)
    assert res["x"] == ["c2", "project"] and res["runs"]
    assert src_run(code, **env) == {"x": ["c2", "project"], "runs": 0}


@pytest.mark.parametrize("where", ["beside", "project"])
@pytest.mark.parametrize("cache", ["empty", "filled"])
@pytest.mark.parametrize("source", SOURCES)
def test_unnamed_url_with_uv_and_an_index_copy(src_run, unnamed, beside, tmp_path, source, cache, where):
    """R25-I1: the copy imported first is from an index (Colab's case: a package that is there from the start)."""
    env, fill, at = unnamed
    _wheel(tmp_path, "gadget", "1.0", {"gadget/__init__.py": ""})
    _wheel(tmp_path, "samever", "1.0", {"samever/__init__.py": "WHERE = 'index'\n"})
    onion = f"uv: {at(source, 1)} --find-links={tmp_path}"
    if cache == "filled":
        fill(at(source, 1))
    if where == "beside":
        beside("--no-index", f"--find-links={tmp_path}", "samever")
        start = "import samever\nout['index'] = ['index', 'project']"
    else:
        start = f"out['index'] = smuggle('uv: samever --no-index --find-links={tmp_path}')"
    res = src_run(f"import davos\n{RECORD}\n{start}\nout['x'] = smuggle({onion!r})\nout['after'] = record()", **env)
    assert res["index"] == ["index", "project"]
    _conflict(res["x"], "samever 1.0 (", repr(at(source, 1).rpartition("@")[2][:8])[1:-1])
    assert res["after"] == [[], where == "project", False]
    assert src_run(f"import davos\nout['x'] = smuggle({onion!r})", **env) == {"x": ["c1", "project"]}


@pytest.mark.parametrize("cache", ["empty", "filled"])
def test_unnamed_url_with_uv_and_another_kind_of_source(src_run, unnamed, tmp_path, cache):
    """R25-I1: an archive after a commit."""
    env, fill, at = unnamed
    _wheel(tmp_path, "gadget", "1.0", {"gadget/__init__.py": ""})
    git, archive = at("git+http", 1), at("http zip", 2)
    if cache == "filled":
        fill(git, archive)
    res = src_run(f"import davos\nout['x'] = smuggle('uv: {git}')\n"
                  f"out['y'] = smuggle('uv: {archive} --find-links={tmp_path}')", **env)
    assert res["x"] == ["c1", "project"]
    _conflict(res["y"], "samever 1.0 (git commit", "samever-c2.zip")


@pytest.mark.parametrize("name", ["", "samever @ "])
def test_ref_that_only_uv_can_tell(src_run, repo, name):
    """R25-I1: uv finds that the imported copy is the one asked for (a branch and a tag at different commits have this name)."""
    _git(repo.folder, "branch", "both", repo.c1)
    _git(repo.folder, "tag", "both", repo.c2)
    onion = f"uv: {name}{repo.at('both')}"
    res = src_run(f"import davos\nout['x'] = smuggle({onion!r})\nout['y'] = smuggle({onion + ' --no-build-isolation'!r})")
    assert res["x"] == res["y"] and res["x"][0] in ("c1", "c2") and res["x"][1] == "project"


@pytest.mark.parametrize("cache", ["empty", "filled"])
def test_unnamed_url_with_uv_and_its_dependencies(src_run, unnamed, tmp_path, cache):
    """R25-I1: a dependency in the plan, also alone in it, isn't taken for what the URL asks for."""
    env, fill, at = unnamed
    for version in ("1.0", "2.0"):
        _wheel(tmp_path, "gadget", version, {"gadget/__init__.py": ""})
    first, second = (f"uv: {at('http zip', n)} --find-links={tmp_path}" for n in (1, 2))
    if cache == "filled":
        fill(at("http zip", 1), at("http zip", 2))
    remove = "subprocess.run(['uv', 'pip', 'uninstall', '-q', '--python', str(davos.project.env_dir), 'gadget'], check=True)"
    res = src_run(f"""
import davos, subprocess
{RECORD}
out['first'] = smuggle({first!r})
{remove}
out['removed'] = record()[2]
out['with a dependency'] = smuggle({second!r})
out['still removed'] = record()[2]
out['only the dependency'] = smuggle({first + ' --no-build-isolation'!r})
out['installed'] = record()[2]
import gadget
gadget_onion = {second + ' --reinstall-package gadget'!r}
out['equal version'] = smuggle(gadget_onion)
""", **env)
    assert res["first"] == res["only the dependency"] == ["c1", "project"], res
    assert (res["removed"], res["still removed"], res["installed"]) == (False, False, True)
    for name in ("with a dependency", "equal version"):
        _conflict(res[name], "samever 1.0 (", "samever-c2.zip")
        assert "gadget" not in res[name][1]


def test_unnamed_url_with_uv_and_another_version_beside_davos(src_run, unnamed, beside, tmp_path):
    """R25-I1: the conflict, not uv's "no solution" for the version davos asks it to keep."""
    env, _, at = unnamed
    _wheel(tmp_path, "samever", "0.9", {"samever/__init__.py": "WHERE = 'index'\n"})
    beside("--no-index", f"--find-links={tmp_path}", "samever")
    onion = f"uv: {at('git+http', 1)}"
    res = src_run(f"import samever, davos\nout['x'] = smuggle({onion!r})", **env)
    _conflict(res["x"], "samever 0.9", "1.0" if "1.0 " in res["x"][1] else "the version of git commit")
    assert src_run(f"import davos\nout['x'] = smuggle({onion!r})", **env) == {"x": ["c1", "project"]}


@pytest.mark.parametrize("installer", INSTALLERS)
def test_projects_off(src_run, src_python, repo, beside, installer):
    """R24-I1: in the running environment too."""
    beside(repo.at(repo.c1))
    code = f"import davos\ndavos.project = None\nout['x'] = smuggle('{installer}: {repo.at(repo.c2)}')\nout['n'] = len(RUNS)"
    res = src_run(code, DAVOS_ALLOW_OUTSIDE_PROJECT="1")
    assert res["x"][0] == "c2" and res["n"]
    assert src_run(code, DAVOS_ALLOW_OUTSIDE_PROJECT="1")["n"] == 0


@pytest.mark.parametrize("installer", INSTALLERS)
def test_conda_project(src_run, conda_parent, repo, installer):
    """R24-I1: a conda Project, made from a conda environment that has the version."""
    python = conda_parent("")
    pip = [str(python), "-m", "pip", "--disable-pip-version-check"]
    subprocess.run([*pip, "install", "-q", repo.at(repo.c1)], check=True, capture_output=True)
    try:
        before = _files(python)
        code = "import davos\nout['x'] = smuggle('{}: {}')\nout['n'] = len(RUNS)\nout['kind'] = davos.project.ensure_env().kind"
        for commit, where in ((repo.c2, "c2"), (repo.commit("c3"), "c3")):
            res = src_run(code.format(installer, repo.at(commit)), python=python)
            assert res["x"] == [where, "project"] and res["kind"] == "conda"
            assert src_run(code.format(installer, repo.at(commit)), python=python)["n"] == 0
        assert _files(python) == before
    finally:
        subprocess.run([*pip, "uninstall", "-qy", "samever"], check=True, capture_output=True)


@pytest.mark.parametrize("quote", ["", '"', "'"])
@pytest.mark.parametrize("kind", ["git", "marker", "wheel", "subdirectory", "editable"])
@pytest.mark.parametrize("installer", INSTALLERS)
def test_extra_of_a_direct_reference(src_run, new_pip_python, repo, tmp_path, installer, kind, quote):
    """R24-M1: `name[extra] @ <url>` installs the extra's packages, also when the package is there without them."""
    _wheel(tmp_path, "gadget", "3.0", {"gadget.py": ""})
    plain, expected = repo.at(repo.c2), "c2"
    if kind == "subdirectory":
        plain, expected = repo.at(repo.c2, "subdirectory=sub"), "sub-c2"
    elif kind == "wheel":
        subprocess.run([sys.executable, "-c", "import backend, sys; backend.build_wheel(sys.argv[1])", str(tmp_path)],
                       check=True, cwd=repo.folder)
        plain = (tmp_path / "samever-1.0-py3-none-any.whl").as_uri()
    elif kind == "editable" and installer == "uv":  # (uv has no editable git installs)
        plain = repo.folder.as_uri()
    flag = "-e " if kind == "editable" else ""
    inner = '"' if quote == "'" else "'"
    marker = f" ; python_version >= {inner}3.8{inner}" if kind == "marker" else ""
    onion = f"{installer}: {flag}{quote}samever[widget] @ {plain}{marker}{quote} --no-index --find-links={tmp_path}"
    look = "import importlib.util\nout['gadget'] = importlib.util.find_spec('gadget') is not None"
    bare = f"{installer}: {flag}samever @ {plain}"
    res = src_run(f"import davos\nout['x'] = smuggle({bare!r})[0]\n{look}", python=new_pip_python)
    assert res == {"x": expected, "gadget": False}
    code = f"import davos\nout['x'] = smuggle({onion!r})\nout['n'] = len(RUNS)\n{look}"
    res = src_run(code, python=new_pip_python)
    assert res["x"][0] == expected, res
    assert res["gadget"] is True and res["n"]
    res = src_run(code, python=new_pip_python)
    assert res["x"][0] == expected and res["gadget"] is True
    if kind in ("git", "marker", "subdirectory"):
        assert res["n"] == 0


def test_direct_reference_that_an_older_pip_refuses(src_run, davos_wheel, repo, tmp_path):
    """R24-M1: its own error is shown."""
    python = _python_with_davos(davos_wheel, tmp_path / "old-pip", "pip==24.0")
    res = src_run(f"import davos\nout['git'] = smuggle('pip: samever[widget] @ {repo.at(repo.c2)}')\n"
                  f"out['editable'] = smuggle('pip: -e samever[widget] @ {repo.folder.as_uri()}')", python=python)
    assert {kind for kind, _ in res.values()} == {"InstallerError"}
    assert "Invalid requirement: 'samever[widget] @ git+file:" in res["git"][1], res["git"]
    assert "is not a valid editable requirement" in res["editable"][1], res["editable"]


@pytest.mark.parametrize(("text", "expected"), [
    ("numpy", None),
    ("numpy[x]>=1", None),
    ("git+https://u:p@h.org/o/r.git@v1#egg=a.b[y]&subdirectory=s/", (
        "https://u:p@h.org/o/r.git", "git", "v1", "a-b", ("y",), "s", Source("https://h.org/o/r.git@v1", subdirectory="s"))),
    ("git+ssh://git@h.org/o/r", ("ssh://git@h.org/o/r", "git", None, None, (), "", Source("ssh://h.org/o/r"))),
    ("N[b,a] @ git+https://h.org/r@" + "ab" * 20, (
        "https://h.org/r", "git", "ab" * 20, "n", ("a", "b"), "", Source("https://h.org/r", "ab" * 20))),
    ("https://h.org/@x/a-1.whl#sha256=AB", (
        "https://h.org/@x/a-1.whl", None, None, None, (), "", Source("https://h.org/@x/a-1.whl", sha256="ab"))),
])
def test_parse_direct(text, expected):
    found = parse_direct(text)
    if expected is None:
        assert found is None
    else:
        assert found is not None
        assert (found.url, found.vcs, found.ref, found.name, found.extras, found.subdirectory, found.source) == expected


def test_recorded_sources():
    """The forms of `direct_url.json` that pip and uv write, and ones that say nothing."""
    url = "https://u:p@h.org/a-1.whl"
    old, new, uv = (source_from({"url": url, "archive_info": info}) for info in (
        {"hash": "sha256=ab"}, {"hashes": {"sha256": "ab"}}, {}))
    assert old == new == Source("https://h.org/a-1.whl", sha256="ab") and uv == Source("https://h.org/a-1.whl")
    assert same_source(new, uv)
    assert not same_source(new, Source("https://h.org/a-1.whl", sha256="cd"))
    assert same_source(new, Source("https://mirror.org/a-1.whl", sha256="ab"))
    for document in (None, [], {}, {"url": 1}, {"url": url}, {"url": url, "vcs_info": "git"}):
        assert source_from(document) is None


def test_branch_and_tag_of_one_name(repo):
    """Which of the two is meant is the installer's to say; a part of a name is no branch."""
    def commit(ref: str) -> str | None:
        request = parse_direct(repo.at(ref))
        assert request is not None
        return _remote_commit(request)

    _git(repo.folder, "branch", "feature/part", repo.c1)
    assert commit("old") == repo.c1 and commit("main") == commit("") == repo.c2 and commit("feature/part") == repo.c1
    assert commit("part") is None and commit("none") is None
    _git(repo.folder, "tag", "old", repo.c2)
    assert commit("old") is None


@pytest.fixture
def silent_server() -> Iterator[int]:
    """The port of a real server that accepts connections and never answers."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        accepted = []

        def _accept() -> None:
            while True:
                try:
                    accepted.append(server.accept()[0])
                except OSError:
                    return

        threading.Thread(target=_accept, daemon=True).start()
        yield server.getsockname()[1]
        for connection in accepted:
            connection.close()


def _processes(port: int) -> list[str]:
    """The git processes that talk to `port`."""
    listed = subprocess.run(["ps", "-axww", "-o", "pid=,args="], check=True, capture_output=True, text=True).stdout
    return [line for line in listed.splitlines() if f"http://127.0.0.1:{port}/" in line and "git" in line]


def _wait_for_processes(port: int, *, there: bool) -> list[str]:
    """Waits until git's helper process is there (git starts it a moment later), or until nothing is left."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        found = _processes(port)
        if any("remote-http" in line for line in found) if there else not found:
            break
        time.sleep(0.1)
    return found


@pytest.mark.skipif(os.name == "nt", reason="lists the processes with ps")
def test_no_git_process_is_left_when_a_repository_does_not_answer(silent_server):
    """R25-M1: git's helper processes end with it."""
    request = parse_direct(f"git+http://127.0.0.1:{silent_server}/r.git@main")
    assert request is not None
    found: list[str | None] = ["nothing yet"]
    thread = threading.Thread(target=lambda: found.append(_remote_commit(request, timeout=4)))
    started = time.monotonic()
    thread.start()
    assert any("remote-http" in line for line in _wait_for_processes(silent_server, there=True))
    thread.join(30)
    assert found[1:] == [None] and 4 <= time.monotonic() - started < 15
    assert _wait_for_processes(silent_server, there=False) == []


@pytest.mark.skipif(os.name == "nt", reason="sends SIGINT to another process, and lists the processes with ps")
def test_no_git_process_is_left_after_an_interrupt(silent_server):
    """R25-M1: git is in a session of its own, so Ctrl-C reaches only Python."""
    code = ("from davos.core.installers.sources import _remote_commit, parse_direct\n"
            f"_remote_commit(parse_direct('git+http://127.0.0.1:{silent_server}/r.git@main'))")
    with subprocess.Popen([sys.executable, "-c", code], stderr=subprocess.PIPE, text=True) as proc:
        assert any("remote-http" in line for line in _wait_for_processes(silent_server, there=True))
        proc.send_signal(signal.SIGINT)
        stderr = proc.communicate(timeout=30)[1]
    assert "KeyboardInterrupt" in stderr
    assert _wait_for_processes(silent_server, there=False) == []


@pytest.mark.parametrize("error", [KeyboardInterrupt, subprocess.TimeoutExpired("git", 1)])
@pytest.mark.parametrize("collected", [False, True])
def test_ending_git_that_has_exited_keeps_the_exception(error, collected):
    """R26-M3: macOS answers EPERM for a group whose processes have all exited."""
    with subprocess.Popen([sys.executable, "-c", "print('done', flush=True)"], stdout=subprocess.PIPE, text=True,
                          start_new_session=True) as proc:
        assert proc.stdout is not None and proc.stdout.read() == "done\n"
        if collected:
            proc.wait(30)
        else:
            time.sleep(0.5)  # (it has exited, and nobody has asked for its status)
        with pytest.raises(error if isinstance(error, type) else type(error)):
            try:
                raise error
            except BaseException:
                _end_group(proc)
                raise
