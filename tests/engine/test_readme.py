"""What the README lists is what davos has."""

from __future__ import annotations

import inspect
import re
from typing import get_args

import pytest

import davos
from davos.core.core import parse_line
from davos.core.onion import InstallerName
from davos.core.parsers import RESERVED_OPTIONS
from davos.core.regexps import onion_regex

from .helpers import REPO

README = (REPO / "README.md").read_text(encoding="utf-8")


def _rows(header: str) -> list[list[str]]:
    """The cells of the Markdown table whose first line starts with `header`."""
    lines = README[README.index(f"\n{header}") + 1:].split("\n\n")[0].splitlines()
    return [[cell.strip() for cell in line.strip("|").split("|")] for line in lines[2:]]


@pytest.mark.parametrize("installer", ["pip", "uv", "conda", "mamba"])
def test_reserved_options(installer):  # R30-F1
    rows = {name.strip("`"): re.findall(r"`([^`]+)`", options) for name, options in _rows("|Installer|Reserved options|")}
    assert set(rows) == set(RESERVED_OPTIONS) == {"pip", "uv", "conda", "mamba"}
    listed = rows[installer]
    assert len(listed) == len(set(listed)) > 5
    assert set(listed) == set(RESERVED_OPTIONS[installer])


def test_onion_regex():
    assert f"```regex\n{onion_regex.pattern}\n```" in README
    installers = re.search(r'installer       ::=  \((.*)\)', README)
    assert installers is not None
    assert tuple(re.findall(r'"(\w+)"', installers[1])) == tuple(name for part in get_args(InstallerName) for name in get_args(part))


def test_config_fields():
    """Every public field is listed, and as writable if it has a setter that accepts something."""
    rows = {row[0].strip("`"): row[-1] for row in _rows("| Field | Description |")}
    fields = {name for name, value in vars(type(davos.config)).items() if isinstance(value, property)}
    # (`bubbles` has no effect in this version)
    assert set(rows) == fields - {"bubbles"}
    writable = {name for name, mark in rows.items() if mark.startswith("✅")}
    assert writable == set(inspect.signature(davos.configure).parameters) - {"bubbles"}


def test_names_exist():
    """Each `davos.<name>` in the README is there, except those that the section on removed fields names."""
    text = re.sub(r"\*\*Removed fields\*\*.*?\n\n", "", README, flags=re.DOTALL)
    names = set(re.findall(r"(?<![\w./-])davos\.((?:config\.|project\.)?[a-z_]+)\b", text))
    assert {"config.auto_rerun", "project.remove", "configure", "noninteractive"} <= names
    for name in names:
        found: object = davos
        for part in name.split("."):
            assert hasattr(found, part), f"davos.{name}"
            found = getattr(found, part)


@pytest.mark.parametrize("statement", ["from . smuggle a", "from .a smuggle b", "from a smuggle *"])
def test_forms_without_a_smuggle_statement(statement):
    """The README's exceptions to "any valid syntax for `import`": left to Python, which raises a `SyntaxError`."""
    assert parse_line(statement) == statement
    compile(statement.replace("smuggle", "import"), "<import>", "exec")
    with pytest.raises(SyntaxError):
        compile(statement, "<smuggle>", "exec")
