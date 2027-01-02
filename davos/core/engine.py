"""
The smuggle pipeline shared by every front-end.

`smuggle()` resolves a request against what is installed, asks the
installer for a dry-run plan, refuses plans that would change an
already-imported package, installs into the active Project (never
anywhere else; with Projects off, only after consent), checks that the
planned packages landed there, loads the module through the pluggable
loader (`davos.core.loaders`), and checks that it came from there
(`davos.core.loadcheck`).
"""

# pylint: disable=too-many-lines
# (the steps of a smuggle together exceed pylint's 1000-line default)

from __future__ import annotations

import contextlib
import functools
import importlib.metadata
import importlib.util
import inspect
import json
import os
import re
import site
import subprocess
import sys
import warnings
from collections.abc import Container, Iterable, Iterator
from dataclasses import replace
from importlib.metadata import Distribution, distributions
from pathlib import Path
from types import ModuleType

from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from davos.core import consent, restart
from davos.core.children import without_project
from davos.core.exceptions import (
    ImportedPackageConflictError,
    InstallerError,
    InstallerFallbackWarning,
    InstallerUnavailableError,
    OnionArgumentError,
    ProjectEnvironmentError,
    SmugglerError,
    TheNightIsDarkAndFullOfErrors,
    UnsafeTargetError,
)
from davos.core.installers import FALLBACKS, get_installer
from davos.core.installers.base import (
    InstallPlan,
    Installer,
    InstallTarget,
    PlannedChange,
    dist_files,
    installed_versions,
    name_and_version,
    own_site_dirs,
    records_file,
    same_version,
    unwritable_dir,
    version_in,
    versions_in,
    visible_site_dirs,
)
from davos.core.installers.conda import conda_parent_pins, record_python_dists
from davos.core.installers.sources import (
    Copy,
    DirectRequest,
    Source,
    checkout_commit,
    find_copy,
    names_commit,
    parse_direct,
    same_source,
    source_of,
)
from davos.core.installers.specs import conda_to_pep440
from davos.core.installers.uv import UvInstaller
from davos.core.loadcheck import (
    Misload,
    OtherCheckout,
    find_misload,
    find_other_checkout,
    gone_file,
    required_dists,
    requirements_met,
)
from davos.core.loaders import get_loader
from davos.core.namespaces import finder_first, is_shared_init, owners
from davos.core.onion import InstallerName, Onion, SmuggleRequest

__all__ = [
    "current_target",
    "dist_modules",
    "find_conflicts",
    "imported_at_startup",
    "installed_view",
    "is_satisfied",
    "loaded_version",
    "record_startup_modules",
    "select_installer",
    "smuggle",
]

# options that make an installer act even if the requirement is satisfied
_FORCE_OPTIONS = ("force_reinstall", "ignore_installed", "upgrade", "reinstall")
# options naming packages to reinstall/upgrade even if satisfied
_FORCE_PACKAGE_OPTIONS = ("reinstall_package", "upgrade_package")
_CONDA_INSTALLERS: tuple[InstallerName, ...] = ("conda", "mamba")

# (from, to) pairs already warned about in this process
_warned_fallbacks: set[tuple[InstallerName, InstallerName]] = set()

# modules a smuggle imported from the wrong version (`_check_loaded()`):
# the distribution they should come from, its version, and the error message
_misloaded: dict[str, tuple[str, str, str]] = {}
# (an onion's cache key, a Project's environment): resolved in this process
_resolved: set[tuple[str, str]] = set()
# what `_check_loaded()` found to be right: (name, and those two) -> the
# modules on the way to `name`
_checked: dict[tuple[str, str, str], tuple[int, ...]] = {}
# the dependencies `_check_dependencies()` has warned about
_warned_dependencies: set[str] = set()
# the checkout of an editable VCS install -> the commit its modules are
# imported from
_checkouts: dict[str, str] = {}
# a URL or path requirement without the distribution's name -> that name
_url_names: dict[str, str] = {}

# the modules imported by the time `import davos` finished (by davos itself,
# IPython, the kernel, or code that ran before): see `record_startup_modules`
_startup_modules: frozenset[str] = frozenset()


def record_startup_modules() -> None:
    """Remember which modules are imported now (called once, at the end of `import davos`)."""
    global _startup_modules  # pylint: disable=global-statement
    _startup_modules = frozenset(sys.modules)


# ----------------------------------------------------------------------
# where installs go, and what is there
# ----------------------------------------------------------------------
def current_target(*, create: bool) -> InstallTarget | None:
    """
    The environment smuggled packages are installed into.

    With a Project active: its environment, created first if `create`;
    otherwise its environment if it exists and is usable, else `None`.
    With Projects off: the running interpreter.
    """
    from davos import config

    project = config.project
    if project is None:
        return InstallTarget.running_interpreter()
    if create:
        return project.ensure_env()
    if not project.env_exists():
        return None
    try:
        return project.ensure_env()
    except ProjectEnvironmentError:
        # e.g. created by another Python minor version: its packages are
        # not used (activate() warned), so it is not part of the view
        return None


def installed_view() -> dict[str, str]:
    """
    Distributions visible to the active Project (or the running
    interpreter, with Projects off), by canonical name.

    Before the Project's environment exists, that is the running
    interpreter's site-packages (what the environment will see through
    its `_davos_parent.pth`).
    """
    return versions_in(_view_dirs(current_target(create=False)))


def _view_dirs(target: InstallTarget | None) -> list[str]:
    """The directories `installed_view()` reads, with `target` from `current_target()`."""
    if target is not None:
        return visible_site_dirs(target)
    dirs = list(site.getsitepackages())
    if site.ENABLE_USER_SITE:
        dirs.append(site.getusersitepackages())
    return dirs


# ----------------------------------------------------------------------
# what is imported
# ----------------------------------------------------------------------
def _modules_by_dist() -> dict[str, set[str]]:
    """
    Canonical distribution name -> its top-level import names (on `sys.path`).

    As `importlib.metadata.packages_distributions()`, which fails if the
    metadata of any distribution is incomplete.
    """
    found: dict[str, set[str]] = {}
    for dist in distributions():
        known = name_and_version(dist)
        if known is not None:
            names = _top_level_names(dist)
            if names:
                found.setdefault(canonicalize_name(known[0]), set()).update(names)
    return found


def _top_level_names(dist: Distribution) -> set[str]:
    """The top-level import names of `dist`, from its `top_level.txt` or else its files."""
    try:
        declared = (dist.read_text("top_level.txt") or "").split()
    except (OSError, ValueError):
        declared = []
    names = declared or [
        file.parts[0] if len(file.parts) > 1 else inspect.getmodulename(str(file)) or str(file)
        for file in dist_files(dist)
    ]
    found = {name for name in names if "." not in name}
    return found - _startup_hooks(dist, found)


def _startup_hooks(dist: Distribution, names: Iterable[str]) -> set[str]:
    """
    Those of `names` that exist only for a `.pth` file of `dist`, which imports them.

    Python runs the `import` lines of `.pth` files when it starts. A
    private module that one of `dist`'s own imports (setuptools'
    `_distutils_hack`, in every interpreter that has setuptools) says
    nothing about whether `dist` is imported. One that isn't private is
    the package itself (coverage's file imports `coverage`).
    """
    private = {name for name in names if name.startswith("_")}
    if not private:
        return set()
    hooks: set[str] = set()
    try:
        has_record = bool(dist.read_text("RECORD"))
        for pth in Path(str(dist.locate_file(""))).glob("*.pth"):
            text = pth.read_text(encoding="utf-8", errors="replace")
            code = "\n".join(
                line for line in text.splitlines() if line.startswith(("import ", "import\t"))
            )
            imported = private.intersection(re.findall(r"\w+", code))
            if imported and (not has_record or records_file(dist, pth.name)):
                hooks |= imported
    except (OSError, ValueError):
        pass  # (then they count, as any other module)
    return hooks


def dist_modules(dist: str) -> tuple[str, ...]:
    """The top-level import names of distribution `dist`."""
    canonical = canonicalize_name(dist)
    return _dist_modules(canonical, _modules_of(canonical))


def _modules_of(canonical: str) -> dict[str, set[str]]:
    """
    `_modules_by_dist()`, but complete only for distribution `canonical`.

    Only that distribution's files are read, not those of every one on
    `sys.path` (a second or more in a large environment), unless it
    can't be found by its directory's name.
    """
    names: set[str] = set()
    found = False
    for dist in distributions(name=canonical):
        found = True
        names |= _top_level_names(dist)
    return {canonical: names} if found else _modules_by_dist()


def _dist_modules(canonical: str, by_dist: dict[str, set[str]]) -> tuple[str, ...]:
    names = set(by_dist.get(canonical, ()))
    names.add(canonical.replace("-", "_"))
    return tuple(sorted(names))


def _module_names(dist: Distribution, top: str) -> set[str] | None:
    """
    The dotted names of the modules below (and of) the top-level package `top` in `dist`'s files.

    `None` if `dist` records no modules at all. Left out are packages
    whose `__init__` file only declares a namespace: other distributions
    have that file too, so it is not one of `dist`'s modules.
    """
    names = None
    for file in dist_files(dist):
        module = inspect.getmodulename(file.name)
        if module is None:
            continue
        names = names or set()
        package = module == "__init__"
        parts = file.parts[:-1] if package else (*file.parts[:-1], module)
        if not parts or parts[0] != top:
            continue
        if not (package and is_shared_init(str(dist.locate_file(file)))):
            names.add(".".join(parts))
    return names


def _any_module_in(
    canonical: str, by_dist: dict[str, set[str]], modules: Container[str]
) -> bool:
    """Whether `modules` (names) has a module of `canonical`, in any version on `sys.path`."""
    for top in _dist_modules(canonical, by_dist):
        if top not in modules:
            continue
        installed = [_module_names(dist, top) for dist in distributions(name=canonical)]
        known = [names for names in installed if names is not None]
        # (without a list of its files, all that is known is `top`)
        if not known or any(name in modules for names in known for name in names):
            return True
    return False


def _import_roots(module: ModuleType) -> tuple[bool, tuple[Path, ...]]:
    """
    (whether `module` is a namespace package, the `sys.path` directories
    the imported top-level module was loaded from).

    More than one only for a package with parts in several directories.
    """
    file: str | None = getattr(module, "__file__", None)
    namespace = file is None or is_shared_init(file)
    roots = []
    if file is not None:
        path = Path(file)
        # a package's `__init__` lives one level further down
        roots.append(path.parent.parent if path.name.startswith("__init__.") else path.parent)
    roots += [Path(entry).parent for entry in getattr(module, "__path__", ())]
    return namespace, tuple(dict.fromkeys(roots))


def _has_loaded_module(canonical: str, root: str, top: str) -> bool | None:
    """
    Whether a module of `top` that `canonical` installed in `root` is imported from there.

    `None` if the modules of `canonical` are not known.
    """
    known = None
    file = getattr(sys.modules[top], "__file__", None)
    own_file = None  # of `top`, if that is a package or module of its own
    if isinstance(file, str) and not is_shared_init(file):
        with contextlib.suppress(ValueError):
            own_file = Path(file).relative_to(root).as_posix()
    for dist in distributions(name=canonical, path=[root]):
        if own_file is not None and records_file(dist, own_file):
            return True
        names = _module_names(dist, top)
        if names is None:
            continue
        known = False
        for name in names:
            module = sys.modules.get(name)
            if module is None:
                continue
            file = getattr(module, "__file__", None)
            # (an object that replaced its module may have no `__file__`)
            if not isinstance(file, str) or file.startswith(os.path.join(root, "")):
                return True
    return known


def _loaded_version(
    canonical: str, by_dist: dict[str, set[str]], by_root: dict[str, dict[str, str]] | None = None
) -> tuple[bool, str | None]:
    """
    (whether a module of `canonical` is imported, the version it was loaded at).

    See `_loaded_copy()`.
    """
    return _loaded_copy(canonical, by_dist, by_root)[:2]


def _loaded_copy(
    canonical: str, by_dist: dict[str, set[str]], by_root: dict[str, dict[str, str]] | None = None
) -> tuple[bool, str | None, str | None]:
    """
    Whether a module of `canonical` is imported, the version it was loaded at, and from where.

    The last is the directory (as on `sys.path`) that has that version.

    What counts is a module that `canonical` itself installed: that
    another part of a package it shares is imported (`google`) changes
    nothing for it.

    `by_root` holds what is installed in each directory read so far
    (`versions_in()`), and gets the ones read here: a caller asking about
    many distributions passes the same dict, so each directory is read
    once. It must not be kept until after an install. Without it, only
    `canonical` is looked up.
    """
    imported = False
    for name in _dist_modules(canonical, by_dist):
        module = sys.modules.get(name)
        if module is None:
            continue
        shared, roots = _import_roots(module)
        for root in map(str, roots):
            if by_root is None:
                version = version_in(root, canonical)
            else:
                if root not in by_root:
                    by_root[root] = versions_in([root])
                version = by_root[root].get(canonical)
            if version is None:
                continue
            if _has_loaded_module(canonical, root, name) is not False:
                return True, version, root
            # it is there, and only other parts of the package are imported
            shared = True
        imported = imported or not shared
    return imported, None, None


def _imported_at_startup(canonical: str, by_dist: dict[str, set[str]]) -> bool:
    """Whether a module of `canonical` was imported when `import davos` finished."""
    return _any_module_in(canonical, by_dist, _startup_modules)


def imported_at_startup(dist: str) -> bool:
    """
    Whether a module of distribution `dist` was imported by the time
    `import davos` finished (by davos itself, IPython, the kernel, or
    code that ran before): restarting the interpreter imports it again,
    so a restart can't resolve a conflict with it.
    """
    canonical = canonicalize_name(dist)
    return _imported_at_startup(canonical, _modules_of(canonical))


def loaded_version(dist: str) -> str | None:
    """
    The version of `dist` that is imported: the version installed in the
    `sys.path` directory its modules were loaded from (`None` if
    no module of `dist` is imported, or its version can't be found).
    """
    canonical = canonicalize_name(dist)
    return _loaded_version(canonical, _modules_of(canonical))[1]


def find_conflicts(plan: InstallPlan) -> tuple[PlannedChange, ...]:
    """
    The planned changes that would replace an imported package.

    Each is returned as `PlannedChange(name, <loaded version>, <new
    version>)`. Installing the version that is already loaded (e.g. a
    reinstall of a dependency the parent environment has) is not a
    conflict; a new version known only after the install is (it can't
    be shown to leave the imported package unchanged). For what a VCS,
    URL or path requirement asks for, see `_requested_conflict()`.
    """
    by_dist = _modules_by_dist()
    by_root: dict[str, dict[str, str]] = {}
    conflicts = []
    requested = plan.requested
    for change in plan.changes:
        if requested is not None and change.name == requested.name:
            continue
        imported, loaded = _loaded_version(change.name, by_dist, by_root)
        if imported and (
            loaded is None
            or change.new_version is None
            or not same_version(loaded, change.new_version)
        ):
            conflicts.append(PlannedChange(change.name, loaded, change.new_version))
    other = _requested_conflict(plan)
    return tuple(conflicts) if other is None else (other, *conflicts)


def _requested_conflict(plan: InstallPlan) -> PlannedChange | None:
    """
    The conflict if another copy than `plan.requested` is imported.

    Its version can be the same. Then both are said with where they are
    from: `PlannedChange(name, "1.0 (git commit 1a2b3c4d)", "1.0 (git
    commit 5e6f7a8b)")`.
    """
    wanted = plan.requested
    if wanted is None:
        return None
    by_dist = _modules_by_dist()
    imported, loaded, root = _loaded_copy(wanted.name, by_dist)
    planned = any(change.name == wanted.name for change in plan.changes)
    if not imported or (loaded is None and not planned):
        return None
    from_checkout = _checkouts.get(wanted.source.path or "", wanted.source.commit)
    source = None
    if root is not None:
        dist = next(iter(distributions(name=wanted.name, path=[root])), None)
        source = source_of(dist) if dist is not None else None
    else:
        # an editable install whose directory has no metadata
        for dist in distributions(name=wanted.name):
            found, known = source_of(dist), name_and_version(dist)
            if found is not None and found.editable and _runs_from(found, wanted.name, by_dist):
                source, loaded = found, known[1] if known is not None else None
                break
    if wanted.source.is_dir and _runs_from(wanted.source, wanted.name, by_dist):
        source = replace(wanted.source, commit=from_checkout)
    same = source is not None and same_source(source, wanted.source) and (
        source.commit == wanted.source.commit
    )
    if loaded is not None and wanted.version is not None and (
        not same_version(loaded, wanted.version)
    ):
        # (an editable install whose version was changed since, too)
        return PlannedChange(wanted.name, loaded, wanted.version) if planned or not same else None
    if same or (wanted.source.editable and _is_beside(wanted.name, root, by_dist)):
        # (`find_other_checkout()` finds the second case after the import)
        return None
    label = source.label if source is not None else root
    old = loaded if label is None else f"{loaded or '(unknown version)'} ({label})"
    if wanted.version is None:
        new = f"the version of {wanted.source.label}"
    else:
        new = f"{wanted.version} ({wanted.source.label})"
    return PlannedChange(wanted.name, old, new)


def _is_beside(canonical: str, root: str | None, by_dist: dict[str, set[str]]) -> bool:
    """Whether the imported copy of `canonical`, found in `root`, is beside the active Project."""
    target = current_target(create=False)
    own = own_site_dirs(target) if target is not None else []
    beside = [folder for folder in _view_dirs(target) if folder not in own]
    if root is not None and os.path.realpath(root) in map(os.path.realpath, beside):
        return True
    sources = (source_of(dist) for dist in distributions(name=canonical, path=beside))
    return any(
        source is not None and source.editable and _runs_from(source, canonical, by_dist)
        for source in sources
    )


def _runs_from(source: Source, canonical: str, by_dist: dict[str, set[str]]) -> bool:
    """Whether the imported modules of `canonical` are in the directory `source` itself."""
    if source.path is None:
        return False
    for name in _dist_modules(canonical, by_dist):
        module = sys.modules.get(name)
        for root in _import_roots(module)[1] if module is not None else ():
            inside = os.path.relpath(os.path.realpath(root), source.path)
            # (a virtual environment in that directory has copies of its own)
            if not {os.pardir, "site-packages"}.intersection(Path(inside).parts):
                return True
    return False


@functools.cache
def _davos_dependencies() -> frozenset[str]:
    """The distributions davos itself requires (canonical names; imported by `import davos`)."""
    try:
        requires = importlib.metadata.requires("davos") or []
    except importlib.metadata.PackageNotFoundError:
        return frozenset()
    found = set()
    for text in requires:
        try:
            req = Requirement(text)
        except InvalidRequirement:
            continue
        if req.marker is None or req.marker.evaluate({"extra": ""}):
            found.add(canonicalize_name(req.name))
    return frozenset(found)


# run by `_colab_kernel_modules()` in a fresh interpreter
_COLAB_KERNEL_MODULES_CODE = (
    "import json, sys\nimport google.colab._kernel\nprint(json.dumps(sorted(sys.modules)))\n"
)
# seconds `_colab_kernel_modules()` waits for that interpreter
_COLAB_KERNEL_MODULES_TIMEOUT = 60.0


@functools.cache
def _colab_kernel_modules() -> frozenset[str]:
    """
    The modules Colab's kernel imports when it starts, before any cell
    runs (and again after every restart), e.g. numpy: those importing its
    kernel class (`google.colab._kernel`) imports, found once in a fresh
    interpreter (`-P`: without the working directory on `sys.path`).
    Empty if that fails, so nothing is then said about Colab's startup.
    """
    try:
        result = subprocess.run(
            [sys.executable, "-P", "-c", _COLAB_KERNEL_MODULES_CODE],
            capture_output=True, text=True, check=True, timeout=_COLAB_KERNEL_MODULES_TIMEOUT,
            env=without_project(os.environ),
        )
        document: object = json.loads(result.stdout.strip().splitlines()[-1])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return frozenset()
    if not isinstance(document, list):
        return frozenset()
    names: list[object] = document
    return frozenset(name for name in names if isinstance(name, str))


def _imported_by_colab_kernel(canonical: str, by_dist: dict[str, set[str]]) -> bool:
    """Whether davos runs in Colab, whose kernel imports a module of `canonical` when it starts."""
    from davos import config

    if config.environment != "Colaboratory":
        return False
    return _any_module_in(canonical, by_dist, _colab_kernel_modules())


def _is_from(name: str, canonical: str, by_dist: dict[str, set[str]]) -> bool:
    """Whether the smuggled `name` is (in) a module of `canonical`."""
    parts = name.split(".")
    return _any_module_in(
        canonical, by_dist, {".".join(parts[:end]) for end in range(1, len(parts) + 1)}
    )


def _conflict_error(
    name: str, conflicts: tuple[PlannedChange, ...], requested: str | None = None
) -> ImportedPackageConflictError:
    """
    The error for smuggling `name` when that would change imported packages.

    `requested` is the distribution the onion comment names (canonical).

    A package that was imported before `import davos` finished (by davos
    itself, IPython, the kernel, or code that ran earlier) can't be
    smuggled "before importing" it, so its advice differs.
    """
    by_dist = _modules_by_dist()
    lines = []
    for c in conflicts:
        old = c.old_version or "(unknown version)"
        line = (
            f"{c.name} {old} is already imported; smuggling {name} would change it to "
            f"{c.new_version or 'a version known only after the install'}. "
        )
        if _imported_at_startup(c.name, by_dist) and _imported_by_colab_kernel(c.name, by_dist):
            # a restart imports it again before the first cell, so neither a
            # restart nor an earlier `import davos` can help (G8, E10)
            line += (
                f"Colab's kernel imports {c.name} when it starts, before any cell runs, and again "
                f"after every restart, so neither a restart nor importing davos earlier can change "
                f"{c.name} in this session. "
            )
            if c.name == requested or _is_from(name, c.name, by_dist):
                line += f"Use {c.name} {old}, "
            else:
                line += f"Smuggle a version of {name} that works with {c.name} {old}, "
            line += (
                f"or change {c.name} in Colab's own environment (%pip install it, then "
                "Runtime > Restart session)."
            )
        elif _imported_at_startup(c.name, by_dist):
            line += (
                f"{c.name} was imported before davos was (by davos itself, IPython, or code "
                f"that ran first), so it can't be smuggled before importing {c.name}: change "
                f"{c.name} in the environment that runs this code"
            )
            if c.name == requested or _is_from(name, c.name, by_dist):
                # the conflicting package is the one being smuggled
                line += "."
                imported = name
            else:
                line += f", or smuggle a version of {name} that works with {c.name} {old}."
                # name what was imported (e.g. six, not the ecdsa that needs it)
                imported = c.name
            if canonicalize_name(c.name) in _davos_dependencies():
                # `import davos` imports it, so it can't come after davos
                line += f" davos itself uses {c.name}, so {c.name} {old} is fixed for this session."
            else:
                line += (
                    f" If this code imports {imported} itself before importing davos, import "
                    f"davos first and smuggle {imported} instead."
                )
        else:
            line += _restart_advice(c.name)
        lines.append(line)
    return ImportedPackageConflictError("\n".join(lines), conflicts)


def _restart_advice(dist: str) -> str:
    """The end of a conflict line when no note follows (`" "` precedes it)."""
    return f"Restart the interpreter, or smuggle this before importing {dist}."


def _advice_before_note(dist: str) -> str:
    """The same advice as `_restart_advice` for when a note follows, which says to restart."""
    return f"(running this smuggle before {dist} is imported avoids this)."


def defer_restart_advice(error: ImportedPackageConflictError) -> None:
    """
    Drop the restart advice from `error`'s message, for a note that gives it.

    A note that follows the message carries the restart advice (in the
    user's front-end's words), so the message keeps only the alternative:
    `... would change it to 24.0 (running this smuggle before six is
    imported avoids this).` A line that has no such advice (a package
    imported before davos was) is left as it is.
    """
    message = str(error.args[0])
    for c in error.conflicts:
        message = message.replace(
            f". {_restart_advice(c.name)}", f" {_advice_before_note(c.name)}"
        )
    error.args = (message, *error.args[1:])


# ----------------------------------------------------------------------
# resolve
# ----------------------------------------------------------------------
def _requirement(onion: Onion) -> Requirement | None:
    """The onion's requirement as PEP 440 (`None` for VCS, URL, path or editable ones)."""
    if onion.is_editable:
        return None
    try:
        if onion.installer in _CONDA_INSTALLERS:
            req = conda_to_pep440(onion.requirement)
        else:
            req = Requirement(onion.requirement)
    except (InvalidRequirement, OnionArgumentError):
        return None
    return None if req.url else req


def _named(onion: Onion) -> tuple[str, tuple[str, ...], SpecifierSet | None]:
    """
    The distribution the onion asks for (canonical), its extras and the versions allowed.

    For a URL or path without a name, that is the one found when it was
    installed (before that, the URL or path).
    """
    req = _requirement(onion)
    if req is not None:
        return canonicalize_name(req.name), tuple(sorted(req.extras)), req.specifier
    direct = parse_direct(onion.requirement, editable=onion.is_editable)
    if direct is not None:
        name = direct.name or _url_names.get(onion.requirement)
        if name is not None:
            return name, direct.extras, None
    return canonicalize_name(onion.install_name), (), None


def _forced(onion: Onion, dist: str) -> bool:
    """Whether the onion's options make the installer act even if `dist` is satisfied."""
    options = onion.options
    if any(options.get(opt) for opt in _FORCE_OPTIONS):
        return True
    for opt in _FORCE_PACKAGE_OPTIONS:
        value = options.get(opt)
        if isinstance(value, tuple) and dist in {canonicalize_name(v) for v in value}:
            return True
    return False


def _satisfied_dist(onion: Onion, view: dict[str, str]) -> str | None:
    """The canonical distribution in `view` that satisfies `onion`, or `None` (install needed)."""
    req = _requirement(onion)
    # extras: whether their dependencies are installed is left to the dry run
    if req is None or req.extras:
        return None
    dist = canonicalize_name(req.name)
    version = view.get(dist)
    if version is None or _forced(onion, dist):
        return None
    try:
        if not req.specifier.contains(Version(version), prereleases=True):
            return None
    except InvalidVersion:
        if req.specifier:
            return None
    return dist


def is_satisfied(onion: Onion) -> bool:
    """
    Whether `onion` is satisfied without installing anything.

    Standard-library modules are; a bare onion (no onion comment) is
    if its module can be found; otherwise the requirement's
    distribution must be visible (`installed_view()`) at a version in
    its specifier (pre-releases included), with no option that forces
    a reinstall or upgrade. VCS, URL, path and editable requirements
    never are (`_copy_there()` looks for what they ask for).
    """
    if onion.install_name in sys.stdlib_module_names:
        return True
    if _is_bare(onion):
        return importlib.util.find_spec(onion.install_name.partition(".")[0]) is not None
    return _satisfied_dist(onion, installed_view()) is not None


def _is_bare(onion: Onion) -> bool:
    """Whether `onion` stands for a smuggle without an onion comment."""
    return onion.args_str == ""


# ----------------------------------------------------------------------
# installers
# ----------------------------------------------------------------------
def _unusable_reason(name: InstallerName, target: InstallTarget) -> str:
    """Why installer `name` can't install into `target` (`""` if it can)."""
    reason = get_installer(name).unavailable_reason()
    if reason:
        return reason
    if name in _CONDA_INSTALLERS and target.kind != "conda":
        return f"{target.prefix} is not a conda environment"
    return ""


def _option_args(onion: Onion) -> tuple[str, ...]:
    """The onion's parsed options as installer arguments (`--editable <path>` included)."""
    editable = ("--editable", onion.requirement) if onion.is_editable else ()
    return (*editable, *onion.option_args())


def select_installer(onion: Onion, target: InstallTarget) -> tuple[Installer, tuple[str, ...], str]:
    """
    The installer for `onion`, the arguments to forward and the requirement.

    The requested installer if it is usable; otherwise the first usable
    fallback (`FALLBACKS`), which is given only the requirement (a conda
    spec translated to PEP 440), with an `InstallerFallbackWarning`
    once per (requested, fallback) pair per process. An onion with any
    option never falls back. Raises `InstallerUnavailableError` (naming
    every installer tried and why it is not usable) otherwise.
    """
    requested = onion.installer
    reason = _unusable_reason(requested, target)
    if not reason:
        args = _option_args(onion)
        if onion.is_editable:
            # `-e <path>` is the requirement: it is passed as an option
            return get_installer(requested), args, ""
        return get_installer(requested), args, onion.requirement
    options = _option_args(onion)
    if options:
        raise InstallerUnavailableError(
            requested,
            reason,
            f"{requested} is not usable here ({reason}); davos does not install "
            f"{onion.requirement} with another installer because the onion comment "
            f"has {requested} options ({' '.join(options)})",
        )
    tried = [f"{requested}: {reason}"]
    for fallback in FALLBACKS[requested]:
        fallback_reason = _unusable_reason(fallback, target)
        if fallback_reason:
            tried.append(f"{fallback}: {fallback_reason}")
            continue
        requirement = onion.requirement
        if requested in _CONDA_INSTALLERS and fallback not in _CONDA_INSTALLERS:
            try:
                requirement = str(conda_to_pep440(requirement))
            except OnionArgumentError as e:
                tried.append(f"{fallback}: the conda spec has no {fallback} equivalent ({e})")
                continue
        if (requested, fallback) not in _warned_fallbacks:
            _warned_fallbacks.add((requested, fallback))
            warnings.warn(
                f"{requested} is not usable here ({reason}); installing {requirement} "
                f"with {fallback} instead",
                InstallerFallbackWarning,
                stacklevel=4,  # the caller of smuggle()
            )
        return get_installer(fallback), (), requirement
    raise InstallerUnavailableError(
        requested,
        reason,
        f"no installer can install {onion.requirement} here; tried " + "; ".join(tried),
    )


def _conda_meta_versions(prefix: Path) -> dict[str, set[str]]:
    """Package name -> versions recorded in `prefix/conda-meta`."""
    found: dict[str, set[str]] = {}
    for meta in (prefix / "conda-meta").glob("*.json"):
        try:
            document: object = json.loads(meta.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(document, dict):
            name, version = document.get("name"), document.get("version")
            if isinstance(name, str) and isinstance(version, str):
                found.setdefault(canonicalize_name(name), set()).add(version)
    return found


def _conda_python_dists(conda_name: str, prefixes: Iterable[Path]) -> set[str]:
    """
    The Python distributions conda package `conda_name` installed in
    `prefixes` (from the `files` of its `conda-meta` record), e.g.
    `msgpack-python` -> `{"msgpack"}`.
    """
    dists: set[str] = set()
    for prefix in prefixes:
        for meta in (prefix / "conda-meta").glob(f"{conda_name}-*.json"):
            try:
                document: object = json.loads(meta.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(document, dict) and document.get("name") == conda_name:
                dists |= record_python_dists(document)
    return dists


def _with_python_names(plan: InstallPlan, target: InstallTarget) -> InstallPlan:
    """
    `plan` (of conda or mamba) plus a change for each Python distribution
    whose conda package name differs (e.g. conda `pytorch` is `torch`),
    as far as the target's or the running environment's conda records
    tell.
    """
    running = Path(sys.prefix)
    prefixes = [target.prefix] if target.prefix == running else [target.prefix, running]
    extra = [
        PlannedChange(dist, None, change.new_version)
        for change in plan.changes
        for dist in sorted(_conda_python_dists(change.name, prefixes) - {change.name})
    ]
    return InstallPlan(plan.changes + tuple(extra))


def _check_landed(installer: Installer, plan: InstallPlan, target: InstallTarget) -> None:
    """
    Raise `UnsafeTargetError` unless every planned change is installed in
    `target` (at its planned version, when the plan knows it).
    """
    missing = []
    if installer.name in _CONDA_INSTALLERS:
        recorded = _conda_meta_versions(target.prefix)
        for change in plan.changes:
            versions = recorded.get(change.name, set())
            known = change.new_version
            if not versions or (known is not None and known not in versions):
                missing.append(change)
    else:
        # only the target's own site-packages: a package visible through
        # `_davos_parent.pth` (e.g. the user site) was not installed into it
        present = installed_versions(target, own_only=True)
        for change in plan.changes:
            version = present.get(change.name)
            if version is None or (
                change.new_version is not None and not same_version(version, change.new_version)
            ):
                missing.append(change)
    if missing:
        listed = ", ".join(f"{c.name} {c.new_version or ''}".rstrip() for c in missing)
        raise UnsafeTargetError(
            f"{installer.name} reported success, but {listed} is not installed in "
            f"{target.prefix}: the install may have gone somewhere else (e.g. a "
            f"{installer.name} configuration file that sets a target or prefix). "
            "Check the configuration of the installer."
        )


# ----------------------------------------------------------------------
# smuggle
# ----------------------------------------------------------------------
def _parse(name: str, onion: str | None) -> Onion:
    if onion is None:
        return Onion.bare(name.partition(".")[0])
    return Onion.parse(onion)


def _imported_parent_pins(target: InstallTarget, onion: Onion) -> dict[str, str]:
    """
    The imported distributions `target` sees only through its parent
    environment (`_davos_parent.pth`), at their loaded versions; the
    requested distribution is left out (changing it must stay a
    conflict). For an installer that doesn't see the parent (uv, conda,
    mamba), so it resolves around them instead of planning to replace
    them.
    """
    if target.kind == "interpreter":
        return {}  # the installer sees everything the interpreter does
    own = installed_versions(target, own_only=True)
    requested = {canonicalize_name(onion.install_name), _named(onion)[0]}
    by_dist = _modules_by_dist()
    by_root: dict[str, dict[str, str]] = {}
    pins = {}
    for dist in installed_versions(target):
        if dist in own or dist in requested:
            continue
        loaded = _loaded_version(dist, by_dist, by_root)[1]
        if loaded is None:
            continue
        try:
            Version(loaded)
        except InvalidVersion:
            continue  # can't be written as `name==version`
        pins[dist] = loaded
    return pins


def _pin_named(name: str, version: str, text: str) -> bool:
    """Whether `text` names the pin `name==version` (mamba writes `pin on name ==version`)."""
    pattern = rf"(?<![\w.-]){re.escape(name)} ?=={re.escape(version)}(?!\.?[\w+])"
    return re.search(pattern, text, flags=re.IGNORECASE) is not None


def _note_pins(error: InstallerError, installer: Installer, pins: dict[str, str] | None) -> None:
    """Explain the pins named in `error` (the installer's output), if any."""
    text = str(error)
    named = [f"{name}=={version}" for name, version in sorted((pins or {}).items())
             if _pin_named(name, version, text)]
    if named:
        error.add_note(
            f"davos asked {installer.name} to keep {', '.join(named)}: already imported, at "
            "that version, from the environment running this code (which "
            f"{installer.name} does not see)."
        )


def _where(target: InstallTarget) -> str:
    from davos import config

    project = config.project
    if project is None:
        return f"the running environment ({target.prefix})"
    return f"Project {project.name!r} ({target.prefix})"


def _check_writable(target: InstallTarget) -> None:
    """
    Raise `UnsafeTargetError` if this process can't write where an install into `target` goes.

    Said before the installer runs: it would fail halfway, with advice
    that is wrong here (pip: "Consider using the `--user` option").
    """
    from davos import config

    unwritable = unwritable_dir(target)
    if unwritable is None:
        return
    if config.project is None:
        advice = _USE_A_PROJECT
    else:
        advice = "Make that directory writable, or use another Project (davos.project = <name>)."
    raise UnsafeTargetError(
        f"davos can't install into {_where(target)}: you don't have permission to write to "
        f"{unwritable}. Nothing was installed. {advice}"
    )


_USE_A_PROJECT = (
    "Use a Project instead, which davos keeps in a directory of your own: run "
    "davos.use_default_project() and smuggle again."
)


def _check_user_site(plan: InstallPlan, target: InstallTarget) -> None:
    """
    Raise `UnsafeTargetError` if `plan` changes a package that is in the per-user site.

    Only with Projects off, and not in a virtual environment: there, pip
    uninstalls such a package from the per-user site when it installs
    another version into site-packages, and after an install with uv,
    conda or mamba the per-user one is still imported (it comes first on
    `sys.path`).
    """
    from davos import config

    if config.project is not None or sys.prefix != sys.base_prefix or not site.ENABLE_USER_SITE:
        return
    user_site = site.getusersitepackages()
    there = versions_in([user_site])
    listed = ", ".join(f"{c.name} {there[c.name]}" for c in plan.changes if c.name in there)
    if listed:
        raise UnsafeTargetError(
            f"davos can't install into {_where(target)}: that would change {listed} in your "
            f"per-user site-packages directory ({user_site}), or have no effect because packages "
            "there are imported first. davos never changes that directory. Nothing was "
            f"installed. {_USE_A_PROJECT}"
        )


def _copy_there(
    direct: DirectRequest, onion: Onion, installer: Installer, target: InstallTarget
) -> Copy | None:
    """
    The installed copy that is what `direct` asks for, if nothing is left to install.

    Found without the installer. That of a directory doesn't count: the
    directory can have changed since.
    """
    if onion.options.get("offline"):
        return None
    dirs = _view_dirs(target)
    # (uv doesn't look again at a URL it installed from either)
    copy = find_copy(direct, dirs, trust_url=installer.name == "uv")
    if copy is None or copy.source.is_dir or _forced(onion, copy.name):
        return None
    if onion.options.get("no_deps") or requirements_met(copy.name, direct.extras, dirs):
        return copy
    return None


def _with_requested(plan: InstallPlan, direct: DirectRequest, target: InstallTarget) -> InstallPlan:
    """`plan` with the distribution `direct` asks for, as far as that is known."""
    requested = plan.requested
    if requested is None:  # (only pip says it)
        requested = find_copy(direct, _view_dirs(target), trust_url=True)
        if requested is None and direct.name is not None:
            change = next((c for c in plan.changes if c.name == direct.name), None)
            version = change.new_version if change is not None else None
            source = None
            if change is None:
                # the installer finds that what is there is the one asked for
                dist = next(iter(distributions(name=direct.name, path=own_site_dirs(target))), None)
                source = source_of(dist) if dist is not None else None
            requested = Copy(direct.name, version, source or direct.source)
    elif direct.vcs is not None and direct.editable:
        folder = requested.source.path or ""
        source = replace(requested.source, commit=checkout_commit(folder))
        requested = replace(requested, source=source)
    return replace(plan, requested=requested)


def _refuse_other_commit(
    request: SmuggleRequest, direct: DirectRequest, installer: Installer, target: InstallTarget
) -> None:
    """
    Raise the conflict error if `direct` asks for another commit of an imported checkout.

    `direct` is an editable VCS requirement. pip's dry run of it checks
    the commit out already, below the imported modules, so this is found
    out before. For a branch or tag the repository is asked; if that
    doesn't show that it is the imported commit, pip is asked with an
    ordinary install's dry run, which uses a directory of its own. (If
    that fails too, its error is raised: the checkout would have failed.)
    """
    if direct.name is None:
        return  # (pip refuses it)
    folder = os.path.realpath(target.prefix / "src" / direct.name)
    loaded = _checkouts.get(folder)
    checkout = Source(Path(folder).as_uri(), is_dir=True, editable=True)
    if loaded is None or not _runs_from(checkout, direct.name, _modules_by_dist()):
        return
    if names_commit(direct, loaded):
        return
    args = (*request.onion.option_args(), "--no-deps")
    wanted = installer.dry_run([direct.not_editable], target, args).requested
    if wanted is None or wanted.source.commit == loaded:
        return
    wanted = replace(wanted, source=replace(checkout, commit=wanted.source.commit))
    change = PlannedChange(wanted.name, None, wanted.version)
    other = _requested_conflict(InstallPlan((change,), requested=wanted))
    if other is not None:
        raise _conflict_error(request.name, (other,), wanted.name)


def _install(request: SmuggleRequest) -> InstallPlan | None:
    """Steps 4-7: consent, plan, conflict check, confirmation, install. The plan installed."""
    # the core module is looked up at call time, so tests (and front-ends)
    # that replace `core.prompt_input` are honored
    from davos import config
    from davos.core import core

    onion = request.onion
    if config.project is None:
        consent.ensure_outside_project_allowed()
    target = current_target(create=True)
    assert target is not None  # create=True
    installer, args, requirement = select_installer(onion, target)
    requirements = [requirement] if requirement else []
    direct = None
    if installer.name not in _CONDA_INSTALLERS:
        direct = parse_direct(requirement or onion.requirement, editable=onion.is_editable)
    there = _copy_there(direct, onion, installer, target) if direct is not None else None
    if there is not None:
        plan = InstallPlan((), requested=there)
    else:
        if direct is not None and direct.name is None and isinstance(installer, UvInstaller):
            name = installer.requested_name(requirements, target, args)
            direct = replace(direct, name=name)
            _url_names[onion.requirement] = name  # (for the pins)
        pins = _imported_parent_pins(target, onion) if installer.takes_pins else None
        if pins is not None and installer.name in _CONDA_INSTALLERS:
            # conda pins only what the parent's conda records installed, by conda name
            pins = conda_parent_pins(pins, Path(sys.prefix), requirements)
        if onion.is_editable and installer.name == "pip":
            # pip checks an editable VCS requirement out into the environment
            # in the dry run already (and always reinstalls it), so what is
            # to be found out before is found out here
            _check_writable(target)
            for folder in (target.prefix / "src").glob("*"):
                commit = checkout_commit(str(folder))
                if commit is not None:
                    _checkouts.setdefault(os.path.realpath(folder), commit)
            if direct is not None and direct.vcs is not None:
                _refuse_other_commit(request, direct, installer, target)
        try:
            plan = installer.dry_run(requirements, target, args, pins=pins)
        except InstallerError as e:
            _note_pins(e, installer, pins)
            raise
        if direct is not None:
            plan = _with_requested(plan, direct, target)
    requested = canonicalize_name(onion.install_name)
    if plan.requested is not None:
        requested = plan.requested.name
        _url_names[onion.requirement] = requested
    if plan.is_noop:
        # what is there is right, but another copy can be imported
        other = _requested_conflict(plan)
        if other is not None:
            raise _conflict_error(request.name, (other,), requested)
        return None
    _check_writable(target)
    checked = _with_python_names(plan, target) if installer.name in _CONDA_INSTALLERS else plan
    # (before the conflicts: a restart, their advice, would only lead here)
    _check_user_site(checked, target)
    conflicts = find_conflicts(checked)
    if conflicts:
        raise _conflict_error(request.name, conflicts, requested)
    if direct is not None and direct.editable and direct.vcs is not None:
        # (the package can be in a subdirectory of the checkout)
        checkout = os.path.realpath(target.prefix / "src" / (direct.name or requested))
        commit = checkout_commit(checkout)
        if commit is not None:
            _checkouts[checkout] = commit
    if config.confirm_install and not onion.options.get("no_input"):
        prompt = f"davos will install into {_where(target)}:\n{plan.describe()}\nProceed?"
        if not core.prompt_input(prompt, default="y"):
            raise SmugglerError(f"package {request.top_name!r} not installed")
    live = not config.suppress_stdout
    if not plan.anew or len(plan.changes) > 1:
        installer.install(requirements, target, args, live=live, pins=pins)
    if plan.anew:
        installer.install(requirements, target, (*args, *plan.anew), live=live, pins=pins)
    _check_landed(installer, plan, target)
    if config.project is not None:
        config.project.refresh_site()
    return plan


def _load(request: SmuggleRequest, plan: InstallPlan | None) -> object:
    """Step 8: import what was smuggled, and check that it is what was installed or found."""
    from davos import config

    before = frozenset(sys.modules)
    finder_first()
    obj = get_loader().load(request, plan)
    if plan is None and _is_bare(request.onion):
        return obj
    onion_key = (request.onion.cache_key, str(config.project and config.project.env_dir))
    if onion_key not in _resolved:
        # repeated after a switch to another Project: what was loaded from
        # the first one stays (and the second needn't have it)
        return obj
    # (so that a smuggle repeated in a loop stays fast)
    key = (request.name, *onion_key)
    parts = request.name.split(".")
    modules = tuple(id(sys.modules.get(".".join(parts[:end]))) for end in range(1, len(parts) + 1))
    if plan is not None or _checked.get(key) != modules or sys.modules.keys() - before:
        _check_loaded(request, plan, before)
        _checked[key] = modules
    return obj


def _check_loaded(
    request: SmuggleRequest, plan: InstallPlan | None, before: frozenset[str]
) -> None:
    """
    Raise an error if a module was imported from another version than it should be.

    `before`: the modules that were imported before this smuggle's.
    """
    from davos import config

    dist, extras, specifier = _named(request.onion)
    target = current_target(create=False)
    own = own_site_dirs(target) if target is not None else []
    view_dirs = _view_dirs(target)
    installed = [change.name for change in plan.changes] if plan is not None else []
    needed = [name for name, _ in required_dists(dist, extras, view_dirs)]
    other = find_other_checkout(
        request.name,
        [dist, *installed, *needed],
        visible=view_dirs,
        own=own,
        new=sys.modules.keys() - before,
    )
    if other is not None:
        raise SmugglerError(_other_checkout_message(other, before))
    misload = find_misload(
        request.name,
        dist,
        specifier,
        visible=[*(own if plan is not None else ()), *view_dirs],
        own=own,
        # (the running environment may have had two versions of something before)
        planned=None if config.project is not None
        else {change.name for change in plan.changes} if plan is not None else (),
        new=sys.modules.keys() - before,
    )
    if misload is None:
        return
    if misload.found is not None and misload.module in before and misload.module not in _misloaded:
        change = PlannedChange(misload.dist, misload.found, misload.wanted)
        raise _conflict_error(request.name, (change,), dist)
    message = _misload_message(misload)
    _misloaded[misload.module] = (misload.dist, misload.wanted, message)
    raise SmugglerError(message)


def _check_not_gone(name: str) -> None:
    """
    Raise an error if `name` is (in) a module imported from a Project's files that are gone.

    The module in memory can't load the rest of its package, and it can't
    be imported anew in this process.
    """
    from davos.core.project import DAVOS_PROJECT_DIR

    parts = name.split(".")
    for end in range(1, len(parts) + 1):
        module = sys.modules.get(".".join(parts[:end]))
        file = None if module is None else gone_file(module, DAVOS_PROJECT_DIR)
        if file is not None:
            raise SmugglerError(
                f"{'.'.join(parts[:end])} was imported from {file}, which no longer "
                "exists (e.g., because its Project was removed or renamed). Restart the "
                f"interpreter, then smuggle {name} again."
            )


def _check_dependencies(request: SmuggleRequest) -> None:
    """
    Raise an error if a dependency is imported at a version that won't do.

    The installer finds the right one in the Project and has nothing to
    do, so its plan doesn't say so: the dependency was imported from the
    environment running this code, e.g. before davos was. Another version
    than the Project's is accepted if it meets every requirement, with a
    warning (once for each dependency): `importlib.metadata` gives the
    Project's.
    """
    from davos import config

    target = current_target(create=False)
    if target is None or config.project is None:
        return
    dist, extras, _ = _named(request.onion)
    own = own_site_dirs(target)
    elsewhere = [entry for entry in sys.path if entry and entry not in own]
    versions: dict[str, tuple[str | None, str | None]] = {}
    accepted: dict[str, tuple[str, str]] = {}
    for name, allowed in required_dists(dist, extras, _view_dirs(target)):
        if name not in versions:
            wanted = next(iter(_versions_of(name, own)), None)
            suspect = wanted is not None and any(
                not same_version(version, wanted) for version in _versions_of(name, elsewhere)
            )
            versions[name] = (wanted, loaded_version(name) if suspect else None)
        wanted, loaded = versions[name]
        if wanted is None or loaded is None or same_version(loaded, wanted):
            continue
        with contextlib.suppress(InvalidVersion):
            if allowed.contains(Version(loaded), prereleases=True):
                accepted[name] = (loaded, wanted)
                continue
        for at, version, message in _misloaded.values():
            if (at, version) == (name, wanted):
                raise SmugglerError(message)
        raise _conflict_error(request.name, (PlannedChange(name, loaded, wanted),), dist)
    for name, (loaded, wanted) in accepted.items():
        if name not in _warned_dependencies:
            _warned_dependencies.add(name)
            warnings.warn(
                _dependency_warning(request.name, name, loaded, wanted),
                UserWarning,
                stacklevel=3,  # the caller of smuggle()
            )


def _dependency_warning(name: str, dist: str, loaded: str, wanted: str) -> str:
    """What to say when `name` is used with `dist` `loaded`, and the Project has `wanted`."""
    by_dist = _modules_by_dist()
    text = (
        f"{dist} {loaded} is imported, but the active Project has {dist} {wanted}. {name} accepts "
        f"both, but a package that looks up the version of {dist} is told {wanted}, and may fail. "
    )
    smuggle_loaded = f"smuggle {dist}=={loaded}, so that the Project has that version too."
    if not _imported_at_startup(dist, by_dist):
        return f"{text}To use {dist} {wanted}, restart the interpreter."
    if _imported_by_colab_kernel(dist, by_dist):
        return (
            f"{text}Colab's kernel imports {dist} {loaded} at every start, before any cell runs: "
            f"{smuggle_loaded}"
        )
    if dist in _davos_dependencies():
        return f"{text}davos itself uses {dist} {loaded}: {smuggle_loaded}"
    return (
        f"{text}To use {dist} {wanted}, restart the interpreter and import davos before anything "
        f"that imports {dist}. If IPython or the kernel imports it, that can't be done: "
        f"{smuggle_loaded}"
    )


def _versions_of(canonical: str, dirs: list[str]) -> Iterator[str]:
    """The versions of distribution `canonical` in `dirs`, in that order."""
    for dist in distributions(name=canonical, path=dirs):
        known = name_and_version(dist)
        if known is not None and canonicalize_name(known[0]) == canonical:
            yield known[1]


def _other_checkout_message(other: OtherCheckout, before: frozenset[str]) -> str:
    """What was imported instead of an editable install, and what can be done about it."""
    text = (
        f"{other.module} should come from the editable install of {other.checkout}, but it was "
        f"imported from {other.file}, which is another copy of {other.dist}. "
    )
    if other.module in before:
        return (
            f"{text}Restart the interpreter, then import davos and smuggle it before anything "
            "else imports it."
        )
    return f"{text}Uninstall {other.dist} from the environment that runs this code."


def _in_a_project(file: str) -> bool:
    """Whether `file` is in the environment of a Project (the active one or another)."""
    from davos.core.project import DAVOS_PROJECT_DIR

    return os.path.realpath(file).startswith(os.path.join(os.path.realpath(DAVOS_PROJECT_DIR), ""))


def _misload_message(misload: Misload) -> str:
    """What was imported instead of what was asked for, and what can be done about it."""
    wanted = f"{misload.dist} {misload.wanted}"
    if misload.found is None and _in_a_project(misload.file):
        # davos made that environment: nothing in it is to be moved by hand
        name = misload.module.replace(".", "/")
        root, _, rest = misload.file.replace(os.sep, "/").rpartition(f"/{name}")
        owned = sorted(
            f"{dist} {version_in(root, dist) or ''}".rstrip()
            for dist in owners(root, f"{name}{rest}")
        )
        found = f"{misload.file}, which is part of {' and '.join(owned) or 'another package'}"
        advice = (
            "A Project can't have both. Restart the interpreter and use another Project "
            "(davos.project = <name>) for this smuggle."
        )
    elif misload.found is None:
        found = f"{misload.file}, which is not part of {misload.dist}"
        advice = (
            "Rename or move that file (or the folder it is in), or smuggle without the onion "
            "comment to use it."
        )
    else:
        found = f"{misload.dist} {misload.found} ({misload.file})"
        advice = (
            f"Change {misload.dist} to {misload.wanted} in the environment that runs this code, "
            f"or smuggle {misload.dist}=={misload.found}."
        )
    if misload.missing:
        return f"{wanted} has no module {misload.module}: Python found the one of {found}. {advice}"
    return (
        f"{misload.module} should come from {wanted}, but Python found it in {found}, and davos "
        f"can't put {wanted} before that. {advice}"
    )


def smuggle(name: str, onion: str | None = None, *, top_level: bool = False) -> object:
    """
    Import `name`, installing it into the active Project first if needed.

    Parameters
    ----------
    name : str
        The qualified name of the module (or object) to smuggle.
    onion : str, optional
        The onion comment's text (e.g. `"pip: numpy==2.1"`); without
        one, the top-level package is installed by name with pip if it
        can't be found.
    top_level : bool, optional
        Return the top-level package of `name` (the name `smuggle a.b`
        binds) rather than `name` itself.

    Returns
    -------
    object
        The smuggled module or object.

    Raises
    ------
    davos.core.exceptions.ImportedPackageConflictError
        If installing would change an already-imported package (nothing
        is installed). In a notebook where restarting the kernel can
        resolve it, a note says how; with `auto_rerun` set, the notebook
        is first asked to restart the kernel and rerun the cells (see
        `davos.core.restart.handle_conflict`).
    davos.core.exceptions.InstallerUnavailableError
        If no usable installer can install the package.
    davos.core.exceptions.OutsideProjectError
        If Projects are off and installing outside a Project wasn't
        allowed.
    davos.core.exceptions.ProjectEnvironmentError
        If the Project's environment can't be created or used.
    davos.core.exceptions.UnsafeTargetError
        If installing would write where davos must not or can't (e.g. with
        Projects off, a site-packages directory that isn't writable, or a
        package in the per-user site). Nothing is installed then.
    davos.core.exceptions.SmugglerError
        If Python finds the module in another version, or in another file,
        than what davos installed or found, and davos can't change that.
        Or if the module was imported from a Project's files that don't
        exist any more (e.g. because the Project was removed or renamed).
    """
    from davos import config

    top = name.partition(".")[0]
    if top == "davos":
        raise TheNightIsDarkAndFullOfErrors("Don't do that.")
    if top in sys.stdlib_module_names:
        return get_loader().load(SmuggleRequest(name, Onion.bare(top), top_level), None)
    parsed = _parse(name, onion)
    request = SmuggleRequest(name, parsed, top_level)
    _check_not_gone(name)
    smuggled = config.smuggled
    plan = None
    if not (smuggled.get(top) == parsed.cache_key and top in sys.modules):
        try:
            if _is_bare(parsed):
                satisfied, dist, view = is_satisfied(parsed), None, {}
            else:
                view = installed_view()
                dist = _satisfied_dist(parsed, view)
                satisfied = dist is not None
            if not satisfied:
                plan = _install(request)
            elif dist is not None:
                loaded = loaded_version(dist)
                if (
                    loaded is not None and not same_version(loaded, view[dist])
                    # (what an earlier smuggle failed for is no conflict: a
                    # restart doesn't help, so `_check_loaded()` says what does)
                    and (dist, view[dist]) not in {entry[:2] for entry in _misloaded.values()}
                ):
                    raise _conflict_error(name, (PlannedChange(dist, loaded, view[dist]),), dist)
            if not _is_bare(parsed):
                _check_dependencies(request)
            env_dir = str(config.project and config.project.env_dir)
            _resolved.add((parsed.cache_key, env_dir))
        except ImportedPackageConflictError as e:
            # a restart may resolve it: say how (or ask the notebook to)
            restart.handle_conflict(e)
            raise
    try:
        obj = _load(request, plan)
    except ImportedPackageConflictError as e:
        restart.handle_conflict(e)
        raise
    if not (_is_bare(parsed) and top in smuggled):
        smuggled[top] = parsed.cache_key
    return obj
