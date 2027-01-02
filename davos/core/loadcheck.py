"""
Checks that a smuggle imported what davos installed, or found installed already.

Python imports a module from the first place that has it. That need not
be where the smuggled version is: a package imported from elsewhere may
only know its own directory, and the notebook's folder may have a module
of the same name. `davos.core.namespaces` puts the Project first wherever
it can. `find_misload()` finds what is left, so that no other version is
returned without a word.

It compares what is smuggled and the modules imported by that smuggle.
For a package that it only depends on, and that was imported before,
`required_dists()` says which versions will do. Two copies of the same
version are told apart here only for editable installs (`find_other_checkout()`);
for what a VCS, URL or path requirement asks for, the engine does it before
the import (`davos.core.installers.sources`).
"""

from __future__ import annotations

import inspect
import json
import os
import re
import sys
from collections.abc import Collection, Iterable, Iterator, Sequence
from importlib.metadata import Distribution, distributions
from types import ModuleType
from typing import NamedTuple
from urllib.parse import urlsplit
from urllib.request import url2pathname

from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from davos.core.installers.base import (
    name_and_version,
    requirements_of,
    same_version,
    version_in,
    versions_in,
)
from davos.core.namespaces import is_shared_init, module_attribute, module_file, owners

__all__ = [
    "Misload",
    "OtherCheckout",
    "file_exists",
    "find_misload",
    "find_other_checkout",
    "gone_file",
    "required_dists",
    "requirements_met",
]


class Misload(NamedTuple):
    """A module that was not imported from the version davos installed or found."""

    module: str
    #: the file it was imported from
    file: str
    #: the distribution it should come from, and at which version
    dist: str
    wanted: str
    #: the version of `dist` that `file` is from (`None`: `file` is not from `dist`)
    found: str | None
    #: whether the wanted version has no such module at all
    missing: bool


class OtherCheckout(NamedTuple):
    """A module that was imported from another copy than the Project's editable install."""

    module: str
    #: the file it was imported from
    file: str
    #: the distribution, and the directory the Project's editable install is of
    dist: str
    checkout: str


def required_dists(
    dist: str, extras: Iterable[str], dirs: Sequence[str]
) -> Iterator[tuple[str, SpecifierSet]]:
    """
    What `dist` needs, and what that needs in turn, as installed in `dirs`.

    Each is a distribution (canonical name) and the versions allowed by
    one that needs it, so a distribution can come more than once.
    """
    waiting = [(dist, tuple(extras))]
    seen = set(waiting)
    while waiting:
        name, wanted_extras = waiting.pop()
        found = (d for d in distributions(name=name, path=list(dirs)) if name_and_version(d))
        for line in requirements_of(next(found, None)):
            try:
                req = Requirement(line)
            except InvalidRequirement:
                continue
            if req.marker is not None and not any(
                req.marker.evaluate({"extra": extra}) for extra in ("", *wanted_extras)
            ):
                continue
            needed = (canonicalize_name(req.name), tuple(sorted(req.extras)))
            yield needed[0], req.specifier
            if needed not in seen:
                seen.add(needed)
                waiting.append(needed)


def requirements_met(dist: str, extras: Iterable[str], dirs: Sequence[str]) -> bool:
    """Whether all that `dist` needs (with `extras`) is installed in `dirs`, as needed."""
    there = versions_in(dirs)
    for name, allowed in required_dists(dist, extras, dirs):
        try:
            if name not in there or not allowed.contains(Version(there[name]), prereleases=True):
                return False
        except InvalidVersion:
            return False
    return True


class _Copy:    # pylint: disable=too-few-public-methods
    """An installed copy of a distribution."""

    def __init__(self, dist: Distribution, version: str) -> None:
        self.version = version
        self.root = os.path.realpath(str(dist.locate_file("")))
        try:
            self._record = dist.read_text("RECORD") or ""
        except (OSError, ValueError):
            self._record = ""
        #: whether its list of files has its modules (not if it is an editable install)
        self.lists_modules = bool(self._record) and "__editable__" not in self._record
        self._tops: dict[str, bool] = {}

    def has(self, name: str) -> bool:
        """Whether it records having installed module or package `name`."""
        top, _, _ = name.partition(".")
        if top not in self._tops:  # (quick, and mostly false)
            self._tops[top] = f"{top}/" in self._record or f"{top}." in self._record
        if not self._tops[top]:
            return False
        path = re.escape(name.replace(".", "/"))
        found: list[str] = re.findall(
            rf'^"?{path}(?:/__init__)?(\.[^/,"\n]+)', self._record, flags=re.MULTILINE
        )
        return any(inspect.getmodulename(f"x{suffix}") == "x" for suffix in found)


def _copies(canonical: str, dirs: Iterable[str]) -> list[_Copy]:
    """The copies of distribution `canonical` in `dirs`, in that order."""
    found = []
    for folder in dict.fromkeys(dirs):
        for dist in distributions(name=canonical, path=[folder]):
            known = name_and_version(dist)
            if known is not None and canonicalize_name(known[0]) == canonical:
                found.append(_Copy(dist, known[1]))
    return found


def _wanted_version(copies: Sequence[_Copy], specifier: SpecifierSet | None) -> str | None:
    """The version of the first of `copies` that satisfies `specifier` (`None` if none does)."""
    for copy in copies:
        try:
            if specifier is None or specifier.contains(Version(copy.version), prereleases=True):
                return copy.version
        except InvalidVersion:
            continue
    return None


class _Imported(NamedTuple):
    """Where an imported module is from."""

    file: str
    #: the directory it was found in (as on `sys.path`), without symbolic links
    root: str

    @property
    def shared(self) -> bool:
        """Whether it only declares a namespace package: each of its distributions has it."""
        return is_shared_init(self.file)


def _imported(name: str, real: dict[str, str]) -> _Imported | None:
    """
    Where module `name` was imported from.

    `None` if that is not known, or if its file has another name: some
    packages put a module of another package in the place of their own.
    """
    module = sys.modules.get(name)
    file = module_attribute(module, "__file__") if isinstance(module, ModuleType) else None
    if not isinstance(file, str):
        return None
    folder, filename = os.path.split(file)
    stem = inspect.getmodulename(filename)
    if stem is None:
        return None
    where = folder if stem == "__init__" else os.path.join(folder, stem)
    tail = os.sep + name.replace(".", os.sep)
    if not where.endswith(tail):
        return None
    root = where[:-len(tail)] or os.sep
    if root not in real:
        real[root] = os.path.realpath(root)
    return _Imported(file, real[root])


def _ancestors(name: str) -> list[str]:
    """`name` and the packages it is in, the outermost first."""
    parts = name.split(".")
    return [".".join(parts[:end]) for end in range(1, len(parts) + 1)]


def file_exists(file: str) -> bool:
    """Whether a module's `__file__` exists, or the zip file it is in (`<zip file>/<module>.py`)."""
    if os.path.exists(file):
        return True
    while (parent := os.path.dirname(file)) != file:
        file = parent
        if os.path.exists(file):
            return os.path.isfile(file)
    return False


def gone_file(module: ModuleType, folder: str | os.PathLike[str]) -> str | None:
    """The file in `folder` that `module` was imported from, if it doesn't exist any more."""
    file = module_attribute(module, "__file__")
    if not isinstance(file, str) or file_exists(file):
        return None
    inside = os.path.realpath(file).startswith(os.path.join(os.path.realpath(folder), ""))
    return file if inside else None


def find_misload(  # pylint: disable=too-many-arguments
    name: str,
    dist: str,
    specifier: SpecifierSet | None,
    *,
    visible: Sequence[str],
    own: Sequence[str],
    planned: Collection[str] | None,
    new: Collection[str],
) -> Misload | None:
    """
    The first module that was imported from somewhere else than it should be, if any.

    Parameters
    ----------
    name : str
        What was smuggled.
    dist : str
        The distribution its onion comment names (canonical).
    specifier : SpecifierSet, optional
        The versions of it the onion comment allows.
    visible : sequence of str
        The directories whose packages count as installed.
    own : sequence of str
        Those davos installs into.
    planned : collection of str, optional
        The distributions in `own` to compare besides `dist`: all
        of them if `None`.
    new : collection of str
        The modules imported by this smuggle.
    """
    real: dict[str, str] = {}
    chain = _ancestors(name)
    imported = {}
    for module in (*chain, *sorted(set(new) - set(chain))):
        if module.partition(".")[0] not in sys.stdlib_module_names:
            found = _imported(module, real)
            if found is not None:
                imported[module] = found
    copies = _copies(dist, visible)
    right: list[_Copy] = []
    wanted = _wanted_version(copies, specifier)
    if wanted is not None:
        right = [copy for copy in copies if same_version(copy.version, wanted)]
        # (setuptools' startup shim can be another version's: see `_startup_hooks()` in the engine)
        misload = _requested_misload(dist, right, {
            module: found for module, found in imported.items()
            if module in chain or not _continues(module, dist, found.root, new)
        })
        if misload is not None:
            return misload
    # what was smuggled can belong to a distribution the named one depends on
    smuggled = next((module for module in reversed(chain) if module in imported), None)
    if smuggled is not None and not any(copy.has(smuggled) for copy in right):
        new = {*new, smuggled}
    site_dirs = [os.path.realpath(folder) for folder in visible]
    others = {
        module: found for module, found in imported.items()
        if module in new and not _is_private(found.root, site_dirs)
    }
    return _other_misload(others, own, planned, smuggled, new)


def _checkout_of(dist: Distribution) -> str | None:
    """The directory `dist` is an editable install of (`None` if it isn't one)."""
    try:
        document: object = json.loads(dist.read_text("direct_url.json") or "null")
    except (OSError, ValueError):
        return None
    if not isinstance(document, dict):
        return None
    url, info = document.get("url"), document.get("dir_info")
    if not isinstance(url, str) or not isinstance(info, dict) or info.get("editable") is not True:
        return None
    parts = urlsplit(url)
    return os.path.realpath(url2pathname(parts.path)) if parts.scheme == "file" else None


def find_other_checkout(
    name: str,
    dists: Iterable[str],
    *,
    visible: Sequence[str],
    own: Sequence[str],
    new: Collection[str],
) -> OtherCheckout | None:
    """
    The first module that should be from an editable install in `own`, but is from another copy.

    That copy is beside davos (in a directory of `visible` that isn't in
    `own`), often at the same version: another checkout, or an ordinary
    install. Looked at are `dists` (canonical names), and of the modules
    `name`, what it is in, and those in `new`.
    """
    elsewhere = [folder for folder in visible if folder not in own]
    imported: dict[str, _Imported | None] = {}
    for canonical in dict.fromkeys(dists):
        dist = next(iter(distributions(name=canonical, path=list(own))), None)
        checkout = _checkout_of(dist) if dist is not None else None
        if checkout is None:
            continue
        # where each copy has its modules, and the copy itself if it lists them
        places: dict[str, _Copy | None] = {checkout: None}
        for other in distributions(name=canonical, path=elsewhere):
            other_known = name_and_version(other)
            if other_known is not None and canonicalize_name(other_known[0]) == canonical:
                folder = _checkout_of(other)
                copy = _Copy(other, other_known[1])
                places.setdefault(folder or copy.root, None if folder else copy)
        if len(places) == 1:
            continue
        imported = imported or {
            module: _imported(module, {}) for module in (*_ancestors(name), *sorted(new))
        }
        for module, found in imported.items():
            if found is None:
                continue
            file = os.path.realpath(found.file)
            # (one can be inside another: a worktree, or a virtual environment)
            inside = [place for place in places if file.startswith(os.path.join(place, ""))]
            place = max(inside, key=len, default=checkout)
            listed = places[place]
            if place != checkout and (listed is None or listed.has(module)):
                return OtherCheckout(module, found.file, canonical, checkout)
    return None


def _is_private(root: str, site_dirs: Sequence[str]) -> bool:
    """Whether `root` is inside a package, which has its own copies there (`setuptools/_vendor`)."""
    return root not in site_dirs and any(
        root.startswith(os.path.join(folder, "")) for folder in site_dirs
    )


def _requested_misload(
    dist: str, right: Sequence[_Copy], imported: dict[str, _Imported]
) -> Misload | None:
    """The first of `imported` that is a module of `dist`, but not from a copy in `right`."""
    wanted = right[0].version
    roots = {copy.root for copy in right}
    at_root: dict[str, list[_Copy]] = {}
    for module, (file, root) in imported.items():
        if root in roots:
            continue
        if root not in at_root:
            at_root[root] = _copies(dist, [root])
        there = at_root[root]
        if any(same_version(copy.version, wanted) for copy in there):
            continue
        has = any(copy.has(module) for copy in right)
        other = next((copy for copy in there if copy.has(module)), None)
        if (has or other is not None) and not imported[module].shared:
            missing = not has and all(copy.lists_modules for copy in right)
            found = other or (there[0] if there else None)
            return Misload(module, file, dist, wanted, found.version if found else None, missing)
    return None


def _other_misload(
    imported: dict[str, _Imported],
    own: Sequence[str],
    planned: Collection[str] | None,
    smuggled: str | None,
    new: Collection[str],
) -> Misload | None:
    """The first of `imported` that a distribution in `own` has too, at another version."""
    own_roots = {os.path.realpath(folder) for folder in own}
    tops: dict[tuple[str, str], bool] = {}
    for module, (file, root) in imported.items():
        if root in own_roots:
            continue
        for folder in own:
            top = module.partition(".")[0]
            if (folder, top) not in tops:
                tops[folder, top] = (
                    os.path.isdir(os.path.join(folder, top)) or module_file(folder, top) is not None
                )
            file_there = module_file(folder, module) if tops[folder, top] else None
            if file_there is None or imported[module].shared:
                continue
            for dist in sorted(owners(folder, file_there)):
                wanted, found = version_in(folder, dist), version_in(root, dist)
                if (
                    wanted is None or found is None or same_version(wanted, found)
                    or (planned is not None and dist not in planned)
                ):
                    continue
                if module != smuggled and _continues(module, dist, root, new):
                    continue
                return Misload(module, file, dist, wanted, found, False)
    return None


def _continues(module: str, dist: str, root: str, new: Collection[str]) -> bool:
    """
    Whether `module` belongs to a package of `dist` that was imported from `root` before.

    The rest of such a package must come from there too.
    """
    above = [name for name in _ancestors(module)[:-1] if name not in new]
    found = [(name, _imported(name, {})) for name in above]
    return any(
        place is not None and place.root == root and not place.shared
        and any(copy.has(name) for copy in _copies(dist, [root]))
        for name, place in found
    )
