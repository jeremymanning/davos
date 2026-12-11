"""The `name = smuggle pkg` assignment form of `parse_line`."""

from __future__ import annotations

import pytest

from davos.core.core import parse_line
from davos.core.exceptions import OnionParserError
from davos.core.transform import transform_lines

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


GAPS = [
    ("from a smuggle (b,\n    c,  # pip: a==1\n    d)", "b = smuggle(\"a.b\", 'pip: a==1'); c = smuggle(\"a.c\"); d = smuggle(\"a.d\")"),
    ("from a smuggle (b,\n    c  # pip: a==1\n)", "b = smuggle(\"a.b\", 'pip: a==1'); c = smuggle(\"a.c\")"),
    ("smuggle x  # pip: x", "x = smuggle(\"x\", 'pip: x')"),
    ("smuggle a # pip:a", "a = smuggle(\"a\", 'pip: a')"),
    ("smuggle a  # uv: a", "a = smuggle(\"a\", 'uv: a')"),
    ("smuggle a.b as c, d  # pip: a", "c = smuggle(\"a.b\", 'pip: a'); d = smuggle(\"d\")"),
]


@pytest.mark.parametrize("src,expected", GAPS)
def test_parser_gaps(src, expected):
    assert transform_lines((src + "\n").splitlines(keepends=True), parse_line) == [expected + "\n"]


@pytest.mark.parametrize("line", ["smuggle os,", "smuggle a as b,"])
def test_trailing_comma_is_left_for_python(line):
    assert parse_line(line) == line


def test_two_onions_in_one_statement_raise():
    with pytest.raises(OnionParserError, match="only one onion comment"):
        transform_lines(["from a smuggle (b,  # pip: a==1\n", "    c)  # pip: a==2\n"], parse_line)


def test_onion_after_close_paren_with_plain_comment_in_body():
    src = "from a smuggle (b,  # plain\n    c)  # pip: a==1\n"
    assert transform_lines([src.splitlines(keepends=True)[0], src.splitlines(keepends=True)[1]], parse_line) == [
        "b = smuggle(\"a.b\", 'pip: a==1'); c = smuggle(\"a.c\")\n"
    ]


def test_from_form_trailing_comma_is_left_for_python():
    assert parse_line("from a smuggle b,") == "from a smuggle b,"
