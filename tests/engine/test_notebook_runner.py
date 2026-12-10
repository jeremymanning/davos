"""The headless notebook runner (tests/conftest.py): real pytest, real notebook, real kernel."""

from pathlib import Path

import nbformat

TESTS_DIR = Path(__file__).resolve().parent.parent


def test_runner_reports_pass_fail_skip(pytester):
    pytester.makeconftest((TESTS_DIR / "conftest.py").read_text())
    (pytester.path / "utils.py").write_text((TESTS_DIR / "utils.py").read_text())
    nb = nbformat.v4.new_notebook(cells=[nbformat.v4.new_code_cell(s) for s in (
        'NOTEBOOK_TYPE = "$NOTEBOOK_TYPE$"',
        "from utils import mark, run_tests",
        "def test_ok():\n    assert NOTEBOOK_TYPE == 'jupyter'",
        "def test_bad():\n    assert False, 'deliberate'",
        "@mark.skipif(True, reason='always')\ndef test_skip():\n    pass",
        "run_tests()")])
    nbformat.write(nb, pytester.path / "test_selftest.ipynb")
    result = pytester.runpytest("test_selftest.ipynb", "-p", "no:cacheprovider")
    result.assert_outcomes(passed=1, failed=1, skipped=1)
    result.stdout.fnmatch_lines(["*AssertionError: deliberate*"])
