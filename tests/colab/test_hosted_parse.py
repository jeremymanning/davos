"""
The hosted-Colab runner's reading of notebook output (tests/colab/hosted.py; Task 12).

`hosted-output/test_regexps.out` is the real `colab exec` output of
tests/test_regexps.ipynb on hosted Colab (the runner's first run,
2026-12-13, davos 19807fe), saved unchanged; `hosted-output/test_config.out`
is that of tests/test_config.ipynb in a later run (2026-12-13, davos
6883361), with skipped tests and one failed test. The other tests run
`run_tests()` and the runner's script in real local kernels.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

from engine.helpers import make_notebook, run_in_kernel

from .hosted import RESULTS_PREFIX, ResultsLineError, judge, notebook_script, parse_results, report, template_values

HERE = Path(__file__).resolve().parent
TESTS_DIR = HERE.parent
HOSTED_OUTPUT = (HERE / "hosted-output" / "test_regexps.out").read_text(encoding="utf-8")


def _notebook_tests(notebook: Path) -> list[str]:
    """Names of the `test_*` functions defined in `notebook`'s code cells, in order."""
    cells = json.loads(notebook.read_text(encoding="utf-8"))["cells"]
    source = "\n".join("".join(c["source"]) for c in cells if c["cell_type"] == "code")
    return re.findall(r"^def (test_\w+)\(", source, re.M)


def _without_results_line(output: str) -> str:
    return "".join(line for line in output.splitlines(keepends=True) if not line.startswith(RESULTS_PREFIX))


def _results_line(output: str) -> str:
    (line,) = [line for line in output.splitlines() if line.startswith(RESULTS_PREFIX)]
    return line


def test_hosted_output_gives_every_test_of_the_notebook():
    results = parse_results(HOSTED_OUTPUT)
    expected = _notebook_tests(TESTS_DIR / "test_regexps.ipynb")
    assert results is not None
    assert list(results) == expected
    assert set(results.values()) == {("PASSED", "")}


def test_hosted_output_is_a_passed_notebook():
    run = judge("test_regexps.ipynb", HOSTED_OUTPUT, 0, 44.0)
    assert not run.failed
    assert run.problem == ""
    assert (run.count("PASSED"), run.count("FAILED"), run.count("SKIPPED")) == (38, 0, 0)
    table = report([run]).splitlines()
    assert table[0].split() == ["notebook", "result", "passed", "failed", "skipped", "seconds"]
    assert table[1].split() == ["test_regexps.ipynb", "ok", "38", "0", "0", "44"]


def test_hosted_output_with_a_failed_test_is_a_failed_notebook():
    output = (HERE / "hosted-output" / "test_config.out").read_text(encoding="utf-8")
    results = parse_results(output)
    assert results is not None
    assert list(results) == _notebook_tests(TESTS_DIR / "test_config.ipynb")
    skipped = {name: detail for name, (status, detail) in results.items() if status == "SKIPPED"}
    assert skipped == dict.fromkeys(
        ["test_confirm_install_disabled_noninteractive", "test_noninteractive_warns_if_confirm_install",
         "test_pip_executable_in_kernel_env"],
        "requires Jupyter notebooks",
    )
    status, detail = results["test_suppress_stdout"]
    assert status == "FAILED"
    assert detail.startswith("-" * 75 + "\nAssertionError")
    assert detail.rstrip().endswith("AssertionError: []")
    run = judge("test_config.ipynb", output, 0, 10.0)
    assert run.failed
    assert run.problem == ""
    assert (run.count("PASSED"), run.count("FAILED"), run.count("SKIPPED")) == (17, 1, 3)
    table = report([run])
    assert table.splitlines()[1].split() == ["test_config.ipynb", "FAILED", "17", "1", "3", "10"]
    assert "test_config.ipynb::test_suppress_stdout FAILED\n" + detail in table
    assert "test_config.ipynb::test_pip_executable_in_kernel_env SKIPPED (requires Jupyter notebooks)" in table


def test_output_without_results_line_is_a_failed_notebook():
    output = _without_results_line(HOSTED_OUTPUT)
    assert "test_smuggle_regex_basic PASSED" in output  # the rendered results alone don't count
    assert parse_results(output) is None
    run = judge("test_regexps.ipynb", output, 0, 44.0)
    assert run.failed
    assert run.problem == "no DAVOS-RESULTS line in the output (run_tests() was not reached)"
    assert "test_regexps.ipynb: no DAVOS-RESULTS line" in report([run])


def test_failed_colab_exec_is_a_failed_notebook():
    run = judge("test_regexps.ipynb", HOSTED_OUTPUT, 1, 44.0)
    assert run.failed
    assert run.problem == "colab exec exited with status 1"


@pytest.mark.parametrize("bad", [
    "cut",  # the line cut short (an interrupted kernel)
    "twice",
    "unknown status",
    "not a mapping",
])
def test_unreadable_results_line_is_a_failed_notebook(bad):
    line = _results_line(HOSTED_OUTPUT)
    if bad == "cut":
        output = HOSTED_OUTPUT.replace(line, line[: len(line) // 2])
    elif bad == "twice":
        output = HOSTED_OUTPUT + line + "\n"
    elif bad == "unknown status":
        output = HOSTED_OUTPUT.replace('["PASSED", ""]', '["XPASS", ""]', 1)
    else:
        output = HOSTED_OUTPUT.replace(line, RESULTS_PREFIX + '[["test_a", "PASSED", ""]]')
    with pytest.raises(ResultsLineError):
        parse_results(output)
    run = judge("test_regexps.ipynb", output, 0, 44.0)
    assert run.failed
    assert run.problem


def _kernel_env(tmp_path: Path, results_stdout: bool) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k != "DAVOS_TEST_RESULTS_STDOUT"}
    env["DAVOS_HOME"] = str(tmp_path / "home")
    if results_stdout:
        env["DAVOS_TEST_RESULTS_STDOUT"] = "1"
    return env


# the notebooks' first cell sets these; utils.mark reads them
_SETUP_CELL = "NOTEBOOK_TYPE = 'jupyter'\nIPYTHON_VERSION = 'latest'"
_RUN_TESTS_CELL = '''\
from utils import mark, run_tests

def test_passes():
    assert True

def test_fails():
    assert 1 + 1 == 3, "1 + 1 is not 3 <&>\\nsecond line"

@mark.skipif(True, reason="never <here> & now")
def test_skipped():
    raise AssertionError("must not run")

run_tests()
'''


def test_run_tests_prints_one_results_line_in_a_real_kernel(tmp_path):
    out = run_in_kernel([_SETUP_CELL, _RUN_TESTS_CELL], _kernel_env(tmp_path, True), cwd=TESTS_DIR)
    results = parse_results(out)
    assert results is not None
    assert list(results) == ["test_passes", "test_fails", "test_skipped"]
    assert results["test_passes"] == ("PASSED", "")
    assert results["test_skipped"] == ("SKIPPED", "never <here> & now")
    status, detail = results["test_fails"]
    assert status == "FAILED"
    assert "AssertionError: 1 + 1 is not 3 <&>\nsecond line" in detail
    run = judge("nb.ipynb", out, 0, 1.0)
    assert run.failed and run.problem == ""
    assert "nb.ipynb::test_fails FAILED" in report([run])
    assert "nb.ipynb::test_skipped SKIPPED (never <here> & now)" in report([run])


def test_run_tests_prints_no_results_line_by_default(tmp_path):
    out = run_in_kernel([_SETUP_CELL, _RUN_TESTS_CELL], _kernel_env(tmp_path, False), cwd=TESTS_DIR)
    assert "collected 3 items" in out
    assert parse_results(out) is None


def test_every_template_value_of_every_notebook_is_filled_in():
    values = template_values("0123abc", "someone")
    assert values["$PYTHON_VERSION$"] == "3.13"
    assert values["$IPYTHON_VERSION$"] == "7.34.0"
    notebooks = sorted(TESTS_DIR.glob("test_*.ipynb"))
    assert len(notebooks) == 8
    for notebook in notebooks:
        script = notebook_script(notebook, values)
        assert re.findall(r"\$[A-Z_]+\$", script) == [], notebook.name
        assert "0123abc" in script and "someone" in script, notebook.name


def test_script_runs_cells_in_order_and_stops_at_the_first_failing_one(tmp_path):
    notebook = make_notebook(tmp_path / "nb.ipynb", [
        "import davos\nprint('cell 0 ran')",
        "smuggle textwrap\nprint('cell 1 ran', textwrap.__name__)",
        "raise ValueError('cell 2 fails')",
        "print('cell 3 ran')",
    ])
    script = notebook_script(notebook, {})
    with pytest.raises(ValueError) as excinfo:
        run_in_kernel(script, _kernel_env(tmp_path, True))
    message = str(excinfo.value)
    assert "cell 0 ran" in message
    assert "cell 1 ran textwrap" in message
    assert "cell 2 fails" in message
    assert "DAVOS-HOSTED code cell 2 of nb.ipynb failed; the remaining cells were not run" in message
    assert "cell 3 ran" not in message
