"""The IPython input transformer, on every supported IPython version."""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from davos.core.core import parse_line
from davos.core.transform import transform_lines

from .helpers import ipython_script, run_in_kernel
from .test_namespaces import _wheel

CELL = (
    "smuggle os.path as osp\nsmuggle textwrap\n"
    "from collections smuggle (OrderedDict,\n    defaultdict)\n"
    "print(osp.sep, textwrap.__name__, OrderedDict.__name__, defaultdict.__name__)"
)
SCRIPT = ipython_script(CELL, epilogue="print('ENV', sh.user_ns['davos'].config.environment)")


@pytest.mark.parametrize("spec", ["IPython==7.34.0", "IPython>=8,<9", "IPython>=9,<10"])
def test_smuggle_statements_run_in_ipython(spec, ipython_venv, run_script):
    r = run_script(SCRIPT, python=ipython_venv(spec))
    assert r.returncode == 0, r.stderr
    assert "/ textwrap OrderedDict defaultdict" in r.stdout and "ENV IPython>=7.0" in r.stdout


def test_ipython_below_floor_degrades(ipython_venv, run_script):
    r = run_script(
        ipython_script("print(davos.config.environment)"), python=ipython_venv("IPython==7.33.0")
    )
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip().endswith("Python") and "IPython>=7.34" in r.stderr


@pytest.mark.parametrize("option", ["-O", "-OO"])
def test_import_without_docstrings(option, nb_env, tmp_path):  # R30-F7
    """`import davos` in a terminal IPython whose Python drops asserts (`-O`) and docstrings (`-OO`)."""
    cmd = [sys.executable, option, "-m", "IPython", "--no-banner", "-c",
           "import davos; print('IMPORTED', davos.config.environment, __debug__)"]
    r = subprocess.run(cmd, capture_output=True, text=True, env=nb_env | {"IPYTHONDIR": str(tmp_path / "ipython")},
                       check=False)
    assert "IMPORTED IPython>=7.0 False" in r.stdout and "Error" not in r.stdout + r.stderr, r.stdout + r.stderr


@pytest.mark.usefixtures("uv_exe")
def test_smuggling_without_docstrings(nb_env, tmp_path):  # R30-F7
    """A kernel with `PYTHONOPTIMIZE=2`: installs, conflicts, child processes, Projects."""
    index = tmp_path / "index"
    index.mkdir()
    for version in ("1.0", "2.0"):
        _wheel(index, "gadget", version, {"gadget.py": f'"""A docstring."""\nVERSION = {version!r}\n'})
    _wheel(index, "nspart", "1.0", {"nsopt/part.py": "VERSION = '1.0'\n"})
    options = f"--no-index --find-links={index}"
    out = run_in_kernel([
        "import davos, json, subprocess, sys\ndavos.suppress_stdout = True\nout = {'optimize': sys.flags.optimize}",
        f"smuggle gadget  # pip: gadget==1.0 {options}\npart = smuggle nsopt.part  # uv: nspart {options}",
        "try:\n"
        f"    smuggle gadget  # pip: gadget==2.0 {options}\n"
        "except Exception as e:\n"
        "    out['conflict'] = type(e).__name__",
        "child = subprocess.run([sys.executable, '-c', 'import gadget; print(gadget.__file__)'], capture_output=True, text=True)\n"
        "out['found'] = [gadget.VERSION, gadget.__doc__, part.VERSION, child.stdout.strip() == gadget.__file__]\n"
        "davos.project.rename('renamed')\n"
        "out['renamed'] = [davos.project.name, sorted(davos.project.installed_packages)]\n"
        "davos.project.remove(yes=True)\n"
        "out['removed'] = davos.project.env_exists()\n"
        "print(json.dumps(out))",
    ], nb_env | {"PYTHONOPTIMIZE": "2"}, timeout=300)
    packages = [["gadget", "1.0"], ["nspart", "1.0"]]
    found = json.loads(out.splitlines()[-1])
    own = [package for package in found["renamed"][1] if package in packages]  # (a conda Project has pip too)
    assert own == packages
    assert found == {
        "optimize": 2, "conflict": "ImportedPackageConflictError", "found": ["1.0", None, "1.0", True],
        "renamed": ["renamed", found["renamed"][1]], "removed": False,
    }


def test_syntax_errors_without_docstrings(run_script):  # R30-F7
    """davos's own are shown with a traceback, others as IPython shows them, and its `showsyntaxerror` has a docstring."""
    r = run_script(ipython_script("pass", epilogue="""
print('DOC', 'None' in sh.showsyntaxerror.__doc__, 'METHOD UPDATED BY DAVOS PACKAGE' in sh.showsyntaxerror.__doc__)
for code in ('smuggle a  # pip: a --user', 'x = = 1'):
    print('CELL')
    print('FAILED', type(sh.run_cell(code).error_before_exec).__name__)
"""), env={"PYTHONOPTIMIZE": "2", "NO_COLOR": "1"})
    assert r.returncode == 0, r.stderr
    doc, own, other = r.stdout.split("CELL\n")
    assert doc.split() == ["DOC", "False", "True"]
    assert "Traceback" in own and "'--user' is reserved by davos" in own and "FAILED OnionArgumentError" in own
    assert "Traceback" not in other and "invalid syntax" in other and "FAILED SyntaxError" in other


def test_transform_lines_keeps_non_smuggle_multiline():
    src = ["x = [1,\n", "     2]\n", "smuggle os\n"]
    assert transform_lines(src, parse_line)[:2] == src[:2]


def test_transform_lines_incomplete_input_unchanged():
    src = ["x = (1,\n"]
    assert transform_lines(src, parse_line) == src


def test_transform_lines_keeps_leading_comments_and_indent():
    src = ["# note\n", "\n", "if True:\n", "    smuggle os  # pip: x\n"]
    out = transform_lines(src, parse_line)
    assert out[:3] == src[:3] and out[3].startswith("    os = smuggle(") and out[3].endswith("\n")


def test_transform_lines_ignores_smuggle_in_string():
    src = ["x = '''a\n", "smuggle b\n", "'''\n"]
    assert transform_lines(src, parse_line) == src


def test_transformer_emits_assignment_form():
    assert parse_line("smuggle foo as bar    # pip: foo==0.0.1") == "bar = smuggle(\"foo\", 'pip: foo==0.0.1')"
    assert parse_line("smuggle a.b") == 'a = smuggle("a.b", top_level=True)'
    assert parse_line("from a smuggle b, c as d  # pip: a==1") == \
           "b = smuggle(\"a.b\", 'pip: a==1'); d = smuggle(\"a.c\")"


def test_ipython_smuggle_installs_and_binds(ipython_venv, run_script, tmp_path):
    cell = ("smuggle tabulate  # pip: tabulate==0.9.0\nsmuggle os.path\n"
            "def f():\n    smuggle textwrap as tw\n    return tw.__name__\n"
            "print(tabulate.__version__, tabulate.__file__, os.sep, f())")
    r = run_script(ipython_script(cell), python=ipython_venv("IPython>=9,<10"))
    version, file, sep, local = r.stdout.split()[-4:]
    assert (version, sep, local) == ("0.9.0", "/", "textwrap")
    assert file.startswith(str(tmp_path / "davos-home" / "projects"))


def test_transformer_semicolon_statements():
    assert parse_line("x = 1; smuggle os") == 'x = 1; os = smuggle("os")'
    assert parse_line("smuggle os; y = 2") == 'os = smuggle("os"); y = 2'
    assert parse_line("x = ';'; smuggle os.path; y = 2  # pip: z") == \
           'x = \';\'; os = smuggle("os.path", top_level=True); y = 2  # pip: z'


def test_ipython_semicolon_smuggle_runs(ipython_venv, run_script):
    cell = ("x = 1; smuggle os\nsmuggle textwrap; y = 2\n"
            "print('SEMI', x, y, os.sep, textwrap.__name__)")
    r = run_script(ipython_script(cell), python=ipython_venv("IPython>=9,<10"))
    assert r.returncode == 0, r.stderr
    assert "SEMI 1 2 / textwrap" in r.stdout


ASSIGN_CELL = (
    "tw = smuggle textwrap\np = smuggle os.path\ndef f():\n    j = smuggle json\n    return j.__name__\n"
    "print(tw.__name__, p.__name__, f(), 'j' in dir())"
)


@pytest.mark.parametrize("spec", ["IPython==7.34.0", "IPython>=8,<9", "IPython>=9,<10"])
def test_assignment_form_runs_in_ipython(spec, ipython_venv, run_script):
    r = run_script(ipython_script(ASSIGN_CELL), python=ipython_venv(spec))
    assert r.returncode == 0, r.stderr
    expected = "ntpath" if sys.platform == "win32" else "posixpath"
    assert r.stdout.strip().endswith(f"textwrap {expected} json False")


@pytest.mark.parametrize("spec", ["IPython==7.34.0", "IPython>=8,<9", "IPython>=9,<10"])
def test_assignment_form_other_shapes_are_syntax_errors(spec, ipython_venv, run_script):
    script = (
        "from IPython.core.interactiveshell import InteractiveShell\n"
        "sh = InteractiveShell.instance()\n"
        "sh.run_cell('import davos')\n"
        "res = sh.run_cell('x = smuggle a, b')\n"
        "print('ERR', type(res.error_before_exec).__name__)\n"
    )
    r = run_script(script, python=ipython_venv(spec))
    assert r.returncode == 0, r.stderr
    assert "ERR SyntaxError" in r.stdout


def test_assignment_form_installs_in_kernel(tmp_path):
    env = dict(os.environ) | {"DAVOS_HOME": str(tmp_path / "h")}
    cells = [
        "import davos, importlib.metadata",
        "tc = smuggle termcolor  # pip: termcolor==2.4.0\n"
        "print(importlib.metadata.version('termcolor'), 'termcolor' in davos.config.smuggled)",
    ]
    assert run_in_kernel(cells, env).strip().endswith("2.4.0 True")


SHELL_REGRESSIONS = [
    ("!echo hi", "", "hi"),
    ("%time x = 1\nprint(x)", "", "1"),
    ("smuggle \\\n    textwrap\nprint(textwrap.__name__)", "", "textwrap"),
    ("smuggle textwrap", "print(sh.user_ns['textwrap'].__name__)", "textwrap"),
    ("if False:\n    pass\nelse:\n    smuggle textwrap\nprint(textwrap.__name__)", "", "textwrap"),
]


@pytest.mark.parametrize("cell,epilogue,expected", SHELL_REGRESSIONS)
def test_shell_regressions_ipython9(cell, epilogue, expected, ipython_venv, run_script):
    r = run_script(ipython_script(cell, epilogue=epilogue), python=ipython_venv("IPython>=9,<10"))
    assert r.returncode == 0, r.stderr
    assert expected in r.stdout


def test_trailing_comma_is_a_syntax_error_ipython9(ipython_venv, run_script):
    script = (
        "from IPython.core.interactiveshell import InteractiveShell\n"
        "sh = InteractiveShell.instance()\n"
        "sh.run_cell('import davos')\n"
        "res = sh.run_cell('smuggle os,')\n"
        "print('ERR', type(res.error_before_exec).__name__)\n"
    )
    r = run_script(script, python=ipython_venv("IPython>=9,<10"))
    assert r.returncode == 0, r.stderr
    assert "ERR SyntaxError" in r.stdout
