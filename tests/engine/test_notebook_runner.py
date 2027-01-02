"""The headless notebook runner (tests/conftest.py): real pytest, real notebook, real kernel."""

import io
import os
import sys
from pathlib import Path

import nbformat
import pytest

from .helpers import REPO, run_in_kernel

TESTS_DIR = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _inner_runs_off_the_terminal(monkeypatch):
    """pytester also writes each inner run's report (deliberate failures included) to `sys.stdout`/`sys.stderr`.

    Those copies go to buffers here, not the terminal (the suite runs with
    `--capture=no`, where capture fixtures pass output through). Each test
    has the same text in its `RunResult` (`result.stdout`/`stderr`), which
    its assertions match against and show when they fail.
    """
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    monkeypatch.setattr(sys, "stderr", io.StringIO())


@pytest.fixture(autouse=True)
def _default_runner_mode(monkeypatch):
    """These tests run the runner in its default mode (Jupyter, `python3` kernel), whatever mode the outer run uses."""
    monkeypatch.delenv("DAVOS_TEST_NOTEBOOK_TYPE", raising=False)
    monkeypatch.delenv("DAVOS_TEST_KERNEL_NAME", raising=False)
    monkeypatch.delenv("DAVOS_TEST_PLAIN_KERNEL_IN_COLAB_MODE", raising=False)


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


NB_TYPE = 'NOTEBOOK_TYPE = "$NOTEBOOK_TYPE$"'


def _write_nb(pytester, name, sources):
    nb = nbformat.v4.new_notebook(cells=[nbformat.v4.new_code_cell(s) for s in sources])
    nbformat.write(nb, pytester.path / name)


def test_runner_round_trips_html_special_characters_in_failures(pytester):
    pytester.makeconftest((TESTS_DIR / "conftest.py").read_text())
    (pytester.path / "utils.py").write_text((TESTS_DIR / "utils.py").read_text())
    _write_nb(pytester, "test_html.ipynb", [
        NB_TYPE,
        "from utils import run_tests",
        "def test_html():\n    assert '</div>' == '&amp;', 'got </div> & <b>x</b>'",
        "run_tests()"])
    result = pytester.runpytest("test_html.ipynb", "-p", "no:cacheprovider")
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*assert '</div>' == '&amp;', 'got </div> & <b>x</b>'*",
                                 "*AssertionError: got </div> & <b>x</b>*"])


@pytest.mark.parametrize("ending", ["failed-test", "dead-kernel"])
def test_runner_keeps_kernel_stderr_off_the_terminal_and_attaches_it_to_failures(pytester, ending):
    """F10: the notebook kernel's own log (fd 2 of its process) is no test output; failures carry it.

    The inner pytest runs as the suite does (`--capture=no`) in a subprocess,
    so whatever reaches its terminal is in `result.stdout`/`result.stderr`.
    """
    pytester.makeconftest((TESTS_DIR / "conftest.py").read_text())
    (pytester.path / "utils.py").write_text((TESTS_DIR / "utils.py").read_text())
    last = "run_tests()" if ending == "failed-test" else "os._exit(1)"
    _write_nb(pytester, "test_kernel_log.ipynb", [
        NB_TYPE,
        "import os, sys\nfrom utils import run_tests\nsys.__stderr__.write('kernel-process-stderr\\n')\nsys.__stderr__.flush()",
        "def test_ok():\n    pass",
        "def test_bad():\n    assert False, 'deliberate'",
        last])
    result = pytester.runpytest_subprocess("test_kernel_log.ipynb", "-p", "no:cacheprovider", "--capture=no")
    out, err = result.stdout.str(), result.stderr.str()
    assert "kernel-process-stderr" not in err and "IPKernelApp" not in err, err
    if ending == "failed-test":
        result.assert_outcomes(passed=1, failed=1)
        expected = 1
    else:
        result.assert_outcomes(failed=2)
        expected = 2
    # once in each failure's report, after the failure itself (the short test
    # summary repeats whole messages where pytest doesn't shorten them, e.g. with CI set)
    reports = out.split("short test summary info")[0]
    assert reports.count("kernel log (stderr of the kernel process):") == expected, out
    assert reports.count("kernel-process-stderr") == expected, out


def test_runner_reports_dead_kernel_once_for_every_test(pytester, monkeypatch):
    monkeypatch.setenv("DAVOS_TEST_CELL_TIMEOUT", "5")
    pytester.makeconftest((TESTS_DIR / "conftest.py").read_text())
    (pytester.path / "utils.py").write_text((TESTS_DIR / "utils.py").read_text())
    _write_nb(pytester, "test_dead.ipynb", [
        NB_TYPE,
        "import os\nfrom utils import run_tests\nwith open('runs.txt', 'a') as f:\n    f.write('x')",
        "def test_a():\n    pass",
        "def test_b():\n    pass",
        "os._exit(1)",
        "run_tests()"])
    result = pytester.runpytest("test_dead.ipynb", "-p", "no:cacheprovider")
    result.assert_outcomes(failed=2)
    result.stdout.fnmatch_lines(["*notebook execution died/timed out*"])
    assert (pytester.path / "runs.txt").read_text() == "x"


def test_runner_reports_timeout_once_for_every_test(pytester, monkeypatch):
    monkeypatch.setenv("DAVOS_TEST_CELL_TIMEOUT", "3")
    pytester.makeconftest((TESTS_DIR / "conftest.py").read_text())
    (pytester.path / "utils.py").write_text((TESTS_DIR / "utils.py").read_text())
    _write_nb(pytester, "test_slow.ipynb", [
        NB_TYPE,
        "import time\nfrom utils import run_tests\nwith open('runs.txt', 'a') as f:\n    f.write('x')",
        "def test_a():\n    pass",
        "def test_b():\n    pass",
        "time.sleep(60)",
        "run_tests()"])
    result = pytester.runpytest("test_slow.ipynb", "-p", "no:cacheprovider")
    result.assert_outcomes(failed=2)
    result.stdout.fnmatch_lines(["*notebook execution died/timed out*"])
    assert (pytester.path / "runs.txt").read_text() == "x"


def test_timeout_limits_each_retry_attempt_not_all(pytester):
    """`mark.timeout` applies to each `retry_on_transport_error` attempt (after its wait), not to their sum.

    Three 2 s attempts (two failing with a real git transport error text)
    plus the 0.5 s and 1 s waits take 7.5 s, over the 3 s limit; each
    attempt is within it. One attempt over the limit still times out.
    """
    pytester.makeconftest((TESTS_DIR / "conftest.py").read_text())
    (pytester.path / "utils.py").write_text((TESTS_DIR / "utils.py").read_text())
    _write_nb(pytester, "test_retry_timeout.ipynb", [
        NB_TYPE,
        "import time\nfrom utils import mark, retry_on_transport_error, run_tests",
        "@mark.timeout(3)\ndef test_retried_within_limit():\n"
        "    calls = []\n"
        "    def attempt():\n"
        "        calls.append(1)\n"
        "        time.sleep(2)\n"
        "        if len(calls) < 3:\n"
        "            raise RuntimeError('RPC failed; curl 92 HTTP/2 stream 5 was not closed cleanly: CANCEL')\n"
        "        return len(calls)\n"
        "    assert retry_on_transport_error(attempt, backoff=0.5) == 3",
        "@mark.timeout(3)\ndef test_one_attempt_over_limit():\n"
        "    retry_on_transport_error(lambda: time.sleep(5), backoff=0.5)",
        "run_tests()"])
    result = pytester.runpytest("test_retry_timeout.ipynb", "-p", "no:cacheprovider")
    result.assert_outcomes(passed=1, failed=1)
    result.stdout.fnmatch_lines(["*test_one_attempt_over_limit' timed out after 3 seconds*"])


def _helpers_test_file(pytester, call):
    # The helpers are loaded by file path, not as `tests.engine.helpers`:
    # IPython 7.34 appends its own `IPython/extensions` directory to sys.path
    # when it is imported (IPython/__init__.py), and that directory holds a
    # regular package `tests/` that wins over this repository's namespace
    # package `tests` (verified; IPython 8 and later do not do this).
    helpers = REPO / "tests" / "engine" / "helpers.py"
    pytester.makepyfile(
        "import importlib.util, sys\n"
        f"spec = importlib.util.spec_from_file_location('davos_engine_helpers', {str(helpers)!r})\n"
        "helpers = importlib.util.module_from_spec(spec)\n"
        # registered before it runs, as importlib's recipe does: its dataclasses look their module up
        "sys.modules[spec.name] = helpers\n"
        "spec.loader.exec_module(helpers)\n"
        f"def test_x():\n    helpers.require_or_skip({call})\n"
    )


def test_required_tool_turns_skip_into_failure(pytester, monkeypatch):
    _helpers_test_file(pytester, "'colab-kernel', 'demo'")
    monkeypatch.delenv("DAVOS_REQUIRE_TOOLS", raising=False)
    pytester.runpytest().assert_outcomes(skipped=1)
    monkeypatch.setenv("DAVOS_REQUIRE_TOOLS", "uv,colab-kernel")
    pytester.runpytest().assert_outcomes(failed=1)


def test_unknown_required_tool_name_fails_loudly(pytester, monkeypatch):
    _helpers_test_file(pytester, "'colab-kernel', 'demo'")
    monkeypatch.setenv("DAVOS_REQUIRE_TOOLS", "uv,jupyter-server")  # typo: missing the s
    result = pytester.runpytest()
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*unknown tool name(s)*jupyter-server*"])
    monkeypatch.delenv("DAVOS_REQUIRE_TOOLS")
    _helpers_test_file(pytester, "'nosuchtool', 'demo'")
    pytester.runpytest().assert_outcomes(failed=1)


def test_workflow_required_tools_are_known():
    import re

    from .helpers import KNOWN_TOOLS

    text = (REPO / ".github" / "workflows" / "ci-tests.yml").read_text()
    values = re.findall(r"DAVOS_REQUIRE_TOOLS:\s*(\S+)", text)
    assert values
    for value in values:
        assert set(value.split(",")) <= set(KNOWN_TOOLS), value


def test_workflows_pin_third_party_actions_by_commit():
    """F11: an action outside GitHub's own `actions/` is pinned to a full commit SHA, its tag in a comment."""
    import re

    pinned = []
    for workflow in sorted((REPO / ".github" / "workflows").glob("*.yml")):
        for line in workflow.read_text().splitlines():
            m = re.match(r"\s*-?\s*uses:\s*([^@\s]+)@(\S+)(.*)$", line)
            if m is None or m[1].startswith("actions/"):
                continue
            assert re.fullmatch(r"[0-9a-f]{40}", m[2]) and re.fullmatch(r"\s+# v\d+(\.\d+)*", m[3]), (workflow.name, line)
            pinned.append(m[1])
    assert pinned


def test_ci_lints_every_workflow():
    """F11: the lint job runs actionlint on every workflow file (the credential workflow included)."""
    import re

    text = (REPO / ".github" / "workflows" / "ci-tests.yml").read_text()
    (command,) = re.findall(r"run: uvx --from actionlint-py actionlint (.*)", text)
    files = sorted(f".github/workflows/{p.name}" for p in (REPO / ".github" / "workflows").glob("*.yml"))
    assert sorted(command.split()) == files, command


def test_runner_colab_mode(pytester, monkeypatch):
    """DAVOS_TEST_NOTEBOOK_TYPE=colab: `$NOTEBOOK_TYPE$` is colab, `$DAVOS_SOURCE$` is checkout (C6), no
    JPY_SESSION_NAME, colab-marked tests run and jupyter-marked ones are skipped (also by pytest).
    The kernel is plain python3: DAVOS_TEST_PLAIN_KERNEL_IN_COLAB_MODE turns off the Colab-kernel check (conftest's
    pytest_sessionstart)."""
    monkeypatch.setenv("DAVOS_TEST_NOTEBOOK_TYPE", "colab")
    monkeypatch.setenv("DAVOS_TEST_PLAIN_KERNEL_IN_COLAB_MODE", "1")
    monkeypatch.setenv("JPY_SESSION_NAME", "/not/this/notebook.ipynb")
    pytester.makeconftest((TESTS_DIR / "conftest.py").read_text())
    (pytester.path / "utils.py").write_text((TESTS_DIR / "utils.py").read_text())
    _write_nb(pytester, "test_colabmode.ipynb", [
        NB_TYPE,
        "import os, sys\nfrom utils import mark, run_tests",
        "def test_values():\n    assert (NOTEBOOK_TYPE, '$DAVOS_SOURCE$') == ('colab', 'checkout')\n"
        "    assert 'JPY_SESSION_NAME' not in os.environ\n"
        "    assert os.environ['DAVOS_TEST_KERNEL_PYTHON'] == sys.executable",
        "@mark.colab\ndef test_colab_only():\n    pass",
        "@mark.jupyter\ndef test_jupyter_only():\n    pass",
        "run_tests()"])
    result = pytester.runpytest("test_colabmode.ipynb", "-p", "no:cacheprovider", "-rs")
    result.assert_outcomes(passed=2, skipped=1)
    result.stdout.fnmatch_lines(["*Test requires Jupyter notebooks*"])


def test_colab_type_needs_a_colab_kernel(pytester, monkeypatch):
    """V1: DAVOS_TEST_NOTEBOOK_TYPE=colab with a kernelspec that isn't Colab's kernel class stops the run at once."""
    pytester.makeconftest((TESTS_DIR / "conftest.py").read_text())
    pytester.makepyfile("def test_x():\n    pass\n")
    monkeypatch.setenv("DAVOS_TEST_NOTEBOOK_TYPE", "colab")
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider")
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines([
        "ERROR: DAVOS_TEST_NOTEBOOK_TYPE=colab, but*'python3' (the default: DAVOS_TEST_KERNEL_NAME is not set)*"
        "google.colab._kernel.Kernel*"
    ])
    assert "test_x" not in result.stdout.str()


_KERNEL_FD_STDERR = "import sys\nprint('cell output')\nsys.__stderr__.write('kernel-process-stderr\\n')\nsys.__stderr__.flush()\n"


def test_kernel_process_stderr_stays_off_the_terminal(capfd, tmp_path):
    """The kernel's own log (fd 2 of the kernel process, e.g. ipykernel's TCP warning) never reaches the test output."""

    env = {**os.environ, "DAVOS_HOME": str(tmp_path)}
    assert run_in_kernel(_KERNEL_FD_STDERR, env) == "cell output\n"
    captured = capfd.readouterr()
    assert "kernel-process-stderr" not in captured.err + captured.out
    assert "IPKernelApp" not in captured.err + captured.out


def test_kernel_process_stderr_is_attached_to_errors(capfd, tmp_path):

    env = {**os.environ, "DAVOS_HOME": str(tmp_path)}
    with pytest.raises(ValueError, match="deliberate") as excinfo:
        run_in_kernel([_KERNEL_FD_STDERR, "raise ValueError('deliberate')"], env)
    (note,) = excinfo.value.__notes__
    assert note.startswith("kernel log (stderr of the kernel process):\n")
    assert "kernel-process-stderr" in note
    assert "kernel-process-stderr" not in capfd.readouterr().err
