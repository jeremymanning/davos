# pylint: skip-file
"""
Headless notebook test runner.

Each ``tests/test_*.ipynb`` file is collected as a ``NotebookFile`` whose
``NotebookTest`` items are the ``def test_...`` functions defined in its
code cells. The notebook is executed once, top to bottom, in a real
ipykernel via nbclient (the last cell calls ``utils.run_tests()``, which
renders one ``<div id='<name>_result'>`` per test). Each item then reports
the result parsed from that output.
"""
from __future__ import annotations

import ast
import html
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Iterator, Optional

import nbclient
import nbformat
import pytest
from nbclient.exceptions import CellExecutionError

# davos never touches the real ~/.davos while testing
_CREATED_DAVOS_HOME: Optional[str] = None
if "DAVOS_HOME" not in os.environ:
    _CREATED_DAVOS_HOME = tempfile.mkdtemp(prefix="davos-test-home-")
    os.environ["DAVOS_HOME"] = _CREATED_DAVOS_HOME

pytest_plugins = ["pytester"]

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parent

_ANSI_REGEX = re.compile(r"\x1b\[[0-9;]*m")
_RESULT_REGEX = re.compile(
    r"<div id='(\w+)_result' style=\"white-space:pre\">(.*)</div>", re.DOTALL
)
# markers handled inside the notebook (by utils.mark), not by pytest
_NOTEBOOK_ONLY_MARKS = frozenset({"skipif"})


def _git_head() -> str:
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, check=True,
        capture_output=True, text=True
    ).stdout.strip()


def substitute_template_vars(nb: nbformat.NotebookNode) -> None:
    """Replace the ``$VAR$`` placeholders in every cell of `nb`, in place."""
    values = {
        "$NOTEBOOK_TYPE$": "jupyter",
        "$PYTHON_VERSION$": f"{sys.version_info.major}.{sys.version_info.minor}",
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
        names = ("JPY_SESSION_NAME", "DAVOS_TEST_KERNEL_PYTHON", "GITHUB_WORKSPACE")
        saved = {k: os.environ.get(k) for k in names}
        os.environ["JPY_SESSION_NAME"] = str(self.path.resolve())
        os.environ["DAVOS_TEST_KERNEL_PYTHON"] = sys.executable
        # the old CI set this; some notebooks assume it
        os.environ.setdefault("GITHUB_WORKSPACE", str(REPO_ROOT))
        client = nbclient.NotebookClient(
            nb, kernel_name="python3",
            timeout=int(os.environ.get("DAVOS_TEST_CELL_TIMEOUT", "900")),
            resources={"metadata": {"path": str(TESTS_DIR)}},
        )
        try:
            client.execute()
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
            # results of cells that did run are kept; the run is never repeated
            self._results = parse_results(nb)

    def result_for(self, name: str) -> tuple[str, str]:
        self.execute()
        assert self._results is not None
        if name in self._results:
            return self._results[name]
        if self._error is not None:
            return ("FAILED", f"no result for {name}; {self._error}")
        return ("FAILED", f"no result for {name}: run_tests() did not report it")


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


def pytest_runtest_setup(item: pytest.Item) -> None:
    if any(m.name == "colab" for m in item.iter_markers()):
        pytest.skip("Test requires Google Colab")


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    # only remove a DAVOS_HOME this conftest created, never a user-provided one
    if _CREATED_DAVOS_HOME is not None and os.environ.get("DAVOS_HOME") == _CREATED_DAVOS_HOME:
        shutil.rmtree(_CREATED_DAVOS_HOME, ignore_errors=True)
