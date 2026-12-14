# pylint: skip-file
"""
Headless notebook test runner.

Each ``tests/test_*.ipynb`` file is collected as a ``NotebookFile`` whose
``NotebookTest`` items are the ``def test_...`` functions defined in its
code cells. The notebook is executed once, top to bottom, in a real
ipykernel via nbclient (the last cell calls ``utils.run_tests()``, which
renders one ``<div id='<name>_result'>`` per test). Each item then reports
the result parsed from that output.

Environment variables:
- ``DAVOS_TEST_KERNEL_NAME``: the kernelspec the notebooks run in (default
  ``python3``; ``colab`` is the Colab-like kernel of tests/colab).
- ``DAVOS_TEST_NOTEBOOK_TYPE``: ``$NOTEBOOK_TYPE$`` (default ``jupyter``).
  ``colab`` needs ``DAVOS_TEST_KERNEL_NAME`` to name a kernelspec that
  runs Colab's kernel class (``pytest_sessionstart`` stops the run
  otherwise). With ``colab``, ``JPY_SESSION_NAME`` is not set for the
  kernel (Colab's CLI sessions don't set it; browser Colab sets it to
  the Drive id or GitHub URL, and davos ignores it in Colab), and there
  is no server session, so davos uses the fallback Project; each
  notebook gets its own ``DAVOS_HOME`` (as in the hosted run);
  ``colab``-marked tests run and ``jupyter``-marked tests are skipped.
- ``DAVOS_TEST_KERNEL_PYTHON`` is set for the kernel to the selected
  kernelspec's interpreter.
- ``DAVOS_TEST_PLAIN_KERNEL_IN_COLAB_MODE``: ``1`` lets ``colab`` run in a
  kernelspec without Colab's kernel class (set only by the runner's own
  tests, in tests/engine/test_notebook_runner.py).
``$DAVOS_SOURCE$`` is always ``checkout``: davos comes from this checkout,
installed in the kernel's environment (C6); only the hosted-Colab job
substitutes ``github``.
"""
from __future__ import annotations

import ast
import atexit
import html
import os
import re
import shutil
import subprocess
import sys
import tempfile
import warnings
from pathlib import Path
from typing import Iterator, Optional

import nbformat

with warnings.catch_warnings():
    # jupyter_client 7.4.9 (Colab's pin, tests/colab/colab-pins.txt) calls
    # `datetime.strptime("1", "%d")` when imported (jsonutil.py:32), which
    # Python >= 3.13 deprecates. The warning skips every frame under the
    # standard library's directory, which holds site-packages in the CI's
    # Python, so it is attributed to this import line, not to a
    # jupyter_client module: a module-scoped filter can't match it, so only
    # this import is covered.
    warnings.filterwarnings(
        "ignore", message="Parsing dates involving a day of month without a year", category=DeprecationWarning
    )
    import nbclient
import pytest
from nbclient.exceptions import CellExecutionError

# davos never touches the real ~/.davos while testing
_CREATED_DAVOS_HOME: Optional[str] = None
if "DAVOS_HOME" not in os.environ:
    _CREATED_DAVOS_HOME = tempfile.mkdtemp(prefix="davos-test-home-")
    os.environ["DAVOS_HOME"] = _CREATED_DAVOS_HOME
    # also when pytest stops before it configures (e.g. an unknown
    # command-line option), so `pytest_unconfigure` is never called
    atexit.register(shutil.rmtree, _CREATED_DAVOS_HOME, ignore_errors=True)
# a test kernel's notebook lookup asks the servers in its Jupyter runtime
# dir: a fresh one, so the user's own running servers are never asked
if "JUPYTER_RUNTIME_DIR" not in os.environ:
    os.environ["JUPYTER_RUNTIME_DIR"] = tempfile.mkdtemp(prefix="davos-test-runtime-")
    atexit.register(shutil.rmtree, os.environ["JUPYTER_RUNTIME_DIR"], ignore_errors=True)

pytest_plugins = ["pytester"]

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parent

_ANSI_REGEX = re.compile(r"\x1b\[[0-9;]*m")
_RESULT_REGEX = re.compile(
    r"<div id='(\w+)_result' style=\"white-space:pre\">(.*)</div>", re.DOTALL
)
# markers handled inside the notebook (by utils.mark), not by pytest
_NOTEBOOK_ONLY_MARKS = frozenset({"skipif"})
_NOTEBOOK_TYPES = ("jupyter", "colab")


def notebook_type() -> str:
    """``$NOTEBOOK_TYPE$`` for this run, from ``DAVOS_TEST_NOTEBOOK_TYPE`` (default ``jupyter``)."""
    value = os.environ.get("DAVOS_TEST_NOTEBOOK_TYPE", "jupyter")
    if value not in _NOTEBOOK_TYPES:
        raise pytest.UsageError(f"DAVOS_TEST_NOTEBOOK_TYPE={value!r}; expected one of {_NOTEBOOK_TYPES}")
    return value


def kernel_name() -> str:
    """The kernelspec the notebooks run in, from ``DAVOS_TEST_KERNEL_NAME`` (default ``python3``)."""
    return os.environ.get("DAVOS_TEST_KERNEL_NAME", "python3")


def kernel_python(name: str) -> str:
    """The interpreter kernelspec `name` runs (its ``argv[0]``), resolved the way jupyter_client resolves it."""
    from jupyter_client.kernelspec import KernelSpecManager

    exe = KernelSpecManager().get_kernel_spec(name).argv[0]
    v = sys.version_info
    # jupyter_client runs a bare "python"/"python3"/"python3.X" as sys.executable
    if exe in {"python", f"python{v[0]}", f"python{v[0]}.{v[1]}"}:
        return sys.executable
    return exe


_KERNEL_PYTHON_VERSIONS: dict[str, str] = {}


def kernel_python_version(python: str) -> str:
    """``major.minor`` of interpreter `python` (the kernel's, which may differ from this process's)."""
    if python not in _KERNEL_PYTHON_VERSIONS:
        code = "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}')"
        out = subprocess.run([python, "-c", code], check=True, capture_output=True, text=True).stdout
        _KERNEL_PYTHON_VERSIONS[python] = out.strip()
    return _KERNEL_PYTHON_VERSIONS[python]


def _git_head() -> str:
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, check=True,
        capture_output=True, text=True
    ).stdout.strip()


def substitute_template_vars(nb: nbformat.NotebookNode) -> None:
    """Replace the ``$VAR$`` placeholders in every cell of `nb`, in place."""
    values = {
        "$NOTEBOOK_TYPE$": notebook_type(),
        "$DAVOS_SOURCE$": "checkout",
        "$PYTHON_VERSION$": kernel_python_version(kernel_python(kernel_name())),
        "$IPYTHON_VERSION$": os.environ.get("IPYTHON_VERSION", "latest"),
        "$GITHUB_USERNAME$": os.environ.get("GITHUB_USERNAME", "ContextLab"),
    }
    for cell in nb.cells:
        if "$GITHUB_REF$" in cell.source:
            # resolved lazily: only notebooks that use it need a git checkout
            ref = os.environ.get("GITHUB_REF") or _git_head()
            cell.source = cell.source.replace("$GITHUB_REF$", ref)
        for placeholder, value in values.items():
            if placeholder in cell.source:
                cell.source = cell.source.replace(placeholder, value)


def parse_results(nb: nbformat.NotebookNode) -> dict[str, tuple[str, str]]:
    """Map test name -> (status, detail) from the rendered result divs.

    status is PASSED, SKIPPED (detail = reason) or FAILED (detail = traceback).
    """
    results: dict[str, tuple[str, str]] = {}
    for cell in nb.cells:
        if cell.cell_type != "code":
            continue
        for output in cell.get("outputs", []):
            if output.get("output_type") != "display_data":
                continue
            markup = output.get("data", {}).get("text/html")
            if markup is None:
                continue
            for name, body in _RESULT_REGEX.findall("".join(markup)):
                body = html.unescape(body)
                remainder = body[len(name):].lstrip(" ") if body.startswith(name) else body
                if remainder.startswith("PASSED"):
                    results[name] = ("PASSED", "")
                elif remainder.startswith("SKIPPED"):
                    reason = remainder[len("SKIPPED"):].strip()
                    if reason.startswith("(") and reason.endswith(")"):
                        reason = reason[1:-1]
                    results[name] = ("SKIPPED", reason)
                elif remainder.startswith("FAILED"):
                    results[name] = ("FAILED", remainder[len("FAILED"):].lstrip("\n"))
                else:
                    results[name] = ("UNKNOWN", body)
    return results


class NotebookTestFailed(Exception):
    """A notebook test failed; the message is its (already formatted) traceback."""


class NotebookFile(pytest.File):
    test_func_pattern = re.compile(r"(?:^@.+\n)*^def test_[^(]+\(.*\):", re.M)

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._results: Optional[dict[str, tuple[str, str]]] = None
        self._error: Optional[str] = None
        # the kernel process's own stderr (its log), shown with failures only
        self._kernel_log = ""

    @staticmethod
    def process_decorators(decs_asts: list[ast.expr]) -> list[pytest.MarkDecorator]:
        markers = []
        # reverse so multiple decorators are added from inside, out
        for dec in reversed(decs_asts):
            if isinstance(dec, ast.Call):
                mark_name = dec.func.attr  # type: ignore[attr-defined]
                if mark_name in _NOTEBOOK_ONLY_MARKS:
                    # the condition is evaluated in the notebook namespace
                    continue
                args = [ast.literal_eval(arg) for arg in dec.args]
                kwargs = {kw.arg: ast.literal_eval(kw.value) for kw in dec.keywords}
            else:
                mark_name = dec.attr  # type: ignore[attr-defined]
                args, kwargs = [], {}
            markers.append(getattr(pytest.mark, mark_name)(*args, **kwargs))
        return markers

    def collect(self) -> Iterator["NotebookTest"]:
        nb = nbformat.read(str(self.path), as_version=4)
        for cell in nb.cells:
            if cell.cell_type != "code":
                continue
            for match in self.test_func_pattern.findall(cell.source):
                func_ast = ast.parse(match + " pass").body[0]
                assert isinstance(func_ast, ast.FunctionDef)
                item = NotebookTest.from_parent(self, name=func_ast.name)
                for marker in self.process_decorators(func_ast.decorator_list):
                    item.add_marker(marker)
                yield item

    def execute(self) -> None:
        """Run the whole notebook once, on first call."""
        if self._results is not None:
            return
        nb = nbformat.read(str(self.path), as_version=4)
        substitute_template_vars(nb)
        names = ("JPY_SESSION_NAME", "DAVOS_TEST_KERNEL_PYTHON", "GITHUB_WORKSPACE", "JUPYTER_RUNTIME_DIR", "DAVOS_HOME")
        saved = {k: os.environ.get(k) for k in names}
        runtime_dir = None
        if notebook_type() == "colab":
            # a kernel no Colab server session started, as in hosted Colab
            # run through the Colab CLI (E9): no JPY_SESSION_NAME, no
            # session, so davos uses the fallback Project (a browser
            # session's name is covered by tests/colab/test_colab_kernel.py)
            os.environ.pop("JPY_SESSION_NAME", None)
            # every notebook would share that one Project: each gets its own
            # davos home, as in the hosted run (tests/colab/hosted.py), so
            # notebooks don't see each other's Projects, as in Jupyter mode
            home = Path(os.environ["DAVOS_HOME"]) / "colab-notebooks" / self.path.stem
            home.mkdir(parents=True, exist_ok=True)
            os.environ["DAVOS_HOME"] = str(home)
            # the kernel's notebook lookup asks the servers in its runtime
            # dir: a fresh one, so the user's own servers are never asked
            runtime_dir = tempfile.mkdtemp(prefix="davos-test-runtime-")
            os.environ["JUPYTER_RUNTIME_DIR"] = runtime_dir
        else:
            os.environ["JPY_SESSION_NAME"] = str(self.path.resolve())
        os.environ["DAVOS_TEST_KERNEL_PYTHON"] = kernel_python(kernel_name())
        # the old CI set this; some notebooks assume it
        os.environ.setdefault("GITHUB_WORKSPACE", str(REPO_ROOT))
        client = nbclient.NotebookClient(
            nb, kernel_name=kernel_name(),
            timeout=int(os.environ.get("DAVOS_TEST_CELL_TIMEOUT", "900")),
            resources={"metadata": {"path": str(TESTS_DIR)}},
        )
        # pytest runs with --capture=no: the kernel's log (e.g. ipykernel's
        # "running over TCP without encryption" warning) goes to a file
        # instead of the test output (nbclient passes `stderr` on to the
        # kernel's Popen); failures show it. Cell output arrives over iopub.
        kernel_stderr = tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace")
        try:
            client.execute(stderr=kernel_stderr)
        except CellExecutionError as exc:
            self._error = "notebook execution stopped at a failing cell:\n" + _ANSI_REGEX.sub("", str(exc))
        except Exception as exc:  # DeadKernelError, CellTimeoutError, ...
            self._error = f"notebook execution died/timed out: {type(exc).__name__}: {exc}"
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
            if runtime_dir is not None:
                shutil.rmtree(runtime_dir, ignore_errors=True)
            # results of cells that did run are kept; the run is never repeated
            self._results = parse_results(nb)
            kernel_stderr.seek(0)
            self._kernel_log = kernel_stderr.read().strip()
            kernel_stderr.close()

    def _with_kernel_log(self, detail: str) -> str:
        if not self._kernel_log:
            return detail
        return f"{detail}\n\nkernel log (stderr of the kernel process):\n{self._kernel_log}"

    def result_for(self, name: str) -> tuple[str, str]:
        self.execute()
        assert self._results is not None
        if name in self._results:
            status, detail = self._results[name]
            return (status, self._with_kernel_log(detail) if status == "FAILED" else detail)
        if self._error is not None:
            return ("FAILED", self._with_kernel_log(f"no result for {name}; {self._error}"))
        return ("FAILED", self._with_kernel_log(f"no result for {name}: run_tests() did not report it"))


class NotebookTest(pytest.Item):
    parent: NotebookFile

    def reportinfo(self):
        return self.path, 0, self.name

    def runtest(self) -> None:
        status, detail = self.parent.result_for(self.name)
        if status == "PASSED":
            return
        if status == "SKIPPED":
            pytest.skip(detail)
        raise NotebookTestFailed(detail)

    def repr_failure(self, excinfo, style=None):
        if isinstance(excinfo.value, NotebookTestFailed):
            return str(excinfo.value)
        return super().repr_failure(excinfo, style)


def pytest_collect_file(file_path: Path, parent: pytest.Collector) -> Optional[NotebookFile]:
    if file_path.name.startswith("test_") and file_path.suffix == ".ipynb":
        return NotebookFile.from_parent(parent, path=file_path)
    return None


def pytest_sessionstart(session: pytest.Session) -> None:
    """With ``DAVOS_TEST_NOTEBOOK_TYPE=colab``, the notebooks must run in a kernel with Colab's kernel class.

    In any other kernel davos is not in Colab (numpy is not imported before it, its environment is not
    ``Colaboratory``), so the ``colab``-marked tests would fail for a reason that has nothing to do with davos."""
    if notebook_type() != "colab":
        return
    if os.environ.get("DAVOS_TEST_PLAIN_KERNEL_IN_COLAB_MODE") == "1":
        # a session nested in a test (pytester): tests/engine/test_notebook_runner.py runs the
        # runner's colab mode in a plain kernel on purpose (its notebook never imports davos)
        return
    from jupyter_client.kernelspec import KernelSpecManager, NoSuchKernel

    name = kernel_name()
    source = (
        "DAVOS_TEST_KERNEL_NAME" if "DAVOS_TEST_KERNEL_NAME" in os.environ
        else "the default: DAVOS_TEST_KERNEL_NAME is not set"
    )
    try:
        argv = KernelSpecManager().get_kernel_spec(name).argv
    except NoSuchKernel as e:
        raise pytest.UsageError(
            f"DAVOS_TEST_NOTEBOOK_TYPE=colab, but there is no kernelspec {name!r} "
            f"({source}): set DAVOS_TEST_KERNEL_NAME to a kernelspec "
            f"that runs Colab's kernel class (google.colab._kernel.Kernel), e.g. 'colab'"
        ) from e
    if not any("google.colab._kernel" in arg for arg in argv):
        raise pytest.UsageError(
            f"DAVOS_TEST_NOTEBOOK_TYPE=colab, but the notebooks' kernelspec {name!r} ({source}) "
            f"does not run Colab's kernel class (google.colab._kernel.Kernel; its "
            f"argv is {argv}): set DAVOS_TEST_KERNEL_NAME to a Colab-like kernelspec, e.g. 'colab'"
        )


def pytest_runtest_setup(item: pytest.Item) -> None:
    marks = {m.name for m in item.iter_markers()}
    if "colab" in marks and notebook_type() != "colab":
        pytest.skip("Test requires Google Colab")
    if "jupyter" in marks and notebook_type() != "jupyter":
        pytest.skip("Test requires Jupyter notebooks")


def pytest_unconfigure(config: pytest.Config) -> None:
    # only remove a DAVOS_HOME this conftest created, never a user-provided one
    if _CREATED_DAVOS_HOME is not None and os.environ.get("DAVOS_HOME") == _CREATED_DAVOS_HOME:
        shutil.rmtree(_CREATED_DAVOS_HOME, ignore_errors=True)
