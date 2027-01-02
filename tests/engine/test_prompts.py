"""davos's yes/no prompts answered through a real kernel's stdin.

Each test runs code in a real kernel (the plain `python3` one and, where it is
installed, the Colab-like `colab` one), replies to the kernel's `input_request`
messages with `input_reply` (`run_in_kernel_with_input`), and reads back what
the code printed and the prompts the kernel sent. `input` and `prompt_input`
are never replaced. These replace the notebook tests that stubbed `input`
(Behavior row C3). The last tests check the kernel helpers' own timeouts.
"""

from __future__ import annotations

import importlib.util
import time
from pathlib import Path

import pytest
from jupyter_client.kernelspec import find_kernel_specs

from .helpers import (
    make_notebook,
    open_session,
    require_or_skip,
    run_in_kernel,
    run_in_kernel_with_input,
    run_in_session_kernel,
    start_jupyter_server,
)
from .test_namespaces import _wheel

KERNELS = ["python3", "colab"]


@pytest.fixture(params=KERNELS)
def kernel(request: pytest.FixtureRequest) -> str:
    name = str(request.param)
    if name not in find_kernel_specs():
        require_or_skip("colab-kernel", "no 'colab' kernelspec (tests/colab/install_kernel.py): the Colab-like prompt tests need it")
    return name


@pytest.fixture
def env(kernel: str, nb_env: dict[str, str], tmp_path: Path) -> dict[str, str]:
    """The kernel's environment: a notebook Project (python3) or none, as hosted Colab has (colab)."""
    if kernel == "python3":
        return nb_env
    runtime = tmp_path / "rt"
    runtime.mkdir()
    out = {k: v for k, v in nb_env.items() if k != "JPY_SESSION_NAME"}
    return out | {"JUPYTER_RUNTIME_DIR": str(runtime)}


def _ask(
    call: str, env: dict[str, str], kernel: str, answers: list[str | type[KeyboardInterrupt]]
) -> tuple[str, list[str]]:
    """Run `davos.core.core.prompt_input(...)` (`call` is its argument list) and print its result or the exception's type name."""
    cell = (
        "try:\n"
        f"    print(davos.core.core.prompt_input({call}))\n"
        "except BaseException as e:\n"
        "    print(type(e).__name__)\n"
    )
    return run_in_kernel_with_input(["import davos", cell], env, answers, kernel_name=kernel)


def test_prompt_input_yes(env, kernel):
    """The answer 'yes' returns True; the prompt ends with [y/n]."""
    out, prompts = _ask("'prompt question?'", env, kernel, ["yes"])
    assert out.strip() == "True", f"Expected: True\nFound: {out}"
    assert len(prompts) == 1
    assert prompts[0].strip().endswith("[y/n]"), f"Expected prompt to end with '[y/n]'\nFound: {prompts[0]}"


def test_prompt_input_no(env, kernel):
    """The answer 'no' returns False; the prompt ends with [y/n]."""
    out, prompts = _ask("'prompt question?'", env, kernel, ["no"])
    assert out.strip() == "False", f"Expected: False\nFound: {out}"
    assert len(prompts) == 1
    assert prompts[0].strip().endswith("[y/n]"), f"Expected prompt to end with '[y/n]'\nFound: {prompts[0]}"


def test_prompt_input_default_accept(env, kernel):
    """Return with no text when a default IS set takes the default."""
    out, prompts = _ask("'prompt question?', default='y'", env, kernel, [""])
    assert out.strip() == "True", f"Expected: True\nFound: {out}"
    assert len(prompts) == 1
    assert prompts[0].strip().endswith("[Y/n]"), f"Expected prompt to end with '[Y/n]'\nFound: {prompts[0]}"


def test_prompt_input_default_reject(env, kernel):
    """Return with no text when NO default is set asks again, until a real answer."""
    out, prompts = _ask("'prompt question?', default=None", env, kernel, ["", "", "", "y"])
    assert out.strip() == "True", f"Expected: True\nFound: {out}"
    assert prompts[-1].strip().endswith("[y/n]"), f"Expected prompt to end with '[y/n]'\nFound: {prompts[-1]}"
    assert len(prompts) == 4, (
        "Expected to cycle through empty inputs until reaching non-empty "
        f"string. Input was accepted after {len(prompts)} prompts"
    )


def test_prompt_input_default_invalid(env, kernel):
    """An invalid `default` raises ValueError (before any prompt)."""
    out, prompts = _ask("'prompt question?', default='Q'", env, kernel, [])
    assert out.strip() == "ValueError", f"Expected: ValueError\nFound: {out}"
    assert prompts == []


def test_prompt_input_interrupt_accept(env, kernel):
    """A KeyboardInterrupt while waiting returns the `interrupt` value when one IS set."""
    out, prompts = _ask("'prompt question?', default='no', interrupt='y'", env, kernel, [KeyboardInterrupt])
    assert out.strip() == "True", f"Expected: True\nFound: {out}"
    assert len(prompts) == 1
    assert prompts[0].strip().endswith("[y/N]"), f"Expected prompt to end with '[y/N]'\nFound: {prompts[0]}"


def test_prompt_input_interrupt_raise(env, kernel):
    """A KeyboardInterrupt while waiting is raised when NO `interrupt` value is set."""
    out, prompts = _ask("'prompt question?', default='yes'", env, kernel, [KeyboardInterrupt])
    assert out.strip() == "KeyboardInterrupt", f"Expected: KeyboardInterrupt\nFound: {out}"
    assert len(prompts) == 1
    assert prompts[0].strip().endswith("[Y/n]"), f"Expected prompt to end with '[Y/n]'\nFound: {prompts[0]}"


def test_prompt_input_interrupt_invalid(env, kernel):
    """An invalid `interrupt` raises ValueError."""
    out, prompts = _ask("'prompt question?', interrupt='Z'", env, kernel, [])
    assert out.strip() == "ValueError", f"Expected: ValueError\nFound: {out}"
    assert prompts == []  # `interrupt` is validated before the prompt is shown


# whether termcolor 2.4.0 (the version the tests smuggle) is the termcolor
# found: the kernel's environment may ship another termcolor (the Colab-like
# one has Colab's termcolor 3.3.0, G8), never this one
_INSTALLED = (
    "import importlib.metadata\n"
    "def _installed():\n"
    "    try:\n"
    "        return importlib.metadata.version('termcolor') == '2.4.0'\n"
    "    except importlib.metadata.PackageNotFoundError:\n"
    "        return False\n"
)


def test_smuggle_confirm_install_yes(env, kernel):
    """With `confirm_install` on, `smuggle` asks first (one prompt naming the package), then installs and imports it."""
    cells = [
        "import davos\ndavos.confirm_install = True\n" + _INSTALLED + "assert not _installed()",
        "smuggle termcolor  # pip: termcolor==2.4.0",
        "import sys\n"
        "assert _installed()\n"
        "assert 'termcolor' in sys.modules\n"
        "assert termcolor is sys.modules['termcolor']\n"
        "assert str(davos.config.project.site_packages_dir) in termcolor.__file__\n"
        "print('ok')",
    ]
    out, prompts = run_in_kernel_with_input(cells, env, ["y"], timeout=300, kernel_name=kernel)
    assert out.strip().endswith("ok")
    assert len(prompts) == 1, f"Expected one prompt, got {prompts!r}"
    assert "termcolor" in prompts[0], f"prompt_input was not asked about termcolor: {prompts!r}"


def test_smuggle_confirm_install_no_raises(env, kernel):
    """When `confirm_install` is on, 'n' raises SmugglerError and neither installs nor imports the package."""
    cells = [
        "import davos\ndavos.confirm_install = True\n" + _INSTALLED + "assert not _installed()",
        "try:\n"
        "    smuggle termcolor  # pip: termcolor==2.4.0\n"
        "except davos.core.exceptions.SmugglerError:\n"
        "    print('SmugglerError')",
        "import sys\nassert not _installed()\nassert 'termcolor' not in sys.modules\nprint('ok')",
    ]
    out, prompts = run_in_kernel_with_input(cells, env, ["n"], timeout=300, kernel_name=kernel)
    assert out.split() == ["SmugglerError", "ok"]
    assert len(prompts) == 1 and "termcolor" in prompts[0], f"Expected one prompt naming termcolor: {prompts!r}"


def test_no_input_overrides_confirm_install(env, kernel, tmp_path):  # R30-F5
    """`--no-input` turns the question off for its own smuggle only, as the README says."""
    for name in ("quiet", "asked"):
        _wheel(tmp_path, f"davos_{name}", "1.0", {f"davos_{name}.py": "VERSION = '1.0'\n"})
    options = f"--no-index --find-links={tmp_path}"
    cells = [
        "import davos\ndavos.suppress_stdout = True\ndavos.confirm_install = True",
        f"smuggle davos_quiet  # pip: davos_quiet --no-input {options}",
        "print(davos_quiet.VERSION, davos.confirm_install)",
        f"smuggle davos_asked  # pip: davos_asked {options}",
        "print(davos_asked.VERSION)",
    ]
    out, prompts = run_in_kernel_with_input(cells, env, ["y"], timeout=300, kernel_name=kernel)
    assert out.split() == ["1.0", "True", "1.0"]
    assert len(prompts) == 1 and "davos-asked" in prompts[0] and "quiet" not in prompts[0], prompts
    assert prompts[0].rstrip().endswith("[Y/n]")  # (as the README says)


def test_remove_user_cancels(env, kernel):
    """`Project.remove()` does nothing when the user answers 'n' to the confirmation prompt."""
    cells = [
        "import davos\n"
        "tmp_project = davos.core.project.ConcreteProject('tmp-project')\n"
        "tmp_project_dir = tmp_project.project_dir\n"
        "assert tmp_project_dir.is_dir(), f'Expected {tmp_project_dir} to exist at start of test'\n"
        "tmp_project.remove()\n"
        "assert tmp_project_dir.is_dir(), f'Expected {tmp_project_dir} to exist after responding \"n\" to user confirmation prompt.'\n"
        "print(tmp_project.name)",
    ]
    out, prompts = run_in_kernel_with_input(cells, env, ["n"], kernel_name=kernel)
    assert out.strip().splitlines()[-1] == "tmp-project"  # F18: the original name is kept
    assert len(prompts) == 1 and "tmp-project" in prompts[0], prompts


# a cell that prints forever, a message every 10 ms
STEADY_OUTPUT = "import time\nwhile True:\n    print('x')\n    time.sleep(0.01)"


def test_run_in_kernel_with_input_times_out_despite_steady_output(nb_env):
    """The helper's timeout is a deadline for the cell: output arriving all the time does not postpone it."""
    start = time.monotonic()
    with pytest.raises(RuntimeError, match="timed out"):
        run_in_kernel_with_input(["import davos", STEADY_OUTPUT], nb_env, [], timeout=5)
    assert time.monotonic() - start < 5 + 25  # deadline + kernel start and shutdown


def test_run_in_kernel_times_out_despite_steady_output(nb_env):
    """As for `run_in_kernel_with_input`: `run_in_kernel`'s timeout is a deadline for the cell."""
    start = time.monotonic()
    with pytest.raises(RuntimeError, match="timed out after 5 s"):
        run_in_kernel(["import davos", STEADY_OUTPUT], nb_env, timeout=5)
    assert time.monotonic() - start < 5 + 25  # deadline + kernel start and shutdown


def test_run_in_session_kernel_times_out_despite_steady_output(tmp_path):
    """As for `run_in_kernel`, in a kernel a real Jupyter server started."""
    if importlib.util.find_spec("jupyter_server") is None:
        require_or_skip("jupyter-servers", "jupyter_server not importable: no server to start a kernel")
    make_notebook(tmp_path / "root" / "nb.ipynb")
    with start_jupyter_server("server", tmp_path / "root", env={"DAVOS_HOME": str(tmp_path / "home")}) as s:
        kid = open_session(s, "nb.ipynb")
        assert run_in_session_kernel(s, kid, "print('ready')").strip() == "ready"
        start = time.monotonic()
        with pytest.raises(RuntimeError, match="timed out after 5 s"):
            run_in_session_kernel(s, kid, STEADY_OUTPUT, timeout=5)
        assert time.monotonic() - start < 5 + 10  # deadline + connecting
