"""
Packages with modules both in the Project and outside it.

A namespace package (`google`, `google.cloud`, ...) is shared by several
distributions, each of which adds modules to it. Python finds its parts
on `sys.path`, but only for a native one (PEP 420, without an `__init__`
file) does it look in all of them, in that order, whenever a module is
imported. Any other has a fixed list as `__path__`, made when it was
imported. One that Colab's kernel imported when it started never finds
what davos installs into the Project later. One with an ordinary
`__init__` file (as `airflow` has) only ever has the directory that file
is in: a part that is installed there too, at another version, is found
instead of the Project's.

`link_namespaces()` puts the Project's part first in such a `__path__`:
at once for what is imported, and for any other package when the first
module in it is imported (`_ProjectFinder`). Nothing is imported for
that. `unlink_namespaces()` undoes it.

An ordinary package (numpy) never gets a second directory: its modules
would then come from two versions. What counts as a namespace is decided
by what is on disk, see `_takes_portion()`.
"""

from __future__ import annotations

import ast
import contextlib
import functools
import inspect
import os
import sys
from collections.abc import Iterable, Sequence
from importlib.machinery import ModuleSpec, PathFinder, all_suffixes
from importlib.metadata import distributions
from pathlib import Path
from types import ModuleType

from packaging.utils import canonicalize_name

from davos.core.installers.base import dist_files, name_and_version, records_file

__all__ = [
    "finder_first",
    "is_shared_init",
    "link_namespaces",
    "module_attribute",
    "module_file",
    "owners",
    "unlink_namespaces",
]

# What a package's `__init__` file says about it (`_init_kind()`):
#   "shared": it only declares a namespace package (the pkgutil or
#       pkg_resources way), as each of its distributions may ship it
#   "open":   it declares one, but has code of its own too (e.g. airflow's)
#   "empty":  it has no code
#   "code":   anything else

# modules a declaration may import
_DECLARING_MODULES = frozenset({"pkgutil", "pkg_resources", "__future__"})

# native namespace packages whose `__path__` was replaced by a list:
# (the module, its own `__path__`, the list)
_replaced: list[tuple[ModuleType, object, list[str]]] = []


# ----------------------------------------------------------------------
# what an `__init__` file says
# ----------------------------------------------------------------------
def _called_name(node: ast.AST) -> str:
    """The name of the function that the expression `node` calls (`""` if it is no call)."""
    if not isinstance(node, ast.Call):
        return ""
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return node.func.id if isinstance(node.func, ast.Name) else ""


def _declares(stmt: ast.stmt) -> bool:
    """Whether `stmt` is `__path__ = ...extend_path(...)` or `...declare_namespace(...)`."""
    if isinstance(stmt, ast.Assign):
        return (
            any(isinstance(t, ast.Name) and t.id == "__path__" for t in stmt.targets)
            and _called_name(stmt.value) == "extend_path"
        )
    return isinstance(stmt, ast.Expr) and _called_name(stmt.value) == "declare_namespace"


def _is_inert(stmt: ast.stmt) -> bool:
    """Whether `stmt` adds nothing of its own: a docstring, `pass`, `__version__ = "1.0"`."""
    if isinstance(stmt, ast.Assign):
        return isinstance(stmt.value, ast.Constant) and all(
            isinstance(t, ast.Name) and t.id.startswith("__") and t.id != "__path__"
            for t in stmt.targets
        )
    return isinstance(stmt, ast.Pass) or (
        isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant)
    )


def _only_declares(body: Sequence[ast.stmt]) -> bool:
    """Whether `body` has nothing but declarations, what they need, and inert statements."""
    for stmt in body:
        if isinstance(stmt, ast.Try):
            handlers = [s for handler in stmt.handlers for s in handler.body]
            if not _only_declares([*stmt.body, *handlers, *stmt.orelse, *stmt.finalbody]):
                return False
        elif isinstance(stmt, ast.Import):
            if not all(alias.name in _DECLARING_MODULES for alias in stmt.names):
                return False
        elif isinstance(stmt, ast.ImportFrom):
            if stmt.module not in _DECLARING_MODULES:
                return False
        elif not (_declares(stmt) or _is_inert(stmt)):
            return False
    return True


def _init_kind(init: str | os.PathLike[str]) -> str:
    """Return "shared", "open", "empty" or "code" (see above) for the `__init__` file `init`."""
    if not str(init).endswith(".py"):
        return "code"
    try:
        body = ast.parse(Path(init).read_bytes()).body
    except (OSError, SyntaxError, ValueError, RecursionError):
        return "code"
    if all(_is_inert(stmt) for stmt in body):
        return "empty"
    if not any(_declares(node) for stmt in body for node in ast.walk(stmt)
               if isinstance(node, ast.stmt)):
        return "code"
    return "shared" if _only_declares(body) else "open"


def is_shared_init(init: str | os.PathLike[str]) -> bool:
    """
    Whether the `__init__` file `init` only declares a namespace package.

    Each of the namespace's distributions may ship such a file, so that
    the package is imported says nothing about one of them.
    """
    return Path(init).name == "__init__.py" and _init_kind(init) == "shared"


def _init_of(package_dir: str) -> str | None:
    """The `__init__` file in `package_dir` (`None` if there is none)."""
    for suffix in all_suffixes():
        init = os.path.join(package_dir, f"__init__{suffix}")
        if os.path.isfile(init):
            return init
    return None


def module_file(root: str, name: str) -> str | None:
    """The file that module or package `name` (dotted) has in `root`, relative to it with `/`."""
    parts = name.split(".")
    path = os.path.join(root, *parts)
    init = _init_of(path)
    if init is not None:
        return "/".join((*parts, os.path.basename(init)))
    for suffix in all_suffixes():
        if os.path.isfile(f"{path}{suffix}"):
            return "/".join(parts) + suffix
    return None


# ----------------------------------------------------------------------
# which packages are namespaces
# ----------------------------------------------------------------------
def module_attribute(module: ModuleType, name: str) -> object:
    """`module`'s own attribute `name` (`None` if missing); runs no code of a lazy module."""
    try:
        attributes: dict[str, object] = object.__getattribute__(module, "__dict__")
    except AttributeError:
        return None  # e.g. cffi's `_cffi_backend.Lib`, a module type without one
    return attributes.get(name)


def owners(root: str, file: str) -> set[str]:
    """The distributions in `root` that record installing `file` (relative, with `/`)."""
    found_in = set()
    for dist in distributions(path=[root]):
        if records_file(dist, file):
            found = name_and_version(dist)
            if found is not None:
                found_in.add(canonicalize_name(found[0]))
    return found_in


def _tenants(site_dir: str, package: str) -> set[str]:
    """The distributions in `site_dir` that have modules in `package` (a dotted name)."""
    parts = tuple(package.split("."))
    tenants = set()
    for dist in distributions(path=[site_dir]):
        if any(
            file.parts[:len(parts)] == parts and inspect.getmodulename(file.name) is not None
            for file in dist_files(dist)
        ):
            found = name_and_version(dist)
            if found is not None:
                tenants.add(canonicalize_name(found[0]))
    return tenants


@functools.lru_cache(maxsize=None)
def _takes_portion(
    package: str, init: str | None, site_dir: str, portion: str, changed: int
) -> bool:
    """
    Whether `package` is a namespace package that `portion` is a part of.

    `init` is the `__init__` file it is imported from (`None`: it has
    none), `portion` the directory for it in `site_dir` (of a Project).

    - A package without an `__init__` file, or with one that only
      declares a namespace, is a namespace. (If it has none, `portion`
      must not have one with code: that is a package of its own, which
      only has the same name.)
    - Any other package has its own code, and is a namespace only for
      distributions that treat it as one: those that put modules into it
      without an `__init__` of their own (as `airflow`'s providers do).
      It must have been installed by a distribution itself (`import
      tests` may have found the notebook's own `tests` folder), and not
      by one that is in `portion` too: that is another version of the
      same package, which must not be mixed with this one.

    The answer is kept until `site_dir` changes (`changed`: when it last
    did), as it is asked for each module imported from `package`.
    """
    del changed  # (only a part of the cache's key)
    portion_init = _init_of(portion)
    portion_kind = None if portion_init is None else _init_kind(portion_init)
    if init is None:
        return portion_kind in (None, "shared", "empty")
    if _init_kind(init) == "shared":
        return True
    if portion_kind not in (None, "shared"):
        return False
    parts = package.split(".")
    tenants = _tenants(site_dir, package)
    if not tenants:
        return False
    root = Path(init).parents[len(parts)]
    installed_by = owners(str(root), "/".join((*parts, Path(init).name)))
    return bool(installed_by) and not installed_by & tenants


# ----------------------------------------------------------------------
# linking
# ----------------------------------------------------------------------
def _subdirs(folder: str) -> list[tuple[str, str]]:
    """(name, path) of each directory in `folder` that can be a package."""
    try:
        with os.scandir(folder) as entries:
            return sorted(
                (entry.name, entry.path) for entry in entries
                if entry.name.isidentifier() and entry.name != "__pycache__" and entry.is_dir()
            )
    except OSError:
        return []


def _put_in_path(module: ModuleType, portion: str, *, first: bool) -> None:
    """Make `portion` the first (or last) part of `module.__path__`."""
    path = module_attribute(module, "__path__")
    if isinstance(path, list):
        if first and path[:1] != [portion]:
            path[:] = [portion, *(entry for entry in path if entry != portion)]
        elif portion not in path:
            path.append(portion)
        return
    # a native namespace package follows `sys.path` by itself, unless
    # `portion` has an `__init__` file (Python then sees another package)
    current = [str(entry) for entry in path] if isinstance(path, Iterable) else []
    if portion in current:
        return
    linked = [portion, *current] if first else [*current, portion]
    module.__path__ = linked
    _replaced.append((module, path, linked))


def _link_package(package: str, site_dir: str, portion: str, first: bool) -> bool:
    """
    Add `portion` to `package` if that is a namespace; whether it is one that has it now.

    `portion` is the directory for `package` in `site_dir` (of a Project).
    """
    module = sys.modules.get(package)
    if not isinstance(module, ModuleType) or module_attribute(module, "__path__") is None:
        return False
    file = module_attribute(module, "__file__")
    init = file if isinstance(file, str) else None
    if init is not None and os.path.dirname(init) == portion:
        # imported from `portion` itself
        if _init_kind(init) != "shared":
            return False
    elif not _takes_portion(package, init, site_dir, portion, os.stat(site_dir).st_mtime_ns):
        return False
    _put_in_path(module, portion, first=first)
    return True


def _link(package: str, site_dir: str, portion: str, first: bool) -> None:
    """Link `package`, if it is imported, and the packages in it."""
    if _link_package(package, site_dir, portion, first):
        for name, folder in _subdirs(portion):
            _link(f"{package}.{name}", site_dir, folder, first)


def _entries(package: str) -> list[str]:
    """The `__path__` of `package` (empty if it isn't imported or is no package)."""
    module = sys.modules.get(package)
    path = module_attribute(module, "__path__") if isinstance(module, ModuleType) else None
    return [str(entry) for entry in path] if isinstance(path, Iterable) else []


class _ProjectFinder:    # pylint: disable=too-few-public-methods
    """
    Links a package at the moment a module in it is imported.

    It is the first finder on `sys.meta_path`, and only adds to the
    `__path__` in which those after it look: it finds no module itself.
    """

    def __init__(self, site_dirs: Sequence[tuple[str, bool]]) -> None:
        """`site_dirs`: the Project's directories on `sys.path`, each with whether it goes first."""
        self.site_dirs = tuple(site_dirs)

    def find_spec(
        self, fullname: str, path: Sequence[str] | None = None, target: ModuleType | None = None
    ) -> ModuleSpec | None:
        """Link the package of module `fullname` (`path` is its `__path__`)."""
        del target
        package = fullname.rpartition(".")[0]
        if path is None or package.partition(".")[0] in sys.stdlib_module_names:
            return None
        with contextlib.suppress(Exception):  # (an import must never fail because of this)
            module = sys.modules[package]
            old = module_attribute(module, "__path__")
            self._link_parent(package)
            now = module_attribute(module, "__path__")
            if old is path and now is not old and isinstance(now, list):
                # not extended but replaced (see `_put_in_path()`): the
                # finders after this one are given the old one
                return PathFinder.find_spec(fullname, now)
        return None

    def _link_parent(self, package: str) -> None:
        above, _, _ = package.rpartition(".")
        parts = package.split(".")
        leading = {os.path.join(site_dir, *parts) for site_dir, first in self.site_dirs if first}
        for site_dir, first in self.site_dirs:
            portion = os.path.join(site_dir, *parts)
            entries = _entries(package)
            if portion in entries and (
                not first or leading.issuperset(entries[:entries.index(portion)])
            ):
                continue  # it is in its place (as nearly always for a package of the Project)
            # (a folder in an ordinary package is not shared if that isn't)
            if os.path.isdir(portion) and (
                not above or os.path.dirname(portion) in _entries(above)
            ):
                _link_package(package, site_dir, portion, first)


# the finder of the active Project (none or one)
_finders: list[_ProjectFinder] = []


def _remove_finder() -> None:
    sys.meta_path[:] = [
        finder for finder in sys.meta_path if not any(finder is ours for ours in _finders)
    ]


def finder_first() -> None:
    """Move the active Project's finder before those that were added to `sys.meta_path` since."""
    if _finders and sys.meta_path[:1] != _finders:
        _remove_finder()
        sys.meta_path[:0] = _finders


def link_namespaces(site_dirs: Sequence[tuple[str, bool]]) -> None:
    """
    Let namespace packages find their parts in the active Project.

    `site_dirs` are the directories it added to `sys.path`, each with
    whether its parts come first (else last), as on `sys.path`. Of several
    that come first, the last one is the very first.
    """
    _remove_finder()
    _finders[:] = [_ProjectFinder(site_dirs)]
    finder_first()
    for site_dir, first in site_dirs:
        for name, folder in _subdirs(site_dir):
            _link(name, site_dir, folder, first)


def unlink_namespaces(site_dirs: Iterable[str]) -> None:
    """
    Undo `link_namespaces()`: take the parts in `site_dirs` out of every imported namespace package.

    Called when a Project's directories have left `sys.path`. That is
    what `link_namespaces()` added, and what Python or a `.pth` file did
    (a namespace package imported while the Project was active has the
    Project's part too). An ordinary package imported from `site_dirs`
    keeps its directory, as every module that is imported stays usable.
    """
    _remove_finder()
    _finders.clear()
    gone = tuple(os.path.join(site_dir, "") for site_dir in site_dirs)
    if not gone:
        return
    for module, original, linked in reversed(_replaced):
        if module_attribute(module, "__path__") is linked:
            module.__path__ = original
    _replaced.clear()
    for module in list(sys.modules.values()):
        if not isinstance(module, ModuleType):
            continue
        path = module_attribute(module, "__path__")
        if not isinstance(path, list):
            continue
        kept = [entry for entry in path if not str(entry).startswith(gone)]
        if len(kept) == len(path):
            continue
        file = module_attribute(module, "__file__")
        if isinstance(file, str) and file.startswith(gone) and _init_kind(file) != "shared":
            continue
        path[:] = kept
