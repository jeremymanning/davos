"""
Namespace packages that were imported before the Project's packages came.

A namespace package (`google`, `google.cloud`, ...) is shared by several
distributions, each of which adds modules to it. Python finds its parts
on `sys.path`, but keeps that up to date only for a native one (PEP 420,
without an `__init__` file). Any other has a fixed list as `__path__`,
made when it was imported: one that Colab's kernel imported when it
started never finds what davos installs into the Project later.
`link_namespaces()` adds the Project's part to such a `__path__`, and
`unlink_namespaces()` takes it out again.

An ordinary package (numpy) never gets a second directory: its modules
would then come from two versions. What counts as a namespace is decided
by what is on disk, see `_takes_portion()`.
"""

from __future__ import annotations

import ast
import contextlib
import importlib
import importlib.util
import inspect
import os
import sys
import warnings
from collections.abc import Iterable, Sequence
from importlib.machinery import all_suffixes
from importlib.metadata import distributions
from pathlib import Path
from types import ModuleType

from packaging.utils import canonicalize_name

from davos.core.installers.base import dist_files, name_and_version, records_file

__all__ = ["is_shared_init", "link_namespaces", "unlink_namespaces"]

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


# ----------------------------------------------------------------------
# which packages are namespaces
# ----------------------------------------------------------------------
def _module_attribute(module: ModuleType, name: str) -> object:
    """`module`'s own attribute `name` (`None` if missing); runs no code of a lazy module."""
    try:
        attributes: dict[str, object] = object.__getattribute__(module, "__dict__")
    except AttributeError:
        return None  # e.g. cffi's `_cffi_backend.Lib`, a module type without one
    return attributes.get(name)


def _owners(root: str, file: str) -> set[str]:
    """The distributions in `root` that record installing `file` (relative, with `/`)."""
    owners = set()
    for dist in distributions(path=[root]):
        if records_file(dist, file):
            found = name_and_version(dist)
            if found is not None:
                owners.add(canonicalize_name(found[0]))
    return owners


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


def _takes_portion(package: str, init: str | None, site_dir: str, portion: str) -> bool:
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
    """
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
    owners = _owners(str(root), "/".join((*parts, Path(init).name)))
    return bool(owners) and not owners & tenants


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


def _extends_itself_last(init: str) -> bool:
    """
    Whether the package of `init` puts the parts it finds on `sys.path` after its own directory.

    `pkgutil.extend_path()` does. `pkg_resources.declare_namespace()`
    sorts them as on `sys.path`; it is used wherever it can be imported.
    """
    if _init_kind(init) != "shared":
        return False
    try:
        source = Path(init).read_bytes()
    except OSError:
        return False
    if b"pkg_resources" not in source:
        return True
    return "pkg_resources" not in sys.modules and importlib.util.find_spec("pkg_resources") is None


def _needs_import(package: str, locations: Iterable[str], portion: str) -> bool:
    """
    Whether `package`, not imported yet, has to be imported for `portion` to come first in it.

    That is so if it is found (in `locations`) with an `__init__` file
    that only declares a namespace, outside `portion`: its own directory
    then comes first in the `__path__` it gets, so a version of a package
    there would win over the Project's. The same goes for a package in
    `package`.
    """
    name = package.rpartition(".")[2]
    folders = [os.path.join(location, name) for location in locations]
    for folder in folders:
        init = _init_of(folder)
        if init is not None:
            if folder != portion:
                return _extends_itself_last(init)
            if _init_kind(init) != "shared":
                return False
            break
        if any(os.path.isfile(f"{folder}{suffix}") for suffix in all_suffixes()):
            return False
    return any(
        _needs_import(f"{package}.{child}", folders, path) for child, path in _subdirs(portion)
    )


def _put_in_path(module: ModuleType, portion: str, *, first: bool) -> bool:
    """Make `portion` the first (or last) part of `module.__path__`; whether that changed it."""
    path = _module_attribute(module, "__path__")
    if isinstance(path, list):
        if first and path[:1] != [portion]:
            path[:] = [portion, *(entry for entry in path if entry != portion)]
        elif portion not in path:
            path.append(portion)
        else:
            return False
        return True
    # a native namespace package follows `sys.path` by itself, unless
    # `portion` has an `__init__` file (Python then sees another package)
    current = [str(entry) for entry in path] if isinstance(path, Iterable) else []
    if portion in current:
        return False
    linked = [portion, *current] if first else [*current, portion]
    module.__path__ = linked
    _replaced.append((module, path, linked))
    return True


def _link(package: str, locations: Iterable[str], site_dir: str, portion: str, first: bool) -> bool:
    """Add `portion` to `package` if it is a namespace, and go on with what is in it."""
    if first and package not in sys.modules and _needs_import(package, locations, portion):
        # (nothing but the declaration runs; if that fails, it is for the
        # code that imports the package to see)
        with warnings.catch_warnings(), contextlib.suppress(Exception):
            warnings.simplefilter("ignore")
            importlib.import_module(package)
    module = sys.modules.get(package)
    if not isinstance(module, ModuleType) or _module_attribute(module, "__path__") is None:
        return False
    file = _module_attribute(module, "__file__")
    init = file if isinstance(file, str) else None
    if init is not None and os.path.dirname(init) == portion:
        # imported from `portion` itself
        if _init_kind(init) != "shared":
            return False
    elif not _takes_portion(package, init, site_dir, portion):
        return False
    changed = _put_in_path(module, portion, first=first)
    path = _module_attribute(module, "__path__")
    inner = [str(entry) for entry in path] if isinstance(path, Iterable) else []
    for name, folder in _subdirs(portion):
        changed = _link(f"{package}.{name}", inner, site_dir, folder, first) or changed
    return changed


def link_namespaces(site_dir: str, *, first: bool = True) -> bool:
    """
    Let imported namespace packages find their parts in `site_dir`; whether one did not before.

    `site_dir` is a directory a Project added to `sys.path`. Its parts
    come first if `first` (else last), as on `sys.path`. A package that
    isn't imported yet finds them by itself, when it is imported. One
    that would then put them last is imported here (its `__init__` file
    only declares the namespace), so that the Project's version of what
    is in it wins then too.
    """
    changed = False
    for name, folder in _subdirs(site_dir):
        locations = [entry or os.curdir for entry in sys.path]
        changed = _link(name, locations, site_dir, folder, first) or changed
    return changed


def unlink_namespaces(site_dirs: Iterable[str]) -> None:
    """
    Take the parts in `site_dirs` out of every imported namespace package.

    Called when a Project's directories have left `sys.path`. That is
    what `link_namespaces()` added, and what Python or a `.pth` file did
    (a namespace package imported while the Project was active has the
    Project's part too). An ordinary package imported from `site_dirs`
    keeps its directory, as every module that is imported stays usable.
    """
    gone = tuple(os.path.join(site_dir, "") for site_dir in site_dirs)
    if not gone:
        return
    for module, original, linked in reversed(_replaced):
        if _module_attribute(module, "__path__") is linked:
            module.__path__ = original
    _replaced.clear()
    for module in list(sys.modules.values()):
        if not isinstance(module, ModuleType):
            continue
        path = _module_attribute(module, "__path__")
        if not isinstance(path, list):
            continue
        kept = [entry for entry in path if not str(entry).startswith(gone)]
        if len(kept) == len(path):
            continue
        file = _module_attribute(module, "__file__")
        if isinstance(file, str) and file.startswith(gone) and _init_kind(file) != "shared":
            continue
        path[:] = kept
