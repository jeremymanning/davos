"""
What the notebook tests assume is not installed (Task 12; Behavior changes C8).

Some notebook tests need a package, or one version of it, to be missing
from the kernel's environment: they check that it isn't installed before
smuggling it, or they check that the smuggled version landed in a Project
(which happens only if the environment doesn't already satisfy it).
`ASSUMED_ABSENT` lists every such assumption; `test_the_list_is_every_
assumption_the_notebooks_make` keeps it equal to what the notebooks
contain. Hosted Colab ships a large set of packages (its published freeze
is tests/colab/colab-pins.txt), so a refresh of the pins that breaks an
assumption fails here, naming the test to change, instead of only in the
hosted-Colab run.

The notebooks' idioms for these assumptions:
- `assert not is_installed('<requirement>')` or
  `assert not is_installed_include_project('<requirement>')`: no
  installed version satisfies the requirement (a bare name: the package
  is not installed at all);
- `assert ('<name>', '<version>') in <...>installed_packages` (or a
  `<...>_pkgs` list of them) after smuggling `<name>==<version>`: that
  version is not installed in the environment.
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from conftest import kernel_name, kernel_python

HERE = Path(__file__).resolve().parent
TESTS_DIR = HERE.parent


@dataclass(frozen=True)
class Assumption:
    """`dist` (version `version`, or any version if None) is not installed where `notebook`'s `test` runs."""

    dist: str
    version: Optional[str]
    notebook: str
    test: str

    def __str__(self) -> str:
        what = self.dist if self.version is None else f"{self.dist}=={self.version}"
        return f"{self.notebook}::{self.test} assumes {what} is not installed"


ASSUMED_ABSENT = frozenset({
    Assumption("addict", "2.4.0", "test_config.ipynb", "test_suppress_stdout"),
    Assumption("ppca", None, "test_core.ipynb", "test_smuggle_pip_new"),
    Assumption("paramiko", None, "test_core.ipynb", "test_smuggle_from_pip_new"),
    Assumption("tinydb", None, "test_core.ipynb", "test_smuggle_github_ref"),
    Assumption("duecredit", None, "test_core.ipynb", "test_smuggle_github_editable"),
    Assumption("flit_core", None, "test_core.ipynb", "test_smuggle_github_subdirectory"),
    Assumption("tabulate", "0.8.10", "test_core.ipynb", "test_smuggled_version_wins_over_the_environments"),
    Assumption("termcolor", "2.3.0", "test_core.ipynb", "test_smuggled_dependency_wins_over_the_environments"),
    Assumption("nameparser", "1.1.3", "test_project.ipynb", "test_used_project_dirs_persist_shutdown"),
    Assumption("toolz", "1.2.0", "test_project.ipynb", "test_used_project_dirs_persist_shutdown"),
})

_NOT_INSTALLED = re.compile(r"assert\s+not\s+is_installed(?:_include_project)?\(\s*(['\"])([^'\"]+)\1\s*\)")
_IN_A_PROJECT = re.compile(
    r"assert\s+\(\s*(['\"])([\w.-]+)\1\s*,\s*(['\"])([^'\"]+)\3\s*\)\s+in\s+[\w.]*(?:installed_packages|_pkgs)\b"
)
_REQUIREMENT = re.compile(r"([A-Za-z0-9][\w.-]*)(?:==([\w.!+-]+))?")


def normalize(name: str) -> str:
    """PEP 503 normalized distribution name."""
    return re.sub(r"[-_.]+", "-", name).lower()


def scan_notebook(source: str, notebook: str, test: str) -> set[Assumption]:
    """The assumptions the code of `notebook`'s `test` makes (see the module docstring for the idioms)."""
    found = set()
    for match in _NOT_INSTALLED.finditer(source):
        requirement = _REQUIREMENT.fullmatch(match.group(2))
        assert requirement, f"{notebook}::{test}: can't read the requirement {match.group(2)!r}"
        found.add(Assumption(requirement.group(1), requirement.group(2), notebook, test))
    for match in _IN_A_PROJECT.finditer(source):
        found.add(Assumption(match.group(2), match.group(4), notebook, test))
    return found


def scan_notebooks() -> set[Assumption]:
    """The assumptions every test of every tests/test_*.ipynb makes."""
    found = set()
    for path in sorted(TESTS_DIR.glob("test_*.ipynb")):
        for cell in json.loads(path.read_text(encoding="utf-8"))["cells"]:
            source = "".join(cell["source"])
            test = re.search(r"^def (test_\w+)\(", source, re.M)
            if cell["cell_type"] == "code" and test:
                found |= scan_notebook(source, path.name, test.group(1))
    return found


def colab_pins() -> dict[str, str]:
    """Normalized name -> pinned version, from colab-pins.txt (`name==version` lines)."""
    pins = {}
    for line in (HERE / "colab-pins.txt").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            name, _, version = line.partition("==")
            pins[normalize(name)] = version
    return pins


def broken_by_colab(assumptions: frozenset[Assumption] | set[Assumption]) -> list[str]:
    """One message per assumption that colab-pins.txt contradicts."""
    pins = colab_pins()
    return [
        f"{a}, but Colab's published freeze (tests/colab/colab-pins.txt) pins {a.dist}=={pins[normalize(a.dist)]}, "
        f"so hosted Colab ships it: switch that test to a package hosted Colab doesn't ship (keeping what it "
        f"tests) and update ASSUMED_ABSENT in {Path(__file__).name}"
        for a in sorted(assumptions, key=str)
        if normalize(a.dist) in pins and a.version in (None, pins[normalize(a.dist)])
    ]


def test_colab_pins_are_read():
    pins = colab_pins()
    assert len(pins) > 500
    assert pins["ipython"] == "7.34.0"
    assert all(version for version in pins.values())


def test_the_list_is_every_assumption_the_notebooks_make():
    found = scan_notebooks()
    assert found == ASSUMED_ABSENT, (
        f"in the notebooks, not in ASSUMED_ABSENT: {sorted(map(str, found - ASSUMED_ABSENT))}; "
        f"in ASSUMED_ABSENT, not in the notebooks: {sorted(map(str, ASSUMED_ABSENT - found))}"
    )


def test_both_idioms_are_read():
    source = (
        "def test_x():\n"
        "    assert not is_installed_include_project('a-pkg')\n"
        "    assert not is_installed(\"b_pkg==1.0\")\n"
        "    assert ('c', '2.0') in tmp_project.installed_packages, (\n"
        "    assert ('d', '3.0') in named_pkgs, named_pkgs\n"
        "    assert ('e', '4.0') not in davos.project.installed_packages\n"
        "    assert is_installed('f==5')\n"
    )
    assert scan_notebook(source, "nb.ipynb", "test_x") == {
        Assumption("a-pkg", None, "nb.ipynb", "test_x"),
        Assumption("b_pkg", "1.0", "nb.ipynb", "test_x"),
        Assumption("c", "2.0", "nb.ipynb", "test_x"),
        Assumption("d", "3.0", "nb.ipynb", "test_x"),
    }


def test_no_assumption_is_broken_by_colab():
    problems = broken_by_colab(ASSUMED_ABSENT)
    assert not problems, "\n".join(problems)


def test_broken_assumptions_would_be_reported():
    old = {
        # before C8: hosted Colab ships both
        Assumption("tabulate", "0.9.0", "test_config.ipynb", "test_suppress_stdout"),
        Assumption("flatbuffers", None, "test_core.ipynb", "test_smuggle_github_subdirectory"),
        # a version-level assumption holds while Colab pins another version (toolz 0.12.1)
        Assumption("toolz", "1.2.0", "test_project.ipynb", "test_used_project_dirs_persist_shutdown"),
        Assumption("toolz", "0.12.1", "x.ipynb", "test_y"),
    }
    problems = broken_by_colab(old)
    assert len(problems) == 3, problems
    assert problems[0].startswith(
        "test_config.ipynb::test_suppress_stdout assumes tabulate==0.9.0 is not installed, but Colab's published "
        "freeze (tests/colab/colab-pins.txt) pins tabulate==0.9.0"
    )
    assert problems[1].startswith("test_core.ipynb::test_smuggle_github_subdirectory assumes flatbuffers is not")
    assert problems[2].startswith("x.ipynb::test_y assumes toolz==0.12.1 is not installed")


_INSTALLED_VERSIONS = (
    "import json, sys\nfrom importlib import metadata\nversions = {}\n"
    "for dist in sys.argv[1:]:\n"
    "    try:\n        versions[dist] = metadata.version(dist)\n"
    "    except metadata.PackageNotFoundError:\n        versions[dist] = None\n"
    "print(json.dumps(versions))\n"
)


def test_no_assumption_is_broken_where_the_notebooks_run():
    # the interpreter of the kernel the notebooks run in (tests/conftest.py):
    # the dev environment's locally, the Colab-like one in the colab-like job
    python = kernel_python(kernel_name())
    dists = sorted({a.dist for a in ASSUMED_ABSENT})
    out = subprocess.run([python, "-c", _INSTALLED_VERSIONS, *dists], check=True, capture_output=True, text=True)
    installed = json.loads(out.stdout)
    broken = [
        f"{a}, but {python} has {a.dist} {installed[a.dist]}"
        for a in sorted(ASSUMED_ABSENT, key=str)
        if installed[a.dist] is not None and a.version in (None, installed[a.dist])
    ]
    assert not broken, "\n".join(broken)

