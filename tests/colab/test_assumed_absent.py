"""
Packages the notebook tests assume are not installed (Task 12; Behavior changes C8).

Each package in `ASSUMED_ABSENT` is smuggled by a notebook test that
needs it to be absent from the kernel's environment (it checks that the
package isn't installed first, or that the install lands in a Project).
Hosted Colab ships a large set of packages (its published freeze is
tests/colab/colab-pins.txt), so a refresh of the pins that adds one of
these packages fails here, with the test to change, instead of only in
the hosted-Colab run. This is the one list of them.
"""

from __future__ import annotations

import json
import re
from importlib import metadata
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
TESTS_DIR = HERE.parent

#: distribution name -> (import name, notebook, test) of the notebook test that assumes it absent
ASSUMED_ABSENT = {
    "addict": ("addict", "test_config.ipynb", "test_suppress_stdout"),
    "tinydb": ("tinydb", "test_core.ipynb", "test_smuggle_github_ref"),
    "flit-core": ("flit_core", "test_core.ipynb", "test_smuggle_github_subdirectory"),
    "nameparser": ("nameparser", "test_project.ipynb", "test_used_project_dirs_persist_shutdown"),
}


def normalize(name: str) -> str:
    """PEP 503 normalized distribution name."""
    return re.sub(r"[-_.]+", "-", name).lower()


def colab_pins() -> dict[str, str]:
    """Normalized name -> the line that pins it in colab-pins.txt (`name==version`)."""
    pins = {}
    for line in (HERE / "colab-pins.txt").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name = re.split(r"[=<>!~;@\[ ]", line, maxsplit=1)[0]
        pins[normalize(name)] = line
    return pins


def pinned_by_colab(packages: dict[str, tuple[str, str, str]]) -> list[str]:
    """One message per package in `packages` that colab-pins.txt pins."""
    pins = colab_pins()
    return [
        f"{pins[normalize(dist)]!r} is in Colab's published freeze (tests/colab/colab-pins.txt), so hosted Colab "
        f"ships {dist}; {notebook}::{test} assumes {dist} is absent: switch that test to a package hosted Colab "
        f"doesn't ship (keeping what it tests) and update ASSUMED_ABSENT in {Path(__file__).name}"
        for dist, (_, notebook, test) in packages.items()
        if normalize(dist) in pins
    ]


def test_colab_pins_are_read():
    pins = colab_pins()
    assert len(pins) > 500
    assert pins["ipython"] == "ipython==7.34.0"
    assert pins["numpy"].startswith("numpy==")


def test_no_assumed_absent_package_is_shipped_by_colab():
    problems = pinned_by_colab(ASSUMED_ABSENT)
    assert not problems, "\n".join(problems)


def test_the_packages_hosted_colab_ships_would_be_reported():
    # the two packages the tests used before (C8): hosted Colab ships both
    old = {
        "tabulate": ("tabulate", "test_config.ipynb", "test_suppress_stdout"),
        "flatbuffers": ("flatbuffers", "test_core.ipynb", "test_smuggle_github_subdirectory"),
    }
    problems = pinned_by_colab(old)
    assert len(problems) == 2
    assert problems[0].startswith("'tabulate==0.9.0' is in Colab's published freeze")
    assert "test_config.ipynb::test_suppress_stdout assumes tabulate is absent" in problems[0]


@pytest.mark.parametrize("dist", sorted(ASSUMED_ABSENT))
def test_the_notebook_test_smuggles_the_package(dist):
    import_name, notebook, test = ASSUMED_ABSENT[dist]
    cells = json.loads((TESTS_DIR / notebook).read_text(encoding="utf-8"))["cells"]
    (source,) = ["".join(c["source"]) for c in cells if c["cell_type"] == "code" and f"def {test}(" in "".join(c["source"])]
    assert re.search(rf"smuggle {import_name}\b.*# pip: .*{import_name.replace('_', '[-_]')}", source), source


@pytest.mark.parametrize("dist", sorted(ASSUMED_ABSENT))
def test_the_package_is_not_installed_in_this_environment(dist):
    # this interpreter runs the notebooks' kernel locally and in the
    # colab-like CI job
    with pytest.raises(metadata.PackageNotFoundError):
        metadata.distribution(dist)
