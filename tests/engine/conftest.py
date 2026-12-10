"""Shared fixtures for the engine tests."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest

from davos.core.installers.base import InstallTarget

from .helpers import REPO, installer_command

if TYPE_CHECKING:
    from davos.core.project import ConcreteProject

RunScript = Callable[..., "subprocess.CompletedProcess[str]"]

# conda can't create an environment at a path over 255 bytes (PaddingError).
# On macOS the default temp root ($TMPDIR, /var/folders/<..>/T) is ~50
# characters, and a script Project's environment path holds the test's tmp
# path twice (in DAVOS_HOME and in the script's own path), which exceeds it.
# A shorter root (pytest still makes its private per-user, numbered dirs in
# it) keeps conda Projects of `run_script` scripts at a realistic length.
if sys.platform == "darwin" and not os.environ.get("PYTEST_DEBUG_TEMPROOT"):
    os.environ["PYTEST_DEBUG_TEMPROOT"] = "/tmp"


@pytest.fixture(scope="session")
def plain_venv(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A venv with davos installed (non-editable) and no pip, no IPython."""
    venv = tmp_path_factory.mktemp("plain-venv") / "venv"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True)
    bindir = "Scripts" if os.name == "nt" else "bin"
    python = venv / bindir / ("python.exe" if os.name == "nt" else "python")
    subprocess.run(
        [sys.executable, "-m", "pip", "--python", str(python), "install", str(REPO)],
        check=True,
        capture_output=True,
        text=True,
    )
    return python


@pytest.fixture
def scratch_venv(tmp_path: Path) -> Path:
    """A throwaway venv WITH pip and davos (non-editable); it may receive installs."""
    venv = tmp_path / "scratch-venv"
    subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True)
    bindir = "Scripts" if os.name == "nt" else "bin"
    python = venv / bindir / ("python.exe" if os.name == "nt" else "python")
    subprocess.run(
        [str(python), "-m", "pip", "install", "--disable-pip-version-check", str(REPO)],
        check=True,
        capture_output=True,
        text=True,
    )
    return python


@pytest.fixture
def run_script(tmp_path: Path) -> RunScript:
    """Run source in `<tmp_path>/script.py` with `DAVOS_HOME=<tmp_path>/davos-home` (in `cwd`, if given)."""

    def _run(
        code: str,
        *,
        python: Path | str = sys.executable,
        env: Mapping[str, str] | None = None,
        stdin: int | None = subprocess.DEVNULL,
        timeout: float = 600,
        cwd: Path | None = None,
    ) -> subprocess.CompletedProcess[str]:
        script = tmp_path / "script.py"
        script.write_text(code)
        full_env = {**os.environ, "DAVOS_HOME": str(tmp_path / "davos-home"), **(env or {})}
        return subprocess.run(
            [str(python), str(script)],
            capture_output=True,
            text=True,
            env=full_env,
            stdin=stdin,
            timeout=timeout,
            check=False,
            cwd=cwd,
        )

    return _run


@pytest.fixture(scope="session")
def ipython_venv(tmp_path_factory: pytest.TempPathFactory) -> Callable[[str], Path]:
    """Factory: a venv with davos plus `spec` (e.g. ``"IPython>=9,<10"``), cached per spec."""
    cache: dict[str, Path] = {}

    def _make(spec: str) -> Path:
        if spec in cache:
            return cache[spec]
        uv = shutil.which("uv")
        if uv is None:
            pytest.skip("uv is not installed: the per-IPython-version venvs cannot be built")
        venv = tmp_path_factory.mktemp("ipython-venv") / "venv"
        subprocess.run([uv, "venv", "--quiet", "--python", sys.executable, str(venv)], check=True)
        bindir = "Scripts" if os.name == "nt" else "bin"
        python = venv / bindir / ("python.exe" if os.name == "nt" else "python")
        subprocess.run(
            [uv, "pip", "install", "--quiet", "--python", str(python), str(REPO), spec],
            check=True,
            capture_output=True,
            text=True,
        )
        cache[spec] = python
        return python

    return _make


_LONG_OPTION_RE = re.compile(r"\s*(-{1,2}[A-Za-z0-9][\w-]*)(?:\{false\})?\s*,?")


@pytest.fixture
def real_help_options() -> Callable[[str], set[str]]:
    """Factory: the `--long` options in the real `<tool> install --help`."""

    def _options(tool: str) -> set[str]:
        cmd = installer_command(tool, "install", "--help")
        if cmd is None:
            pytest.skip(f"{tool} is not installed: its onion parser cannot be compared with the real tool")
        out = subprocess.run(cmd, capture_output=True, text=True, check=True).stdout
        found: set[str] = set()
        for line in out.splitlines():
            if not line.strip().startswith("-") or len(line) - len(line.lstrip()) > 10:
                continue
            pos = 0
            while (m := _LONG_OPTION_RE.match(line, pos)) is not None:
                if m.group(1).startswith("--"):
                    found.add(m.group(1))
                pos = m.end()
        return found

    return _options


@pytest.fixture
def venv_target(tmp_path: Path) -> InstallTarget:
    """A fresh `--without-pip` venv as an install target."""
    venv = tmp_path / "target-venv"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True)
    return InstallTarget.from_prefix(venv, "venv")


@pytest.fixture(scope="session")
def uv_exe() -> Path:
    """The uv executable davos would use (skips if there is none)."""
    from davos.core.installers.uv import find_uv

    exe = find_uv()
    if exe is None:
        pytest.skip("uv is not installed: the uv installer tests cannot run")
    return exe


@pytest.fixture(scope="session")
def conda_exe() -> Path:
    """The conda executable davos would use (skips if there is none)."""
    from davos.core.installers.conda import find_conda

    exe = find_conda("conda")
    if exe is None:
        pytest.skip("conda is not installed: the conda installer tests cannot run")
    return exe


@pytest.fixture(scope="session")
def mamba_exe() -> Path:
    """The mamba executable davos would use (skips if there is none)."""
    from davos.core.installers.conda import find_conda

    exe = find_conda("mamba")
    if exe is None:
        pytest.skip("mamba is not installed: the mamba installer tests cannot run")
    return exe


@pytest.fixture(scope="session")
def conda_target(
    tmp_path_factory: pytest.TempPathFactory, request: pytest.FixtureRequest
) -> Callable[..., InstallTarget]:
    """Factory `(flavor, name="main")`: a real conda-forge environment with Python 3.11, cached per key.

    Tests that install into the environment must pass their own `name`.
    """
    cache: dict[tuple[str, str], InstallTarget] = {}

    def _make(flavor: str, name: str = "main") -> InstallTarget:
        key = (flavor, name)
        if key not in cache:
            exe = request.getfixturevalue("conda_exe" if flavor == "conda" else "mamba_exe")
            prefix = tmp_path_factory.mktemp(f"cenv-{flavor}") / name
            subprocess.run(
                [
                    str(exe),
                    "create",
                    "--prefix",
                    str(prefix),
                    "--yes",
                    "--quiet",
                    "--override-channels",
                    "--channel",
                    "conda-forge",
                    "python=3.11",
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            cache[key] = InstallTarget.from_prefix(prefix, "conda", python_version="3.11")
        return cache[key]

    return _make


@pytest.fixture
def fresh_project() -> Iterator[ConcreteProject]:
    """A new, uniquely named Project in the session `DAVOS_HOME`; deactivated and removed afterwards."""
    from davos.core.project import ConcreteProject, Project

    project = Project(f"m1-{uuid4().hex}")
    assert isinstance(project, ConcreteProject)
    try:
        yield project
    finally:
        project.deactivate()
        if project.project_dir.exists():
            project.remove(yes=True)
