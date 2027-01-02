"""Common installer interface, install targets and plans."""

from __future__ import annotations

import contextlib
import csv
import json
import os
import re
import subprocess
import sys
import sysconfig
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from importlib.metadata import Distribution, PackagePath, distributions
from pathlib import Path, PurePath
from typing import TYPE_CHECKING, ClassVar, Literal

from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from davos.core.exceptions import InstallerError
from davos.core.onion import InstallerName
from davos.core.process import run_command

if TYPE_CHECKING:
    from davos.core.installers.sources import Copy

__all__ = [
    "InstallPlan",
    "InstallTarget",
    "Installer",
    "PlannedChange",
    "conda_python_version",
    "dist_files",
    "installed_versions",
    "installer_env",
    "linked_parent_paths",
    "name_and_version",
    "own_site_dirs",
    "records_file",
    "requirements_of",
    "same_path",
    "same_version",
    "unwritable_dir",
    "version_in",
    "versions_in",
    "visible_site_dirs",
]

PARENT_PTH = "_davos_parent.pth"


def installer_env(drop: Iterable[str]) -> dict[str, str]:
    """A copy of `os.environ` without the variables in `drop` (case-insensitive).

    Used for every installer subprocess: location-steering variables (e.g.
    `PIP_TARGET`) must never move an install out of the Project environment.
    """
    dropped = {d.upper() for d in drop}
    return {k: v for k, v in os.environ.items() if k.upper() not in dropped}


def _site_packages(
    prefix: Path, python_version: str | None = None, key: Literal["purelib", "platlib"] = "purelib"
) -> Path:
    """The purelib (or `key`) directory below `prefix`.

    `python_version` (`"X.Y"`) is the environment's Python; by default the
    running interpreter's.
    """
    if "venv" in sysconfig.get_scheme_names():
        scheme = "venv"
    else:
        scheme = "nt" if os.name == "nt" else "posix_prefix"
    base = str(prefix)
    path_vars = {"base": base, "platbase": base}
    if python_version is not None:
        path_vars["py_version_short"] = python_version
        path_vars["py_version_nodot"] = python_version.replace(".", "")
    return Path(sysconfig.get_path(key, scheme=scheme, vars=path_vars))


def same_path(a: str | os.PathLike[str], b: str | os.PathLike[str]) -> bool:
    """Whether `a` and `b` are the same existing file or directory (links, case-insensitive FS)."""
    try:
        return os.path.samefile(a, b)
    except OSError:  # one of them does not exist: it cannot be the other
        return False


def same_version(a: str, b: str) -> bool:
    """Whether versions `a` and `b` are equal (as PEP 440 versions when they are)."""
    try:
        return Version(a) == Version(b)
    except InvalidVersion:
        return a == b


def conda_python_version(prefix: Path) -> str | None:
    """The `X.Y.Z` of the `python` package recorded in `prefix/conda-meta` (`None` if none)."""
    for meta in sorted((prefix / "conda-meta").glob("python-*.json")):
        try:
            document: object = json.loads(meta.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(document, dict) and document.get("name") == "python":
            version = document.get("version")
            if isinstance(version, str) and version:
                return version
    return None


def _python_relative_path(kind: Literal["venv", "conda"], os_name: str) -> PurePath:
    """The interpreter's path below a prefix: conda puts `python.exe` at the root on Windows."""
    if os_name != "nt":
        return PurePath("bin", "python")
    return PurePath("python.exe") if kind == "conda" else PurePath("Scripts", "python.exe")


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
    def from_prefix(
        cls, prefix: Path, kind: Literal["venv", "conda"], python_version: str | None = None
    ) -> InstallTarget:
        """The environment at `prefix`, with its interpreter and site-packages derived.

        `python_version` (`"X.Y"`) is the environment's Python when it is not
        the running interpreter's (it decides the site-packages path).
        """
        python = prefix / _python_relative_path(kind, os.name)
        site_packages = _site_packages(prefix, python_version)
        return cls(python=python, prefix=prefix, site_packages=site_packages, kind=kind)


@dataclass(frozen=True)
class PlannedChange:
    """One package an install would add (`old_version is None`) or change.

    `new_version` is `None` when the installer can only tell after the
    install (e.g. uv for an editable, path or URL requirement).
    """

    name: str
    old_version: str | None
    new_version: str | None

    def __post_init__(self) -> None:
        """Canonicalize `name`."""
        object.__setattr__(self, "name", canonicalize_name(self.name))


@dataclass(frozen=True)
class InstallPlan:
    """The changes an install would make to a target."""

    changes: tuple[PlannedChange, ...]
    #: the distribution a VCS, URL or path requirement asks for, if known
    requested: Copy | None = None
    #: options to install `requested` anew with, after the other changes: the
    #: installer takes another copy of that version for it
    anew: tuple[str, ...] = ()

    @property
    def is_noop(self) -> bool:
        """Whether the install would change nothing."""
        return not self.changes

    def describe(self) -> str:
        """One line per change, e.g. `tabulate 0.8.10 -> 0.9.0`."""
        lines = []
        for c in self.changes:
            old = "(new)" if c.old_version is None else c.old_version
            if c.new_version is None:
                lines.append(f"{c.name} {old} -> (version known after install)")
                continue
            note = " (reinstall)" if c.old_version == c.new_version else ""
            lines.append(f"{c.name} {old} -> {c.new_version}{note}")
        return "\n".join(lines)


def linked_parent_paths(site_packages: Path) -> list[Path]:
    """The existing directories `_davos_parent.pth` in `site_packages` lists."""
    pth = site_packages / PARENT_PTH
    if not pth.is_file():
        return []
    try:
        text = pth.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []  # as site.py: an unreadable .pth adds nothing
    paths = []
    for raw in text.splitlines():
        line = raw.rstrip()
        # site.py skips blank lines, comments and `import ` / `import\t` lines
        if not line.strip() or line.startswith("#") or line.startswith(("import ", "import\t")):
            continue
        # relative entries are relative to the .pth file's directory; like
        # site.py, only existing ones (`os.path.exists` is False, not an
        # error, for a path with a NUL byte)
        path = os.path.join(site_packages, line)
        if os.path.exists(path):
            paths.append(Path(path))
    return paths


def own_site_dirs(target: InstallTarget) -> list[str]:
    """The site-packages directories of `target` itself (purelib and platlib)."""
    if target.kind == "interpreter":
        return list(dict.fromkeys([sysconfig.get_path("purelib"), sysconfig.get_path("platlib")]))
    version = next(
        (m.group(1) for part in target.site_packages.parts
         if (m := re.fullmatch(r"python(\d+\.\d+)t?", part)) is not None),
        None,
    )
    platlib = _site_packages(target.prefix, version, "platlib")
    return list(dict.fromkeys([str(target.site_packages), str(platlib)]))


def visible_site_dirs(target: InstallTarget) -> list[str]:
    """The directories whose packages `target` sees: its own and, for a Project, its parent's."""
    if target.kind == "interpreter":
        return [p for p in sys.path if p]
    return [str(p) for p in (target.site_packages, *linked_parent_paths(target.site_packages))]


def unwritable_dir(target: InstallTarget) -> Path | None:
    """
    A directory an install into `target` writes to, but this process can't (`None` if none).

    Its site-packages directories, the one for console scripts and, in a
    conda environment, `conda-meta`; for one that doesn't exist, the
    nearest directory above it that does. The scripts directory counts
    for every package: pip writes the scripts last, so when that fails
    it leaves a package behind that looks installed.
    """
    if target.kind == "interpreter":
        scripts = sysconfig.get_path("scripts")
    else:
        scripts = str(target.python.parent)
    meta = [str(target.prefix / "conda-meta")] if target.kind == "conda" else []
    for needed in (*own_site_dirs(target), scripts, *meta):
        path = Path(needed)
        existing = next((p for p in (path, *path.parents) if p.exists()), path)
        if not os.access(existing, os.W_OK | os.X_OK):
            return existing
    return None


# what `_metadata()` read: (the file, when it changed, its size) -> that
_read_metadata: dict[tuple[str, int, int], tuple[tuple[str, str] | None, list[str]]] = {}


def _metadata(dist: Distribution) -> tuple[tuple[str, str] | None, list[str]]:
    """
    (`name_and_version()`, `requirements_of()`) of `dist`.

    A `METADATA` file is read again only if it has changed: a smuggle
    needs those of the whole environment, and some more than once.
    """
    folder: object = getattr(dist, "_path", None)  # (a private attribute, so not relied on)
    key = None
    if isinstance(folder, Path):
        with contextlib.suppress(OSError, ValueError):
            file = os.stat(folder / "METADATA")
            key = (str(folder), file.st_mtime_ns, file.st_size)
    if key is not None and key in _read_metadata:
        return _read_metadata[key]
    try:
        metadata = dist.metadata  # (read from the file by each access)
        # (`get`, unlike `[...]`, is the same in every Python version)
        name, version = metadata.get("Name"), metadata.get("Version")
        requires = metadata.get_all("Requires-Dist") or []
    except (OSError, ValueError, KeyError, AttributeError):
        # no metadata file, or one that can't be read or decoded
        return None, []
    if key is None:
        # an `*.egg-info` directory has them in a file of its own
        with contextlib.suppress(OSError, ValueError, KeyError, AttributeError):
            requires = dist.requires or []
    found = (str(name), str(version)) if name and version else None
    result = found, [str(line) for line in requires]
    if key is not None:
        _read_metadata[key] = result
    return result


def requirements_of(dist: Distribution | None) -> list[str]:
    """What `dist` requires, as in its metadata (nothing for `None`, or if that can't be read)."""
    return [] if dist is None else _metadata(dist)[1]


def name_and_version(dist: Distribution) -> tuple[str, str] | None:
    """
    The name and version in the metadata of `dist`, or `None` if it is incomplete.

    An interrupted install can leave a `*.dist-info` directory without
    (all of) its metadata. Python 3.15 raises an error for that, and older
    versions return nothing or warn.
    """
    return _metadata(dist)[0]


def dist_files(dist: Distribution) -> list[PackagePath]:
    """The files `dist` records having installed (none if that can't be read)."""
    try:
        return list(dist.files or ())
    except (OSError, ValueError, csv.Error):
        return []


def records_file(dist: Distribution, file: str) -> bool:
    """Whether `dist` records having installed `file` (relative to its directory, with `/`)."""
    try:
        record = dist.read_text("RECORD") or ""
    except (OSError, ValueError):
        return False
    # (much faster than `dist.files`)
    return record.startswith(f"{file},") or f"\n{file}," in record


def versions_in(paths: Iterable[str]) -> dict[str, str]:
    """Canonical distribution name -> version found in `paths` (first wins)."""
    found: dict[str, str] = {}
    for dist in distributions(path=list(paths)):
        known = name_and_version(dist)
        if known is not None:
            found.setdefault(canonicalize_name(known[0]), known[1])
    return found


def version_in(path: str, canonical: str) -> str | None:
    """`versions_in([path]).get(canonical)`, reading only that distribution if possible."""
    for dist in distributions(name=canonical, path=[path]):
        known = name_and_version(dist)
        if known is not None and canonicalize_name(known[0]) == canonical:
            return known[1]
    return versions_in([path]).get(canonical)


def installed_versions(target: InstallTarget, *, own_only: bool = False) -> dict[str, str]:
    """Canonical distribution name -> version visible in `target` (first path entry wins).

    With `own_only`, only distributions installed in `target`'s own
    site-packages count (not those it sees through `_davos_parent.pth`,
    the user site or other `sys.path` entries).
    """
    return versions_in(own_site_dirs(target) if own_only else visible_site_dirs(target))


class Installer(ABC):
    """A package manager davos can install with."""

    name: ClassVar[InstallerName]
    #: environment variables removed from every subprocess (location-steering
    #: ones and ones that turn installs into no-ops); required, never empty
    drop_env: ClassVar[tuple[str, ...]]

    def __init_subclass__(cls, **kwargs: object) -> None:
        """Refuse a concrete installer (sets `name` or `drop_env`) without a valid `drop_env`."""
        super().__init_subclass__(**kwargs)
        if "name" not in cls.__dict__ and "drop_env" not in cls.__dict__:
            return
        drop = getattr(cls, "drop_env", None)
        if not (
            isinstance(drop, tuple) and drop and all(isinstance(v, str) and v for v in drop)
        ):
            raise TypeError(f"{cls.__name__} must set `drop_env` to a non-empty tuple of str")

    def available(self) -> bool:
        """Whether this installer can run here."""
        return self.unavailable_reason() == ""

    @abstractmethod
    def unavailable_reason(self) -> str:
        """Why `available()` is false (`""` when it is available)."""

    def _require_available(self) -> None:
        """Raise `InstallerError` carrying `unavailable_reason()` unless `available()`."""
        reason = self.unavailable_reason()
        if reason:
            raise InstallerError(returncode=1, cmd=self.name, stderr=reason, show_output=True)

    def _env(self) -> dict[str, str]:
        """The environment every command of this installer runs in."""
        return installer_env(self.drop_env)

    def _run(
        self, cmd: list[str], *, live: bool, set_env: Mapping[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        """Run an installer command with `drop_env` removed; failures raise `InstallerError`.

        `set_env` holds variables set for this command (after `drop_env`
        is removed). Unless the output was shown live, the error message
        ends with the tail of the tool's output, where it states why it
        failed.
        """
        try:
            env = {**self._env(), **(set_env or {})}
            return run_command(cmd, live=live, env=env)
        except subprocess.CalledProcessError as e:
            raise InstallerError.from_error(e, show_output=not live) from e
        except OSError as e:
            raise InstallerError(
                returncode=1,
                cmd=" ".join(cmd),
                stderr=f"could not run {self.name}: {e}",
                show_output=True,
            ) from e

    def _probe_version(
        self,
        cmd: list[str],
        parse: Callable[[str], Version],
        cache: dict[tuple[str, ...], Version],
        *,
        set_env: Mapping[str, str] | None = None,
    ) -> tuple[Version | None, str]:
        """(the tool's version, "") or (None, why not); cached per `cmd`, failures never.

        `set_env` as for `_run()`.
        """
        key = tuple(cmd)
        if key in cache:
            return cache[key], ""
        try:
            env = {**self._env(), **(set_env or {})}
            version = parse(run_command(cmd, live=False, env=env).stdout)
        except (OSError, subprocess.CalledProcessError, ValueError) as e:
            return None, f"`{' '.join(cmd)}` failed: {e}"
        cache[key] = version
        return version, ""

    def _unreadable_output(
        self, cmd: Sequence[str], what: str, version: Version | None, error: Exception
    ) -> InstallerError:
        """The `InstallerError` for output (`what`) of the tool that could not be parsed."""
        return InstallerError(
            returncode=1,
            cmd=" ".join(cmd),
            stderr=f"could not read the {what} of {self.name} {version}: {error!r}",
            show_output=True,
        )

    #: whether the installer is given `pins`: the imported packages the
    #: target sees through `_davos_parent.pth`, for an installer that
    #: doesn't see them itself (so it resolves around them instead of
    #: replacing them). pip sees them; uv, conda and mamba don't (conda
    #: and mamba solve from the target's own conda records, so they are
    #: given the pins that come from the parent's conda records, by their
    #: conda names: `davos.core.installers.conda.conda_parent_pins`).
    takes_pins: ClassVar[bool] = False

    @abstractmethod
    def dry_run(
        self,
        requirements: Sequence[str],
        target: InstallTarget,
        args: Sequence[str],
        *,
        pins: Mapping[str, str] | None = None,
    ) -> InstallPlan:
        """What installing `requirements` into `target` would change (installs nothing).

        `pins` (package -> version, by the name the installer knows the
        package by: a distribution name, or a conda name for conda and
        mamba) must not be resolved to another version; only installers
        with `takes_pins` are given any.
        """

    @abstractmethod
    def install(
        self,
        requirements: Sequence[str],
        target: InstallTarget,
        args: Sequence[str],
        *,
        live: bool,
        pins: Mapping[str, str] | None = None,
    ) -> None:
        """Install `requirements` into `target`; failures raise `InstallerError`.

        `pins` as for `dry_run`.
        """

    def _plan_from_new_versions(
        self, new: Mapping[str, str | None], target: InstallTarget
    ) -> InstallPlan:
        """Turn {name: new version} into a plan, with old versions read from `target`.

        A new version of `None` means it is known only after the install.
        """
        old = installed_versions(target)
        # keep every entry the installer says it will install, even when the
        # version is unchanged (e.g. --force-reinstall)
        changes = [
            PlannedChange(canonicalize_name(name), old.get(canonicalize_name(name)), version)
            for name, version in new.items()
        ]
        return InstallPlan(tuple(sorted(changes, key=lambda c: c.name)))
