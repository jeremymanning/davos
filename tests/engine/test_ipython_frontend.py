"""The IPython input transformer, on every supported IPython version."""

from __future__ import annotations

import pytest

from davos.core.core import parse_line
from davos.core.transform import transform_lines

from .helpers import ipython_script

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


def test_transform_lines_keeps_non_smuggle_multiline():
    src = ["x = [1,\n", "     2]\n", "smuggle os\n"]
    assert transform_lines(src, parse_line)[:2] == src[:2]


def test_transform_lines_incomplete_input_unchanged():
    src = ["x = (1,\n"]
    assert transform_lines(src, parse_line) == src


def test_transform_lines_keeps_leading_comments_and_indent():
    src = ["# note\n", "\n", "if True:\n", "    smuggle os  # pip: x\n"]
    out = transform_lines(src, parse_line)
    assert out[:3] == src[:3] and out[3].startswith("    smuggle(") and out[3].endswith("\n")


def test_transform_lines_ignores_smuggle_in_string():
    src = ["x = '''a\n", "smuggle b\n", "'''\n"]
    assert transform_lines(src, parse_line) == src
