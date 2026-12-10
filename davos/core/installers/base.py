"""Common installer interface, install targets and plans."""

from __future__ import annotations

import os
import sys
import sysconfig
from abc import ABC, abstractmethod
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from importlib.metadata import distributions
from pathlib import Path
from typing import ClassVar, Literal

from packaging.utils import canonicalize_name

from davos.core.onion import InstallerName

__all__ = [
    "InstallPlan",
    "InstallTarget",
    "Installer",
    "PlannedChange",
    "installed_versions",
    "installer_env",
]

PARENT_PTH = "_davos_parent.pth"


def installer_env(drop: Iterable[str]) -> dict[str, str]:
    """A copy of `os.environ` without the variables in `drop` (case-insensitive).

    Used for every installer subprocess: location-steering variables (e.g.
    `PIP_TARGET`) must never move an install out of the Project environment.
    """
    dropped = {d.upper() for d in drop}
    return {k: v for k, v in os.environ.items() if k.upper() not in dropped}


def _site_packages(prefix: Path) -> Path:
    if "venv" in sysconfig.get_scheme_names():
        scheme = "venv"
    else:
        scheme = "nt" if os.name == "nt" else "posix_prefix"
    base = str(prefix)
    return Path(sysconfig.get_path("purelib", scheme=scheme, vars={"base": base, "platbase": base}))


@dataclass(frozen=True)
class InstallTarget:
    """The environment an installer installs into."""

    python: Path
    prefix: Path
    site_packages: Path
    kind: Literal["venv", "conda", "interpreter"]

    @classmethod
    def running_interpreter(cls) -> InstallTarget:
        """The interpreter running davos (`conda` kind if it is a conda Python)."""
        prefix = Path(sys.prefix)
        is_conda = (prefix / "conda-meta").exists()
        kind: Literal["conda", "interpreter"] = "conda" if is_conda else "interpreter"
        return cls(
            python=Path(sys.executable),
            prefix=prefix,
            site_packages=Path(sysconfig.get_path("purelib")),
            kind=kind,
        )

    @classmethod
    def from_prefix(cls, prefix: Path, kind: Literal["venv", "conda"]) -> InstallTarget:
        """The environment at `prefix`, with its interpreter and site-packages derived."""
        if os.name == "nt":
            python = prefix / "Scripts" / "python.exe"
        else:
            python = prefix / "bin" / "python"
        return cls(python=python, prefix=prefix, site_packages=_site_packages(prefix), kind=kind)


@dataclass(frozen=True)
class PlannedChange:
    """One package an install would add (`old_version is None`) or change."""

    name: str
    old_version: str | None
    new_version: str

    def __post_init__(self) -> None:
        """Canonicalize `name`."""
        object.__setattr__(self, "name", canonicalize_name(self.name))


@dataclass(frozen=True)
class InstallPlan:
    """The changes an install would make to a target."""

    changes: tuple[PlannedChange, ...]

    @property
    def is_noop(self) -> bool:
        """Whether the install would change nothing."""
        return not self.changes

    def describe(self) -> str:
        """One line per change, e.g. `tabulate 0.8.10 -> 0.9.0`."""
        return "\n".join(
            f"{c.name} {'(new)' if c.old_version is None else c.old_version} -> {c.new_version}"
            for c in self.changes
        )


def _parent_paths(site_packages: Path) -> list[Path]:
    pth = site_packages / PARENT_PTH
    if not pth.is_file():
        return []
    lines = (line.strip() for line in pth.read_text(encoding="utf-8").splitlines())
    return [Path(line) for line in lines if line and not line.startswith(("#", "import"))]


def installed_versions(target: InstallTarget) -> dict[str, str]:
    """Canonical distribution name -> version visible in `target` (first path entry wins)."""
    if target.kind == "interpreter":
        paths = [p for p in sys.path if p]
    else:
        paths = [str(p) for p in (target.site_packages, *_parent_paths(target.site_packages))]
    found: dict[str, str] = {}
    for dist in distributions(path=paths):
        name = dist.metadata["Name"]
        if name:
            found.setdefault(canonicalize_name(name), dist.version)
    return found


class Installer(ABC):
    """A package manager davos can install with."""

    name: ClassVar[InstallerName]

    @abstractmethod
    def available(self) -> bool:
        """Whether this installer can run here."""

    @abstractmethod
    def unavailable_reason(self) -> str:
        """Why `available()` is false (`""` when it is available)."""

    @abstractmethod
    def dry_run(
        self, requirements: Sequence[str], target: InstallTarget, args: Sequence[str]
    ) -> InstallPlan:
        """What installing `requirements` into `target` would change (installs nothing)."""

    @abstractmethod
    def install(
        self, requirements: Sequence[str], target: InstallTarget, args: Sequence[str], *, live: bool
    ) -> None:
        """Install `requirements` into `target`; failures raise `InstallerError`."""

    def _plan_from_new_versions(
        self, new: Mapping[str, str], target: InstallTarget
    ) -> InstallPlan:
        """Turn {name: new version} into a plan, with old versions read from `target`."""
        old = installed_versions(target)
        changes = []
        for name, version in new.items():
            canonical = canonicalize_name(name)
            if old.get(canonical) != version:
                changes.append(PlannedChange(canonical, old.get(canonical), version))
        return InstallPlan(tuple(sorted(changes, key=lambda c: c.name)))
