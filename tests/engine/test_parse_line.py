"""The `name = smuggle pkg` assignment form of `parse_line`."""

from __future__ import annotations

import pytest

from davos.core.core import parse_line

OK = [
    ("np2 = smuggle numpy  # pip: numpy==2.0", "np2 = smuggle(\"numpy\", 'pip: numpy==2.0')"),
    ("p = smuggle os.path", 'p = smuggle("os.path")'),
    ("    x = smuggle a", '    x = smuggle("a")'),
    ("x=smuggle a", 'x = smuggle("a")'),
    ("x = smuggle a;", 'x = smuggle("a");'),
    ("x = smuggle a ; y = 2", 'x = smuggle("a") ; y = 2'),
    ("x = smuggle a  # just a comment", 'x = smuggle("a")  # just a comment'),
    ("x = 1; y = smuggle a  # pip: a>1", "x = 1; y = smuggle(\"a\", 'pip: a>1')"),
]
UNCHANGED = ["x = smuggle a, b", "x = smuggle a as b", "x = y = smuggle a", "x: int = smuggle a",
             "x += smuggle a", "x = from a smuggle b", "x == smuggle a", "x = smuggle(a)",
             "x = smuggle a if b else c", "x = smuggle a b", "x = smuggle a or b"]


@pytest.mark.parametrize("line,expected", OK)
def test_assignment_form(line, expected):
    assert parse_line(line) == expected


@pytest.mark.parametrize("line", UNCHANGED)
def test_assignment_form_rejects_other_shapes(line):
    assert parse_line(line) == line
