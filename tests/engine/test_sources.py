"""What a git, URL or path requirement asks for is what is installed and loaded, also at the same version number."""

from __future__ import annotations

import functools
import hashlib
import http.server
import json
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from davos.core.installers.sources import Source, _remote_commit, parse_direct, same_source, source_from

from .helpers import REPO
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


def _python_with_davos(folder: Path, *pip: str) -> Path:
    subprocess.run([sys.executable, "-m", "venv", str(folder)], check=True)
    python = folder / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    for what in ([str(REPO)], pip):
        if what:
            subprocess.run([str(python), "-m", "pip", "install", "--disable-pip-version-check", *what], check=True,
                           capture_output=True, text=True)
    return python


@pytest.fixture(scope="module")
def src_python(tmp_path_factory) -> Path:
    """A Python with davos and the pip that comes with it."""
    return _python_with_davos(tmp_path_factory.mktemp("src-python") / "venv")


@pytest.fixture(scope="module")
def new_pip_python(tmp_path_factory) -> Path:
    """A Python with davos and a pip that knows every form of `name[extra] @ <url>`.

    pip before 24.1 refuses it with `git+file:`, and pip before 25.3 after `-e`.
    """
    return _python_with_davos(tmp_path_factory.mktemp("new-pip") / "venv", "pip>=25.3")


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


def test_direct_reference_that_an_older_pip_refuses(src_run, repo, tmp_path):
    """R24-M1: its own error is shown."""
    python = _python_with_davos(tmp_path / "old-pip", "pip==24.0")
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
