"""
"Project" system for isolating smuggled dependencies.

This module implements davos's "Project" scheme for isolating packages
smuggled in a davos-enhanced notebook or script from the main Python
environment, as well as from those smuggled in other notebooks and
scripts. A davos Project is a real virtual environment (or, when davos
runs on a conda Python with conda or mamba available, a conda
environment), with a few differences from one you'd set up yourself:
    - davos projects do not need to be set up, activated, or deactivated
      manually; they are automatically created and used when
      davos-enhanced notebooks and scripts are run. A Project's
      environment is created lazily, the first time a package has to be
      installed into it (never at import).
    - davos projects *extend*, rather than replace, the main Python
      environment: a `_davos_parent.pth` file in the Project's
      site-packages directory lists the site-packages directories of the
      interpreter running davos, so the Project's own interpreter (and
      every installer davos runs against it) sees the main environment's
      packages. Projects contain only the dependencies of davos-enhanced
      notebooks that are not already satisfied by the main environment.
    - the active Project's site-packages directory is prepended to
      `sys.path` of the running interpreter, so its package versions
      take precedence over the main environment's.
All davos projects are stored in `davos.DAVOS_PROJECT_DIR`
(`$DAVOS_HOME/projects/`, by default `~/.davos/projects/`). A Project
with a simple name (e.g., "my-project") lives in a directory of that
name; a Project named for a notebook or script path lives in a
directory named `<file name, at most 40 characters>-<16 hex digits of
the SHA-256 of the full path>` (see `project_dirname()`), so long paths
never exceed the file system's limits. Each Project's directory holds
its environment (`env/`) and a metadata file (`davos-project.json`)
recording the Project's full name, the davos version, the environment
kind ("venv" or "conda"), the Python version and the parent interpreter
it was created with, and the tool that created it. Directories made by
earlier davos versions (named for the whole path, with each path
separator replaced by "___", and without a name in their metadata) keep
working where they are. By default, each
davos-enhanced notebook will create and use a notebook-specific project
named for the path to the notebook file (scripts: the script's path).
Any packages (or specific package versions) smuggled in that notebook
that are not already available in the main Python environment will be
installed into and loaded from the project's environment (along with any
dependencies of those packages not already available in the main
environment). This way, davos automatically ensures all smuggled
packages and specific package versions are available at runtime without
altering the main Python environment.

davos projects can also be shared by multiple notebooks. The project
used by the current notebook can be accessed and set via the
`davos.project` (or `davos.config.project`) attribute. When accessed,
the value of `davos.project` will always be a
`davos.core.project.ConcreteProject` instance, but the attribute can
also be assigned either a `str` or `pathlib.Path`, which will be
converted to a `ConcreteProject` internally on assignment. The same
project can be used by multiple notebooks simply by setting
`davos.project` to the same value at the top of each one. While
notebook-specific projects are typically (and by default) named for the
notebook's path, notebook-agnostic projects can be given arbitrary names
(that are not file paths), e.g., `davos.project = "my-project"`.

A Project is tied to the Python minor version that created it: opened
from a different minor version, its packages are not used (with a
`RuntimeWarning`) and installing into it raises
`ProjectEnvironmentError`. Renaming a Project moves its directory;
console-script shebangs inside the environment still point to the old
location (a known limitation).
"""


# pylint: disable=too-many-lines
# (the Project class and the name helpers together exceed pylint's
# 1000-line default)
import atexit
import contextlib
import errno
import functools
import hashlib
import importlib
import json
import os
import platform
import re
import shutil
import site
import stat
import subprocess
import sys
import tempfile
import unicodedata
import warnings
from importlib.machinery import PathFinder
from importlib.metadata import PackageNotFoundError, distributions, version
from os.path import expandvars
from pathlib import Path

from packaging.utils import canonicalize_name

from davos import config
from davos.core.children import share_project, stop_sharing, take_inherited
from davos.core.core import prompt_input
from davos.core.exceptions import (
    DavosProjectError,
    InstallerError,
    ProjectEnvironmentError,
    warn_safely
)
from davos.core.installers.base import (
    PARENT_PTH,
    InstallTarget,
    conda_python_version,
    installer_env,
    linked_parent_paths,
    name_and_version,
    same_path
)
from davos.core.loadcheck import file_exists
from davos.core.namespaces import link_namespaces, module_attribute, unlink_namespaces
from davos.core.notebook_path import get_notebook_path, non_notebook_session
from davos.core.process import run_command


__all__ = [
    'DAVOS_CONFIG_DIR',
    'DAVOS_PROJECT_DIR',
    'Project',
    'default_project_name',
    'get_notebook_path',
    'get_project',
    'project_dirname',
    'prune_projects',
    'use_default_project'
]


# non-empty once the notebook-lookup fallback warning has been shown
_FALLBACK_WARNED = []

# absolute path that can never be created (its parent, `os.devnull`, is
# not a directory); used as DAVOS_CONFIG_DIR when there is no home
NO_HOME_DIR = Path(os.devnull, 'davos-home-unavailable')

# the end of every message that advises to set DAVOS_HOME
DAVOS_HOME_ADVICE = (
    "davos reads DAVOS_HOME only when it is imported: restart the kernel (or "
    "Python) and set it before `import davos`."
)


def _davos_config_dir():
    """
    Locate davos's config directory without ever raising.

    `DAVOS_HOME` wins if set (the home directory is then consulted only
    for a `~` or `~user` at its start, which no shell has expanded when
    it was set in a kernel spec or from Python). Else `~/.davos`. If a
    home directory that is needed can't be resolved, warn and return
    `NO_HOME_DIR`, a path *inside* `os.devnull` (e.g.
    `/dev/null/davos-home-unavailable`). That path is absolute and can
    never be created (its parent is not a directory, so every `mkdir`
    fails with `NotADirectoryError`), which keeps the constant a `Path`
    without ever writing to a shared or guessable location; the first
    install reports the problem.
    """
    davos_home = os.environ.get('DAVOS_HOME')
    if davos_home:
        davos_home = os.path.expanduser(davos_home)
        if davos_home.startswith('~'):
            # (left as it is: no such user, or no home directory)
            warn_safely(
                f"davos could not find the home directory that DAVOS_HOME "
                f"({davos_home!r}) starts with, so it has no place to keep its "
                "projects. Set the DAVOS_HOME environment variable to the full "
                "path of a writable directory; installing packages will fail "
                f"until then. {DAVOS_HOME_ADVICE}",
                category=UserWarning
            )
            return NO_HOME_DIR
        try:
            # a relative one is meant from where davos was imported, also
            # after the notebook or script changes its working directory
            return Path(davos_home).absolute()
        except OSError:
            # (the working directory was deleted)
            return Path(davos_home)
    try:
        return Path.home() / '.davos'
    except (RuntimeError, KeyError, OSError) as e:
        warn_safely(
            f"davos could not determine your home directory ({e}), so it has "
            "no place to keep its projects. Set the DAVOS_HOME environment "
            "variable to a writable directory; installing packages will fail "
            f"until then. {DAVOS_HOME_ADVICE}",
            category=UserWarning
        )
        return NO_HOME_DIR


# the value DAVOS_CONFIG_DIR was made from
_DAVOS_HOME_AT_IMPORT = os.environ.get('DAVOS_HOME')
DAVOS_CONFIG_DIR = _davos_config_dir()
DAVOS_PROJECT_DIR = DAVOS_CONFIG_DIR.joinpath('projects')
# what child processes run to see the active Project (`davos.core.children`)
_CHILDREN_DIR = DAVOS_CONFIG_DIR.joinpath('child-processes')
PATHSEP = os.sep               # '/' for Unix, '\' for Windows
PATHSEP_REPLACEMENT = "___"    # safe replacement for os.sep in dir name
ENV_DIRNAME = 'env'
METADATA_FILENAME = 'davos-project.json'
# held (exclusively) while a Project's environment is created, or its
# directory moved or deleted
LOCK_FILENAME = '.davos-project.lock'
# how often `ensure_env()` creates a Project directory that other processes
# delete before it is locked
_LOCK_TRIES = 100
# what creating a file or directory can fail with when another process deletes
# the directory in the same moment: `mkdir(exist_ok=True)` finds it, then
# doesn't (EEXIST); macOS opens no file in a directory being deleted (EINVAL)
_DELETED_ERRNOS = frozenset({errno.ENOENT, errno.EEXIST, errno.EINVAL})
# what `flock` fails with on a file system without locks (e.g. Lustre mounted
# without `flock`: ENOSYS; NFS without a lock service: ENOLCK)
_NO_LOCKS_ERRNOS = frozenset({errno.ENOSYS, errno.ENOLCK, errno.ENOTSUP, errno.EOPNOTSUPP})
RUNNING_PYTHON = f'{sys.version_info.major}.{sys.version_info.minor}'
# removed from the environment of `python -m venv` (which also runs
# with `-I`): on macOS it changes the interpreter the venv points to
_VENV_DROP_ENV = ('__PYVENV_LAUNCHER__',)
# `uv venv`-only variables, dropped in addition to uv's location-steering
# ones: they would seed pip/setuptools into, or clear, the environment
_UV_VENV_DROP_ENV = ('UV_VENV_SEED', 'UV_VENV_CLEAR')
_SHORT_VERSION_RE = re.compile(r'\s*(\d+)\.(\d+)')
# conda rewrites the build prefix inside binaries (e.g. libpython) to the
# environment's prefix in a 255-byte placeholder; a longer prefix fails
# with `PaddingError` after the whole solve and download
CONDA_MAX_PREFIX_BYTES = 255
# D1: a notebook/script Project's directory is `<stem>-<digest>`
_STEM_MAX_CHARS = 40
_DIGEST_HEX_CHARS = 16
_STEM_UNSAFE_RE = re.compile(r'[^A-Za-z0-9._-]')
# used when the file system does not say how long a file name may be
_DEFAULT_NAME_MAX = 255
# modules that a Project's `.pth` files imported when it was activated (e.g.
# setuptools' `_distutils_hack`, and the finder of an editable install)
_PTH_MODULES = set()


def _short_version(version_str):
    """`'3.11.4'` (or `'3.11'`) -> `'3.11'`; `None` if unreadable."""
    match = _SHORT_VERSION_RE.match(version_str)
    if match is None:
        return None
    return f'{match.group(1)}.{match.group(2)}'


def _davos_version():
    """The installed davos version (`'0.0.0+unknown'` if not installed)."""
    try:
        return version('davos')
    except PackageNotFoundError:
        return '0.0.0+unknown'


def _atomic_write(path, text):
    """
    Replace the file at `path` with `text`, atomically.

    The text goes to a new temporary file next to `path` (created
    exclusively, so an existing file or link there is never written
    through), which then replaces `path` (a link at `path` is replaced
    itself, never its target).
    """
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f'.{path.name}.', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as tmp_file:
            tmp_file.write(text)
        os.replace(tmp_name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def _create_name_metadata(metadata_file, name):
    """
    Create name-only metadata (`{"name": name}`) at `metadata_file`, never replacing a file.

    The text goes to a temporary file that is then hard-linked into
    place (fails if anything is there), so another process's metadata
    is never overwritten and no reader sees a partial file. Where hard
    links aren't supported, the file is created with `O_EXCL`.

    Raises
    ------
    FileExistsError
        If `metadata_file` exists (it is left as it is).
    """
    text = json.dumps({'name': name}, indent=2) + '\n'
    fd, tmp_name = tempfile.mkstemp(
        dir=metadata_file.parent, prefix=f'.{metadata_file.name}.', suffix='.tmp'
    )
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as tmp_file:
            tmp_file.write(text)
        try:
            os.link(tmp_name, metadata_file)
        except FileExistsError:
            raise
        except OSError:
            # no hard links on this file system
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
            with os.fdopen(os.open(metadata_file, flags, 0o644), 'w', encoding='utf-8') as f:
                f.write(text)
    finally:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)


class _LockError(OSError):
    """A Project directory's lock file can't be opened or locked (no other process holds it)."""

    # the file system has no locks
    no_locks = False
    # what is wrong, for the user
    reason = ''

    @classmethod
    def from_error(cls, error, lock_path, opened):
        """For `error`, raised by opening the file, or (`opened`) by locking it."""
        self = cls(error.errno, error.strerror, str(lock_path))
        self.no_locks = opened and error.errno in _NO_LOCKS_ERRNOS
        if self.no_locks:
            self.reason = (
                f"the file system of {lock_path.parent} doesn't support file locks, "
                f"which davos needs ({error.strerror})"
            )
        else:
            self.reason = (
                f"the lock file {lock_path} can't be {'locked' if opened else 'opened'} "
                f"({error.strerror})"
            )
        return self


@contextlib.contextmanager
def _exclusive_lock(lock_path, wait=True):
    """
    Hold the exclusive lock of a Project directory, the file `lock_path` in it.

    It is held while the Project's environment is created and while its
    directory is moved or deleted. The file is created if missing, never
    through a link. The operating system releases the lock when its
    holder exits, so a crashed process never leaves a stale lock behind
    (only the file, which means nothing by itself).

    A directory is deleted together with its lock file, so the lock
    counts only if the file is still at `lock_path` once it is locked:
    two processes never hold the locks of two different files there.

    Raises
    ------
    BlockingIOError
        If `wait` is `False` and another process holds the lock.
    FileNotFoundError
        If the directory is not there, or was deleted or moved while
        this process waited.
    _LockError
        If the file can't be opened or locked.
    """
    flags = os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0)
    try:
        fd = os.open(lock_path, flags, 0o644)
    except FileNotFoundError:
        raise
    except OSError as e:
        raise _LockError.from_error(e, lock_path, opened=False) from e
    try:
        if os.name == 'nt':
            import msvcrt    # pylint: disable=import-error
            while True:
                try:
                    msvcrt.locking(fd, msvcrt.LK_LOCK if wait else msvcrt.LK_NBLCK, 1)
                    break
                except OSError as e:
                    if not wait:
                        raise BlockingIOError(errno.EAGAIN, 'locked', str(lock_path)) from e
                    # LK_LOCK gives up after ~10 seconds; keep waiting
                    continue
            try:
                yield
            finally:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            try:
                fcntl.flock(fd, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise
            except OSError as e:
                raise _LockError.from_error(e, lock_path, opened=True) from e
            try:
                # (raises `FileNotFoundError` if nothing is there)
                if not os.path.samestat(os.fstat(fd), os.lstat(lock_path)):
                    raise FileNotFoundError(errno.ENOENT, 'replaced while waiting', str(lock_path))
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _check_project_location(project_dir, safe_name):
    """
    Refuse a project directory that is not a real directory in `DAVOS_PROJECT_DIR`.

    Called before davos creates, changes or deletes anything of a
    Project: through a symbolic link (or a junction, or a path that
    otherwise resolves elsewhere) it would write or delete outside
    `DAVOS_PROJECT_DIR`.

    Raises
    ------
    davos.core.exceptions.ProjectEnvironmentError
        If `project_dir` is a symbolic link or does not resolve to
        `<DAVOS_PROJECT_DIR resolved>/<safe_name>`.
    """
    if project_dir.is_symlink():
        raise ProjectEnvironmentError(
            f"{project_dir} is a symbolic link; davos creates, changes and "
            f"deletes Projects only as real directories inside "
            f"{DAVOS_PROJECT_DIR}. Remove the link and try again."
        )
    expected = DAVOS_PROJECT_DIR.resolve() / safe_name
    resolved = project_dir.resolve()
    if resolved != expected:
        raise ProjectEnvironmentError(
            f"{project_dir} resolves to {resolved}, not to {expected}; davos "
            "never creates, changes or deletes anything outside "
            f"{DAVOS_PROJECT_DIR}."
        )


def _delete_path(path):
    """Delete the file, link (not its target) or directory tree at `path`."""
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def _delete_project_dir(project_dir, only_unused=False):
    """
    Delete a Project directory, never while another process holds its lock.

    With `only_unused`, only if nothing in it has to be kept (see
    `_dir_is_unused()`), which is checked with the lock held. The
    metadata goes after everything else, so a deletion that fails or is
    interrupted leaves a directory that is still known by its name.
    Another process may start to use the directory again as soon as its
    lock file is gone: then the directory stays, with its name.

    The caller has made sure that `project_dir` is a real directory in
    `DAVOS_PROJECT_DIR` (`_check_project_location()`) and not the running
    interpreter's (`_holds_running_python()`).

    Raises
    ------
    BlockingIOError
        If another process holds the lock (nothing is deleted).
    OSError
        If something can't be deleted (`FileNotFoundError` if the
        directory is not there).
    """
    metadata_file = project_dir.joinpath(METADATA_FILENAME)
    lock_path = project_dir.joinpath(LOCK_FILENAME)
    if not only_unused and os.path.lexists(lock_path) and not _is_regular_file(lock_path):
        # nobody can hold that one
        _delete_path(lock_path)
    with _exclusive_lock(lock_path, wait=False):
        if only_unused:
            if not _dir_is_unused(project_dir):
                return
            entries = [project_dir.joinpath('.DS_Store')]
        else:
            entries = [
                entry for entry in project_dir.iterdir()
                if entry.name not in (METADATA_FILENAME, LOCK_FILENAME)
            ]
        for entry in entries:
            _delete_path(entry)
        name = _metadata_name(project_dir)
        _delete_path(metadata_file)
        if os.name != 'nt':
            lock_path.unlink()
    if os.name == 'nt':
        # an open file can't be deleted there (nor one another process
        # has opened meanwhile)
        with contextlib.suppress(PermissionError):
            lock_path.unlink(missing_ok=True)
    try:
        project_dir.rmdir()
    except OSError as e:
        # another process put something there meanwhile: the directory
        # keeps its name (unless that process wrote one)
        if name is not None:
            with contextlib.suppress(OSError):
                _create_name_metadata(metadata_file, name)
        if e.errno not in (errno.ENOTEMPTY, errno.EEXIST):
            raise


def _remove_dir_if_empty(dirpath):
    """
    Remove `dirpath` if it is an unused real Project directory.

    Unused: nothing in it but a `.DS_Store` file, metadata holding only
    the Project's name and a lock file that no process holds (see
    `_dir_is_unused()`).
    """
    if dirpath.is_symlink() or not dirpath.is_dir() or not _dir_is_unused(dirpath):
        return
    # (e.g. another process is creating the environment)
    with contextlib.suppress(OSError):
        _delete_project_dir(dirpath, only_unused=True)


def _imported_files(project_dir):
    """
    `(top-level name, file)` of each module imported from a file that is now in `project_dir`.

    Without what its `.pth` files import (`_PTH_MODULES`). The folders
    decide, not how their paths are spelled: after a rename that only
    changes case, `__file__` has the old spelling. A link in the Project
    counts as in it, wherever it leads.
    """
    @functools.cache
    def in_project(folder):
        parent = os.path.dirname(folder)
        return same_path(folder, project_dir) or (parent != folder and in_project(parent))

    found = set()
    # (a copy of the items: another thread may be importing)
    for name, module in list(sys.modules.items()):
        name = name.partition('.')[0]
        file = module_attribute(module, '__file__')
        if (
                name not in _PTH_MODULES and isinstance(file, str)
                and any(in_project(os.path.dirname(path(file)))
                        for path in (os.path.abspath, os.path.realpath))
                and file_exists(file)
        ):
            found.add((name, file))
    return found


def _warn_imported(name, files, done):
    """Warn if any of `files` (see `_imported_files()`) are gone: Project `name`'s were `done`."""
    imported = {module_name for module_name, file in files if not file_exists(file)}
    if imported:
        warn_safely(
            f"The files of Project {name!r} were {done}, and what was imported from them may "
            f"stop working: {', '.join(sorted(imported))}. Restart the interpreter before "
            "using it again.",
            stacklevel=3  # the caller of `remove()` or `rename()`
        )


def _holds_running_python(directory):
    """
    Whether the environment of the interpreter running davos is `directory` or inside it.

    Its environment (`sys.prefix`) and the one that was made from
    (`sys.base_prefix`, e.g. a conda Project's for a venv made with the
    Project's Python): davos never deletes, moves or rebuilds either.
    """
    for prefix in (sys.prefix, sys.exec_prefix, sys.base_prefix, sys.base_exec_prefix):
        path = Path(prefix).resolve()
        if any(same_path(parent, directory) for parent in (path, *path.parents)):
            return True
    return False


def _conda_creator():
    """
    The conda-like tool that creates conda Projects.

    Returns
    -------
    tuple of (str, pathlib.Path) or None
        `('conda', <exe>)` or `('mamba', <exe>)` for the first usable
        one, `None` if neither is usable.
    """
    from davos.core.installers import get_installer
    from davos.core.installers.conda import find_conda
    for flavor in ('conda', 'mamba'):
        if get_installer(flavor).available():
            exe = find_conda(flavor)
            if exe is not None:
                return flavor, exe
    return None


def _planned_env_kind():
    """
    The kind of environment a new Project gets.

    `"conda"` iff the running interpreter is a conda Python and conda or
    mamba is available; otherwise `"venv"`.
    """
    if Path(sys.prefix, 'conda-meta').is_dir() and _conda_creator() is not None:
        return 'conda'
    return 'venv'


def _parent_site_dirs():
    """
    The running interpreter's site-packages directories.

    These are the lines of a Project's `_davos_parent.pth`:
    `site.getsitepackages()`, plus `site.getusersitepackages()` when the
    user site is enabled and exists. Only absolute single-line paths are
    kept, so no line can be read as an `import` line.
    """
    dirs = list(site.getsitepackages())
    if site.ENABLE_USER_SITE:
        user_site = site.getusersitepackages()
        if os.path.isdir(user_site):
            dirs.append(user_site)
    return [
        d for d in dict.fromkeys(dirs)
        if d and os.path.isabs(d) and '\n' not in d and '\r' not in d
    ]


def _unusable_home_message(path, error):
    """Text of the `ProjectEnvironmentError` for an unusable `DAVOS_HOME`."""
    if DAVOS_CONFIG_DIR == NO_HOME_DIR:
        davos_home = _DAVOS_HOME_AT_IMPORT
        reason = (
            f"davos could not find the home directory that DAVOS_HOME ({davos_home!r}) starts with"
            if davos_home else "davos could not determine your home directory"
        )
    else:
        reason = f"{type(error).__name__}: {error}"
    return (
        f"davos can't use {path} ({reason}). Set the DAVOS_HOME environment "
        "variable to a writable directory (currently "
        f"{DAVOS_CONFIG_DIR}). {DAVOS_HOME_ADVICE}"
    )


class ProjectChecker(type):
    """
    Metaclass that determines whether the object returned by the
    `Project` constructor will be a `ConcreteProject` or an
    `AbstractProject`.
    """

    def __call__(cls, name):
        cleaned_name, cls_to_init = _get_project_name_type(name)
        # `name` passed to __init__ is now a str: either a simple name
        # or a fully substituted path to a .ipynb file
        return type.__call__(cls_to_init, cleaned_name)


class Project(metaclass=ProjectChecker):
    """
    An isolated environment associated with a particular (set of)
    davos-enhanced notebook(s) or script(s).
    """

    def __init__(self, name):
        """
        Parameters
        ----------
        name : str or pathlib.Path
            Name of the project. This can be either a simple/general
            name (e.g., "my-project") or a valid path for a Jupyter
            notebook (the path doesn't have to exist, but must end in
            .ipynb). Relative paths, environment variables, symlinks,
            etc. are permitted in paths and will be resolved. Notebook
            paths may also be specified in the directory-name form of
            earlier davos versions (i.e., with '/' replaced by '___' and
            '.ipynb' removed).

        Raises
        ------
        davos.core.exceptions.DavosProjectError
            If the Project's directory (see `project_dirname()`) holds
            the metadata of a Project with another name.

        Notes
        -----
        The "Parameters" section above describes the valid types and
        formats that may be *passed* to the `Project` constructor to
        specify a path-based name. However, the `ProjectChecker`
        metaclass ensures that when the constructor is actually *run*,
        path-based `name`s will always be a string denoting an absolute
        path.
        """
        # checked before any attribute is set: `__del__` of an object
        # whose `__init__` raised must not touch the other Project's
        # directory
        safe_name = _project_folder(name)
        _check_folder_owner(name, safe_name)
        self.name = name
        # the directory's name: `project_dirname(name)`, or the directory
        # an earlier davos version made for this notebook/script
        self.safe_name = safe_name
        self.project_dir = DAVOS_PROJECT_DIR.joinpath(self.safe_name)
        self.env_dir = self.project_dir.joinpath(ENV_DIRNAME)
        self.metadata_file = self.project_dir.joinpath(METADATA_FILENAME)
        # eagerly create project dir since it's low-cost (the environment
        # inside it is created lazily, on first install). If this fails
        # (e.g., unusable DAVOS_HOME, already warned about on import),
        # the Project object must still exist so `import davos` never
        # raises; the first install reports the problem.
        try:
            self._claim_dir()
        except (OSError, ProjectEnvironmentError):
            pass
        # register atexit hook to remove project dir if empty
        atexit.register(cleanup_project_dir_atexit, self.project_dir)
        # whether this is the active Project (see `activate()`)
        self._active = False
        # `sys.path` entries added by `activate()`/`refresh_site()`,
        # removed by `deactivate()`
        self._added_paths = []
        # finders of its editable installs, on `sys.meta_path` as long
        self._editable_finders = []

    def __del__(self):
        """
        If the project directory (self.project_dir) is empty, remove it
        when the Project object's reference count drops to 0. Note that
        this can't be relied on, and specifically won't run if the
        Project's __repr__ has appeared in any notebook cell output,
        because IPython caches those outputs internally. The atexit hook
        registered in the constructor takes care of these cases.
         """
        # not set if `__init__` raised
        project_dir = self.__dict__.get('project_dir')
        if project_dir is None:
            return
        try:
            current = config.project
        except Exception:    # pylint: disable=broad-exception-caught
            # e.g. at interpreter shutdown; the atexit hook cleans up
            return
        if current is not None and current is not self and current.project_dir == project_dir:
            # another object for the active Project (e.g. from
            # `davos.all_projects`): its directory stays
            return
        _remove_dir_if_empty(project_dir)

    def __eq__(self, other):
        return type(self) is type(other) and self.name == other.name

    def __lt__(self, other):
        # needed for sorting
        if not isinstance(other, Project):
            return NotImplemented
        return self.name < other.name

    def __repr__(self):
        return f"Project({self.name!r})"

    # ------------------------------------------------------------------
    # environment layout
    # ------------------------------------------------------------------
    def _read_metadata(self):
        """The Project's metadata (`{}` if missing or unreadable)."""
        try:
            document = json.loads(self.metadata_file.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}
        return document if isinstance(document, dict) else {}

    def _write_metadata(self, metadata):
        """Atomically replace the Project's metadata file."""
        _atomic_write(self.metadata_file, json.dumps(metadata, indent=2) + '\n')

    def _claim_dir(self):
        """
        Create the Project directory if it is missing.

        A notebook/script Project's directory (`<stem>-<digest>`, which
        can't be read back as a name) gets metadata holding the
        Project's name right away; a simple name is its directory's name,
        and its metadata is written with the environment.
        """
        self.project_dir.mkdir(parents=False, exist_ok=True)
        if (
                self.safe_name != self.name and
                self.safe_name == project_dirname(self.name) and
                not self.metadata_file.exists()
        ):
            _check_project_location(self.project_dir, self.safe_name)
            # never replaces metadata another process just wrote
            with contextlib.suppress(FileExistsError):
                _create_name_metadata(self.metadata_file, self.name)

    @property
    def kind(self):
        """
        The kind of the Project's environment: `"venv"` or `"conda"`
        (from its metadata), or `None` before it is created.
        """
        kind = self._read_metadata().get('kind')
        return kind if kind in ('venv', 'conda') else None

    def _env_python_version(self):
        """
        The `X.Y` Python version of the Project's environment.

        Read from the environment itself (`pyvenv.cfg`, or the `python`
        record in `conda-meta`), so the site-packages path is the one
        that exists even if the metadata disagrees; else from the
        metadata; else the running interpreter's.
        """
        try:
            cfg_text = self.env_dir.joinpath('pyvenv.cfg').read_text(encoding='utf-8')
        except (OSError, ValueError):
            cfg_text = ''
        for line in cfg_text.splitlines():
            key, sep, value = line.partition('=')
            if sep and key.strip() in ('version_info', 'version'):
                short = _short_version(value)
                if short is not None:
                    return short
        short = _short_version(conda_python_version(self.env_dir) or '')
        if short is not None:
            return short
        short = _short_version(str(self._read_metadata().get('python_version', '')))
        return RUNNING_PYTHON if short is None else short

    def _target(self, kind):
        return InstallTarget.from_prefix(self.env_dir, kind, self._env_python_version())

    @property
    def site_packages_dir(self):
        """The site-packages directory of the Project's environment."""
        # the kind only changes the interpreter's path, never site-packages
        return self._target(self.kind or 'venv').site_packages

    @property
    def python(self):
        """
        The Project environment's Python interpreter.

        Before the environment exists, the kind is guessed without
        running conda or mamba (`ensure_env()` decides it); the guess
        only matters on Windows, where conda and venv interpreters live
        in different places.
        """
        kind = self.kind
        if kind is None:
            kind = 'conda' if Path(sys.prefix, 'conda-meta').is_dir() else 'venv'
        return self._target(kind).python

    @property
    def target(self):
        """The Project's environment as an install target (creating it if needed)."""
        return self.ensure_env()

    def _missing_env_parts(self, kind):
        """The paths a usable environment of `kind` needs that don't exist."""
        target = self._target(kind)
        marker = self.env_dir / ('pyvenv.cfg' if kind == 'venv' else 'conda-meta')
        return [
            str(path) for path, present in (
                (marker, marker.exists()),
                (target.python, target.python.is_file()),
                (target.site_packages, target.site_packages.is_dir())
            ) if not present
        ]

    def env_exists(self):
        """
        Whether the Project's environment has been created and is usable
        (its metadata, interpreter and site-packages directory exist).
        """
        kind = self.kind
        return kind is not None and not self._missing_env_parts(kind)

    def _version_mismatch(self):
        """The `X.Y` the environment was created with, if not the running one."""
        created = _short_version(str(self._read_metadata().get('python_version', '')))
        if created is not None and created != RUNNING_PYTHON:
            return created
        return None

    def _mismatch_message(self, created, consequence):
        return (
            f"Project {self.name!r} was created with Python {created}; this "
            f"interpreter is {RUNNING_PYTHON}{consequence}. Remove it with "
            f"davos.get_project({self.name!r}).remove() or use a different "
            "project name."
        )

    # ------------------------------------------------------------------
    # creating the environment
    # ------------------------------------------------------------------
    def ensure_env(self):
        """
        Create the Project's environment if it doesn't exist yet.

        A venv is created with `uv venv` if uv is available, else with
        `python -m venv --without-pip`; under a conda Python with conda
        or mamba available, a conda environment with the running
        interpreter's Python version. Its site-packages gets a
        `_davos_parent.pth` listing the running interpreter's
        site-packages directories. If the Project is active, its
        site-packages directory is then prepended to `sys.path`.

        Returns
        -------
        davos.core.installers.base.InstallTarget
            The Project's environment.

        Raises
        ------
        davos.core.exceptions.ProjectEnvironmentError
            If `DAVOS_HOME` is not a writable directory, the environment
            can't be created, or it was created by a different Python
            minor version.
        """
        self._check_location()
        if self.kind is None:
            if self.metadata_file.exists() and not _metadata_is_name_only(self.metadata_file):
                raise ProjectEnvironmentError(
                    f"the metadata of Project {self.name!r} ({self.metadata_file}) "
                    "can't be read. davos does not rebuild the environment over "
                    "its installed packages; remove the Project with "
                    f"davos.get_project({self.name!r}).remove() and smuggle again."
                )
            with self._creation_lock():
                # another process may have created it while this one waited
                if self.kind is None:
                    self._create_env()
                    self._note_old_packages()
        target = self._usable_target()
        if self._active and not self._added_paths:
            self._add_to_sys_path()
        return target

    def _note_old_packages(self):
        """
        Say so if davos 0.2 installed packages in this Project's directory.

        davos 0.2 kept a Project's packages in
        `<project_dir>/lib/pythonX.Y/site-packages`; this version
        installs into `env/` and doesn't use them. Called once, when the
        environment has just been created (they are installed again
        there as they are smuggled).
        """
        old_lib = _old_packages_dir(self.project_dir)
        if old_lib is not None and not config.suppress_stdout:
            print(f"davos: Project {self.name!r} has packages installed by "
                  f"davos 0.2 in {old_lib}, which this version doesn't use (it "
                  f"installs into {self.env_dir}); delete {old_lib} to free its "
                  "space once no davos 0.2 uses this Project.")

    def _check_location(self):
        """Refuse a Project directory or environment that is not a real directory in place."""
        _check_project_location(self.project_dir, self.safe_name)
        expected = DAVOS_PROJECT_DIR.resolve() / self.safe_name / ENV_DIRNAME
        if self.env_dir.is_symlink() or self.env_dir.resolve() != expected:
            raise ProjectEnvironmentError(
                f"{self.env_dir} is a symbolic link (or resolves elsewhere); davos "
                "creates Project environments only as real directories inside "
                f"{self.project_dir}. Remove the link (or the Project) and try again."
            )

    def _usable_target(self):
        """
        The created environment, after checking it can be used.

        Repairs a missing `_davos_parent.pth`; raises
        `ProjectEnvironmentError` for a Python minor-version mismatch or
        missing parts (which davos does not rebuild over installed
        packages).
        """
        kind = self.kind
        assert kind is not None    # created
        created = self._version_mismatch()
        if created is not None:
            raise ProjectEnvironmentError(self._mismatch_message(created, ''))
        missing = self._missing_env_parts(kind)
        if missing:
            raise ProjectEnvironmentError(
                f"the environment of Project {self.name!r} is incomplete: "
                f"{', '.join(missing)} missing. davos does not rebuild it over "
                "its installed packages; remove the Project with "
                f"davos.get_project({self.name!r}).remove() and smuggle again."
            )
        target = self._target(kind)
        if not target.site_packages.joinpath(PARENT_PTH).is_file():
            if same_path(sys.prefix, self.env_dir):
                # the Project's own Python would link the Project to itself
                parent = self._read_metadata().get('parent_executable')
                raise ProjectEnvironmentError(
                    f"{target.site_packages / PARENT_PTH} is missing, and davos "
                    "is running in the Project's own Python, which can't stand in "
                    "for the environment the Project was made from. Run davos "
                    f"once from that environment ({parent}) to restore it."
                )
            try:
                self._write_parent_pth()
            except OSError as e:
                raise ProjectEnvironmentError(
                    f"can't write {target.site_packages / PARENT_PTH} "
                    f"({type(e).__name__}: {e})"
                ) from e
        return target

    @contextlib.contextmanager
    def _creation_lock(self):
        """
        Hold the Project directory's lock, creating the directory if needed.

        Another process can delete the directory (unused so far) between
        its creation and the moment this process has the lock, e.g. when
        it exits: then it is created again.
        """
        lock_path = self.project_dir / LOCK_FILENAME
        with contextlib.ExitStack() as stack:
            for tries_left in reversed(range(_LOCK_TRIES)):
                try:
                    self._prepare_project_dir()
                    stack.enter_context(_exclusive_lock(lock_path))
                    break
                except ProjectEnvironmentError as e:
                    if getattr(e.__cause__, 'errno', None) not in _DELETED_ERRNOS or not tries_left:
                        raise
                except OSError as e:
                    if e.errno not in _DELETED_ERRNOS or not tries_left:
                        raise ProjectEnvironmentError(
                            self._lock_message("create the environment of", e)
                        ) from e
            # (that process may have deleted the metadata only)
            self._prepare_project_dir()
            yield

    def _prepare_project_dir(self):
        """Make sure the Project directory exists, is writable and has metadata."""
        if DAVOS_CONFIG_DIR == NO_HOME_DIR:
            raise ProjectEnvironmentError(
                _unusable_home_message(self.project_dir, None)
            )
        try:
            self.project_dir.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise ProjectEnvironmentError(
                _unusable_home_message(self.project_dir, e)
            ) from e
        if not os.access(self.project_dir, os.W_OK | os.X_OK):
            error = PermissionError("directory is not writable")
            if not self.project_dir.exists() or os.access(self.project_dir, os.W_OK | os.X_OK):
                error = FileNotFoundError(errno.ENOENT, "directory was deleted")
            raise ProjectEnvironmentError(
                _unusable_home_message(self.project_dir, error)
            ) from error
        if not self.metadata_file.exists():
            # the directory is identified by its name from the start, also
            # if creating the environment is interrupted; never replaces
            # metadata another process just wrote
            try:
                _create_name_metadata(self.metadata_file, self.name)
            except FileExistsError:
                pass
            except OSError as e:
                raise ProjectEnvironmentError(
                    f"can't write {self.metadata_file} ({type(e).__name__}: {e})"
                ) from e

    def _env_command(self, kind):
        """
        The command creating the environment, its tool and environment.

        Returns
        -------
        tuple of (str, list of str, dict of str to str)
            The tool's name (recorded as `created_with`), the command,
            and the environment variables to run it with (the tool's
            location-steering variables removed).
        """
        env_path = str(self.env_dir.absolute())
        if kind == 'conda':
            from davos.core.installers.conda import (
                CONDA_DROP_ENV, CONDA_SET_ENV, is_base_environment
            )
            creator = _conda_creator()
            if creator is None:
                raise ProjectEnvironmentError(
                    f"can't create the conda environment of Project {self.name!r}: "
                    "neither conda nor mamba is usable"
                )
            flavor, exe = creator
            try:
                is_base = is_base_environment(self.env_dir, exe)
            except InstallerError as e:
                raise ProjectEnvironmentError(
                    f"can't create the conda environment of Project {self.name!r}: "
                    f"{e.stderr or e}"
                ) from e
            if is_base:
                raise ProjectEnvironmentError(
                    f"{self.env_dir} is the conda base environment; davos never "
                    "creates or changes a Project environment there"
                )
            if len(os.fsencode(env_path)) > CONDA_MAX_PREFIX_BYTES:
                raise ProjectEnvironmentError(
                    f"the environment path of Project {self.name!r} ({env_path}) is "
                    f"{len(os.fsencode(env_path))} bytes long; conda environments "
                    f"need a path of at most {CONDA_MAX_PREFIX_BYTES} bytes. Set the "
                    "DAVOS_HOME environment variable to a shorter directory, or use "
                    f"a shorter project name. {DAVOS_HOME_ADVICE}"
                )
            # mamba 2 registers every environment it `create`s in
            # ~/.conda/environments.txt, with no setting against it, but
            # never one it `install`s into: a mamba Project is made by
            # `install` into a prefix `_create_env` prepares (`CONDA_SET_ENV`)
            subcommand = 'install' if flavor == 'mamba' else 'create'
            cmd = [
                str(exe), subcommand, '--prefix', env_path, '--yes', '--quiet',
                f'python={platform.python_version()}'
            ]
            return flavor, cmd, {**installer_env(CONDA_DROP_ENV), **CONDA_SET_ENV}
        from davos.core.installers import get_installer
        from davos.core.installers.uv import UV_LOCATION_ENV, find_uv
        uv_exe = find_uv() if get_installer('uv').available() else None
        if uv_exe is not None:
            # `--no-config`/`--no-project`: no discovered uv.toml or
            # pyproject.toml may change the environment
            cmd = [
                str(uv_exe), 'venv', '--no-config', '--no-project', '--quiet',
                '--python', sys.executable, env_path
            ]
            return 'uv', cmd, installer_env((*UV_LOCATION_ENV, *_UV_VENV_DROP_ENV))
        cmd = [sys.executable, '-I', '-m', 'venv', '--without-pip', env_path]
        return 'venv', cmd, installer_env(_VENV_DROP_ENV)

    def _clear_leftover_env(self):
        """
        Remove what an interrupted creation left at `env_dir`.

        Only called with the creation lock held and without metadata, so
        no other process has used what is there. Never clears the running
        interpreter's own environment.
        """
        env_dir = self.env_dir
        # links were refused by `_check_location()`
        if not env_dir.exists():
            return
        if _holds_running_python(env_dir):
            raise ProjectEnvironmentError(
                f"{env_dir} is the running interpreter's environment; davos "
                "never creates or changes a Project environment there"
            )
        try:
            if env_dir.is_dir():
                shutil.rmtree(env_dir)
            else:
                env_dir.unlink()
        except OSError as e:
            raise ProjectEnvironmentError(
                f"can't remove the incomplete environment {env_dir} of Project "
                f"{self.name!r} ({type(e).__name__}: {e})"
            ) from e

    def _write_parent_pth(self):
        """Write `_davos_parent.pth` into the Project's site-packages."""
        site_packages = self.site_packages_dir
        site_packages.mkdir(parents=True, exist_ok=True)
        lines = ''.join(f'{d}\n' for d in _parent_site_dirs())
        _atomic_write(site_packages.joinpath(PARENT_PTH), lines)

    def _create_env(self):
        """
        Create the environment, its `_davos_parent.pth` and metadata.

        Called with the creation lock held. The metadata is written last:
        it marks the environment complete, so other processes never use
        a half-built one, and a crash leaves only a leftover that the
        next creator clears.
        """
        kind = _planned_env_kind()
        created_with, cmd, env = self._env_command(kind)
        self._clear_leftover_env()
        try:
            if created_with == 'mamba':
                # an empty conda environment for `mamba install` (conda,
                # which mamba 1.x is, needs `conda-meta/history` there)
                meta = self.env_dir / 'conda-meta'
                meta.mkdir(parents=True)
                meta.joinpath('history').touch()
            run_command(cmd, live=False, env=env)
            self._write_parent_pth()
            # last: marks the environment complete
            self._write_metadata({
                'name': self.name,
                'davos_version': _davos_version(),
                'kind': kind,
                'python_version': platform.python_version(),
                'parent_executable': sys.executable,
                'created_with': created_with
            })
        except subprocess.CalledProcessError as e:
            # `env_dir` is a real directory below `project_dir` (checked
            # above) without metadata, built by this process while it
            # holds the lock, so no other process uses it
            shutil.rmtree(self.env_dir, ignore_errors=True)
            output = '\n'.join(o for o in (e.output, e.stderr) if o).strip()
            raise ProjectEnvironmentError(
                f"can't create the environment of Project {self.name!r} in "
                f"{self.env_dir}: `{' '.join(cmd)}` exited with status "
                f"{e.returncode}" + (f":\n{output}" if output else "")
            ) from e
        except OSError as e:
            shutil.rmtree(self.env_dir, ignore_errors=True)
            raise ProjectEnvironmentError(
                f"can't create the environment of Project {self.name!r} in "
                f"{self.env_dir} ({type(e).__name__}: {e})"
            ) from e
        except BaseException:
            # e.g. interrupted by the user (the tool was stopped): nothing
            # half-built stays, unless it was complete by then
            if self.kind is None:
                shutil.rmtree(self.env_dir, ignore_errors=True)
            raise

    # ------------------------------------------------------------------
    # activation
    # ------------------------------------------------------------------
    def _add_to_sys_path(self):
        """Prepend site-packages and process its `.pth` files, recording every new entry."""
        site_packages = str(self.site_packages_dir)
        sys.path.insert(0, site_packages)
        self._added_paths = [site_packages]
        self._process_pth_files()
        importlib.invalidate_caches()
        self._link_namespaces()
        share_project(_CHILDREN_DIR, self.site_packages_dir, self.name, _atomic_write)

    def _link_namespaces(self):
        """
        Let namespace packages (e.g., `google`) find their parts in the Project.

        See `davos.core.namespaces`. The Project's own packages come
        first, then what it installed elsewhere (editable installs); the
        environment it was made from stays last, as on `sys.path`.
        """
        parents = self._parent_entries()
        link_namespaces(
            [(entry, entry not in parents) for entry in reversed(self._added_paths)]
        )

    def _parent_entries(self):
        """The directories `_davos_parent.pth` lists (of the environment the Project came from)."""
        return {str(path) for path in linked_parent_paths(self.site_packages_dir)}

    def _process_pth_files(self):
        """
        `site.addsitedir()` on the site-packages directory, warning instead of raising.

        Records every new `sys.path` entry. Python puts what a `.pth` file
        adds last, where the environment running davos may have another
        version of the same package before it. An editable install of the
        Project (a directory, or the finder setuptools writes for one) is
        therefore moved to right after the Project's site-packages.

        Those of earlier calls are taken out first and added again, so the
        order is the one a new process gets.

        `site.addsitedir()` raises `UnicodeDecodeError` for a `.pth` file
        it can't decode (verified with Python 3.11 to 3.14 on macOS, where
        the locale's encoding is UTF-8 too); `import davos` (which
        activates the Project) must not raise for that.
        """
        parents = self._parent_entries()
        site_packages, *added = self._added_paths
        earlier = [entry for entry in added if entry not in parents and entry in sys.path]
        sys.path[:] = [entry for entry in sys.path if entry not in earlier]
        before = set(sys.path)
        finders = list(sys.meta_path)
        # a finder's module is named after the package and its version, so
        # that of another checkout, beside davos, can have the same name
        modules = {name: sys.modules.pop(name) for name in list(sys.modules)
                   if name.startswith('__editable__')}
        known = set(sys.modules)
        try:
            site.addsitedir(str(self.site_packages_dir))
        except (UnicodeDecodeError, OSError) as e:
            warn_safely(
                f"davos could not process the .pth files of Project {self.name!r} "
                f"in {self.site_packages_dir} ({type(e).__name__}: {e}); "
                "packages they add may not be importable.",
                category=UserWarning
            )
        finally:
            # (not a namespace package, which some make this way: it has no file)
            _PTH_MODULES.update(
                name for name in set(sys.modules) - known
                if module_attribute(sys.modules.get(name), '__file__') is not None
            )
            for name, module in modules.items():
                sys.modules.setdefault(name, module)
        new = [entry for entry in sys.path if entry not in before]
        own = [entry for entry in new if entry not in parents]
        # (what no `.pth` file added again stays, last)
        own += [entry for entry in earlier if entry not in own]
        self._added_paths = [
            site_packages, *own, *(entry for entry in (*added, *new) if entry in parents)
        ]
        if own:
            sys.path[:] = [entry for entry in sys.path if entry not in own]
            start = sys.path.index(site_packages) + 1 if site_packages in sys.path else 0
            sys.path[start:start] = own
        self._move_editable_finders(finders)

    def _move_editable_finders(self, before):
        """
        Put the finders of editable installs before Python's own on `sys.meta_path`.

        `before` is what was there before the Project's `.pth` files were
        processed; those files add a new finder each time, which takes the
        place of the one from the time before.
        """
        known = {id(finder) for finder in before}
        new = [
            finder for finder in sys.meta_path
            if id(finder) not in known
            and str(getattr(finder, '__module__', '')).startswith('__editable__')
        ]
        names = {finder.__module__ for finder in new}
        kept = [f for f in self._editable_finders if f.__module__ not in names]
        self._editable_finders += new
        self._remove_editable_finders()
        self._editable_finders = [*new, *kept]
        if self._editable_finders:
            start = next(
                (i for i, finder in enumerate(sys.meta_path) if finder is PathFinder),
                len(sys.meta_path)
            )
            sys.meta_path[start:start] = self._editable_finders

    def _remove_editable_finders(self):
        ours = {id(finder) for finder in self._editable_finders}
        sys.meta_path[:] = [finder for finder in sys.meta_path if id(finder) not in ours]

    def activate(self):
        """
        Make this the Project whose packages the interpreter uses.

        If the environment exists, its site-packages directory is
        prepended to `sys.path` and its `.pth` files are processed. If
        the environment was created with a different Python minor
        version, a `RuntimeWarning` is issued and nothing is added. If it
        was created from a different parent interpreter (other than the
        Project's own), its `_davos_parent.pth` and metadata are
        rewritten for this one.
        Before the environment exists, the Project is only marked
        active; `ensure_env()` adds it to `sys.path` once created.
        """
        self._active = True
        if self._added_paths:
            return
        try:
            self._check_location()
        except ProjectEnvironmentError as e:
            warnings.warn(
                f"{e} The Project's packages are not used.",
                category=UserWarning,
                stacklevel=2
            )
            return
        if not self.env_exists():
            return
        created = self._version_mismatch()
        if created is not None:
            warnings.warn(
                self._mismatch_message(created, ", so the Project's packages are not used"),
                category=RuntimeWarning,
                stacklevel=2
            )
            return
        metadata = self._read_metadata()
        # the Project's own Python (e.g. running a script whose Project this
        # is) is no new parent: relinking would make the Project its own
        # parent and cut off the environment it was made from
        own_python = same_path(sys.prefix, self.env_dir)
        if metadata.get('parent_executable') != sys.executable and not own_python:
            try:
                self._write_parent_pth()
                metadata['parent_executable'] = sys.executable
                self._write_metadata(metadata)
            except OSError as e:
                warnings.warn(
                    f"Could not update Project {self.name!r} for this interpreter "
                    f"({type(e).__name__}: {e}); packages of the main environment "
                    "may not be visible to installers.",
                    category=UserWarning,
                    stacklevel=2
                )
        self._add_to_sys_path()

    def refresh_site(self):
        """
        Process `.pth` files an install added to the active Project.

        Re-runs `site.addsitedir()` on the site-packages directory so
        `.pth` files (e.g., from editable installs) take effect, records
        every new `sys.path` entry so `deactivate()` removes it,
        invalidates import caches and links namespace packages
        (`_link_namespaces()`). Does nothing unless the Project is active
        and on `sys.path`.
        """
        if not self._active or not self._added_paths:
            return
        self._process_pth_files()
        importlib.invalidate_caches()
        self._link_namespaces()

    def deactivate(self):
        """
        Undo what `activate()` and `refresh_site()` did.

        Removes exactly the `sys.path` entries and the finders of editable
        installs they added, and the Project's directories from the
        `__path__` of namespace packages.
        """
        added = self._added_paths
        if added:
            stop_sharing(_CHILDREN_DIR, Path(added[0]))
        for entry in added:
            try:
                sys.path.remove(entry)
            except ValueError:
                pass
        self._added_paths = []
        self._remove_editable_finders()
        self._editable_finders = []
        self._active = False
        # (the Project's own Python has its site-packages on `sys.path` anyway)
        unlink_namespaces([entry for entry in added if entry not in sys.path])
        importlib.invalidate_caches()

    # ------------------------------------------------------------------
    # inspecting and managing
    # ------------------------------------------------------------------
    @property
    def installed_packages(self):
        """
        List packages and versions installed in the project environment.

        Returns a list of all distributions installed in the project's
        site-packages directory as (<pkg_name>, <pkg_version>) tuples,
        sorted by name. Note that this is not necessarily the same as the
        packages smuggled into the current notebook -- it does not
        include smuggled packages that were found in and loaded from the
        user's main environment, and does include dependencies of
        smuggled packages installed into the project.
        """
        site_packages = self.site_packages_dir
        if not site_packages.is_dir():
            return []
        found = {}
        for dist in distributions(path=[str(site_packages)]):
            known = name_and_version(dist)
            if known is not None:
                found.setdefault(canonicalize_name(known[0]), known)
        return [found[k] for k in sorted(found)]

    def freeze(self):
        """Return pip-freeze-like output for the Project."""
        return '\n'.join('=='.join(pkg) for pkg in self.installed_packages)

    def _refuse_if_running_here(self, action):
        """
        Refuse to delete or move the environment of the interpreter running davos.

        Raises
        ------
        davos.core.exceptions.ProjectEnvironmentError
            If that environment is in the Project's directory. The
            message says to do it from another Python.
        """
        if not _holds_running_python(self.project_dir):
            return
        parent = self._read_metadata().get('parent_executable')
        example = f" (e.g., {parent})" if isinstance(parent, str) and Path(parent).is_file() else ""
        raise ProjectEnvironmentError(
            f"davos is running in the environment of Project {self.name!r} "
            f"({sys.executable}) and never {action} the environment it runs in. "
            f"Do this in davos run by another Python{example}."
        )

    def remove(self, yes=False):
        """
        Delete the project and all installed packages.

        Remove the project's directory from `DAVOS_PROJECT_DIR` along
        with its environment. If the removed project is currently in use
        (i.e., is the Project assigned to `davos.project`), the empty
        project directory is left in place rather than deleted
        immediately so that subsequent `smuggle` statements can still
        install packages into it (in a new environment), if desired.
        Packages already imported from the removed environment are the
        exception: a warning names them, and smuggling them again raises
        an error until the interpreter is restarted. If the project
        directory is still empty when the interpreter session ends (or
        `davos.project` is set to a new value), it is then removed.

        Parameters
        ----------
        yes : bool, optional
            If `True` (default: `False`), do not prompt for yes/no
            confirmation before removing the project.

        Notes
        -----
        By default, user confirmation (y/n input) is required before
        deleting a project, but can be bypassed by passing `yes=True`.
        Note that if davos's non-interactive mode is enabled (i.e.,
        `davos.noninteractive` has been set to `True`), `yes=True`
        *must* be explicitly passed to delete the project. This serves
        as a safeguard against unintentionally deleting a project, since
        non-interactive mode disables all user input and confirmation.

        A Project can't be removed by davos running in the Project's own
        Python, or while another process is creating its environment
        (`ProjectEnvironmentError`).
        """
        _check_project_location(self.project_dir, self.safe_name)
        self._refuse_if_running_here('removes')
        if not yes:
            if config.noninteractive:
                raise DavosProjectError(
                    "To remove a project when noninteractive mode is enabled, "
                    "you must explicitly pass 'yes=True'."
                )
            prompt = f"Remove project {self.name!r} and all installed packages?"
            confirmed = prompt_input(prompt, default='n')
            if not confirmed:
                if not config.suppress_stdout:
                    print(f"{self.name} not removed")
                return
        active = [project for project in self._objects() if project._active]
        # the environment's paths go away with it
        for project in active:
            project.deactivate()
        imported = _imported_files(self.project_dir)
        try:
            _delete_project_dir(self.project_dir)
        except BaseException as e:
            # still `config.project`: keep using what is left
            for project in active:
                project.activate()
            _warn_imported(self.name, imported, 'partly deleted')
            self._raise_lock_error(e, 'remove')
            raise
        # still the active Project: a new environment is added to
        # `sys.path` when `ensure_env()` creates it
        for project in active:
            project._active = True
        if config.project is not None and config.project.project_dir == self.project_dir:
            self._claim_dir()
            # look everything up again: a namespace package (which has no
            # file) is still imported, without the parts that were here
            config.smuggled.clear()
        _warn_imported(self.name, imported, 'deleted')

    def _raise_lock_error(self, error, action):
        """
        Raise `ProjectEnvironmentError` if `error` is from taking the lock to `action` the Project.

        Or from the Project's directory not being there. Any other error
        is left to the caller.
        """
        if isinstance(error, BlockingIOError):
            message = (
                f"another process is creating, moving or deleting the environment of "
                f"Project {self.name!r} ({self.project_dir}). Try again when it is done."
            )
        elif isinstance(error, _LockError):
            message = self._lock_message(action, error)
        elif isinstance(error, FileNotFoundError) and not self.project_dir.exists():
            message = (
                f"can't {action} Project {self.name!r}: its directory "
                f"{self.project_dir} doesn't exist (any more)."
            )
        else:
            return
        raise ProjectEnvironmentError(message) from error

    def _lock_message(self, action, error):
        """Why davos can't `action` (e.g. "remove") the Project: `error`, from taking its lock."""
        if not isinstance(error, _LockError):
            return f"can't {action} Project {self.name!r} ({type(error).__name__}: {error})"
        message = f"can't {action} Project {self.name!r}: {error.reason}."
        if error.no_locks:
            if action == 'remove':
                message += f" Delete {self.project_dir} yourself when nothing uses it."
            message += (
                " Set the DAVOS_HOME environment variable to a directory on a file "
                f"system that supports them (e.g., on a local disk). {DAVOS_HOME_ADVICE}"
            )
        return message

    def rename(self, new_name):
        """
        Rename the project to `new_name`.

        Change the name of the project to `new_name` and rename its
        directory in `DAVOS_PROJECT_DIR` accordingly. The Project's
        Python object is then "reloaded" so these updates are reflected
        in its attribute values, and potentially its type as well.

        Renaming a project has two main use cases:
            1. Editing the name of a non-notebook-specific project
               (i.e., a project with a notebook-agnostic name like
               "stats101-notebooks"), if desired.
            2. Re-linking a notebook-specific project with its
               associated notebook after that notebook has been
               moved or renamed.
        Notebook-specific projects (which davos-enhanced notebooks use
        by default) are named for the path to the notebook whose
        smuggled packages they contain. If that notebook is moved or
        renamed, its associated project will become an `AbstractProject`
        because the path it's associated with (i.e., named for) no
        longer exists. And running the moved/renamed notebook would
        create a new project and reinstall all packages, because there
        would be no project associated with its new path. Instead, the
        existing project can continue to be used by renaming it to match
        the notebook's new path. The project's name, package directory,
        and Python object will be updated to reflect the notebook's
        `new_name`, including converting its type from an
        `AbstractProject` to a `ConcreteProject`.

        Parameters
        ----------
        new_name : str or pathlib.Path
            The new name for the project. This name must not already be
            in use by another project unless that project is empty
            (i.e., no packages have been installed into it).

        Notes
        -----
        The environment is moved with the project directory (to the
        directory `project_dirname()` gives for `new_name`, also when
        the Project was in a directory made by an earlier davos
        version), and the name in its metadata is updated. Scripts
        inside it (console-script entry points) keep the old path in
        their shebang lines, so they may stop working. Packages can be
        imported from the environment in its new place, but those
        already imported from the old one may stop working: a warning
        names them, and smuggling them again raises an error until the
        interpreter is restarted.

        A Project can't be renamed by davos running in the Project's own
        Python, or while another process is creating its environment
        (`ProjectEnvironmentError`).
        """
        new_project_name, new_project_type = _get_project_name_type(new_name)
        if new_project_name == self.name:
            # no change
            return
        new_safe_name = _project_folder(new_project_name)
        new_project_dir = DAVOS_PROJECT_DIR.joinpath(new_safe_name)
        _check_project_location(self.project_dir, self.safe_name)
        self._refuse_if_running_here('moves')
        _check_project_location(new_project_dir, new_safe_name)
        _check_folder_owner(new_project_name, new_safe_name, own_folder=self.safe_name)
        moving = new_project_dir != self.project_dir
        # only a new spelling of this Project's own directory (e.g. "Foo"
        # -> "foo" on a case-insensitive file system): rename it in place
        respelling = moving and _dir_entry(DAVOS_PROJECT_DIR, new_safe_name) == self.safe_name
        if (
                moving and not respelling and
                new_project_dir.is_dir() and not _dir_is_unused(new_project_dir)
        ):
            # new project dir exists and is in use
            try:
                os.listdir(new_project_dir)
            except OSError as e:
                raise DavosProjectError(
                    f"can't rename Project {self.name!r} to {new_project_name!r}: "
                    f"{new_project_dir} exists and can't be read ({e.strerror}). Use "
                    "another name, or move or delete that directory first."
                ) from e
            raise DavosProjectError(
               f"a Project named {new_project_name!r} already exists and "
               "is non-empty. To use this name for another project, first "
               "`.remove()` the existing project."
            )
        if moving and not respelling:
            self._make_way(new_project_name, new_project_dir)
        objects = self._objects()
        active = [project for project in objects if project._active]
        old_name = self.name
        # the old paths stop existing once the directory is moved
        for project in active:
            project.deactivate()
        imported = _imported_files(self.project_dir)
        try:
            # (Windows moves no directory with an open file in it: neither
            # with this lock held nor while another process holds it)
            with (
                    _exclusive_lock(self.project_dir / LOCK_FILENAME, wait=False)
                    if os.name != 'nt' else contextlib.nullcontext()
            ):
                if moving:
                    # rename the project directory
                    self.project_dir.rename(new_project_dir)
                try:
                    _set_metadata_name(new_project_dir, new_project_name)
                except BaseException:
                    # the directory must not keep the old name in its new place
                    if moving:
                        new_project_dir.rename(self.project_dir)
                    raise
        except BaseException as e:
            for project in active:
                project.activate()
            self._raise_lock_error(e, 'rename')
            raise
        # the Project in use can be another object for this one, or for the
        # unused one whose place it takes (e.g. `import davos` in a moved
        # notebook made that, before this call links it to its Project)
        current = config.project
        if current is not None and current.name == new_project_name:
            current.deactivate()
            objects.append(current)
            active.append(current)
        for project in objects:
            # pylint: disable-next=protected-access
            project._reload(new_project_name, new_project_type)
        for project in active:
            project.activate()
        _warn_imported(old_name, imported, 'moved')

    def _objects(self):
        """
        The objects to keep in step: this one, and `config.project` if that is the same Project.

        `davos.get_project()` and `davos.all_projects` make new objects,
        also for the Project in use.
        """
        current = config.project
        if current is None or current is self or current.project_dir != self.project_dir:
            return [self]
        return [self, current]

    def _reload(self, name, project_type):
        """Make this object one for the (renamed) Project `name`, of class `project_type`."""
        # Note: don't really *need* to do this if
        # `isinstance(self, project_type)`, but this way is less likely to
        # introduce bugs in the future if any of the *Project classes'
        # constructors change
        # can call type.__call__ directly to bypass metaclass's __call__
        # since we already know the Project's new type
        template_instance = type.__call__(project_type, name)
        self.__class__ = template_instance.__class__
        self.__dict__ = template_instance.__dict__
        # explicitly delete the temporary new Project instance so its
        # __del__ method is called before this method returns and we
        # can ensure the project directory exists after reload
        del template_instance
        self._claim_dir()

    def _make_way(self, new_name, new_dir):
        """
        Delete the unused directory (at most a name) where `rename()` moves the Project, if any.

        Raises
        ------
        davos.core.exceptions.DavosProjectError
            If something stays there; the message says what.
        """
        cant = f"can't rename Project {self.name!r} to {new_name!r}: "
        if new_dir.exists() and not new_dir.is_dir():
            raise DavosProjectError(
                f"{cant}there is a file at {new_dir}, where its directory would go. Use "
                "another name, or move or delete that file first."
            )
        try:
            _delete_project_dir(new_dir, only_unused=True)
        except (FileNotFoundError, BlockingIOError):
            # nothing there, or used by another process
            pass
        except OSError as e:
            reason = e.reason if isinstance(e, _LockError) else e.strerror or e
            raise DavosProjectError(
                f"{cant}the unused directory {new_dir} is in the way and can't be deleted "
                f"({reason}). Use another name, or delete that directory first."
            ) from e
        if new_dir.exists():
            raise DavosProjectError(
                f"another process has just started to use a Project named "
                f"{new_name!r}. Use another name, or `.remove()` that "
                "project first."
            )


class AbstractProject(Project):
    """
    A Project associated with a notebook file that does not exist.

    davos Projects can be either notebook-specific or notebook-agnostic.
    Notebook-specific projects are named for the absolute path to the
    notebook whose smuggled packages they contain. This serves as a
    convenient, human-readable, unique identifier for linking projects
    to specific notebooks. However, it also means that if a notebook is
    moved, renamed, or deleted, its associated project will point to a
    path that no longer exists. A project in this state is an
    `AbstractProject`. `AbstractProject`s can be created and interacted
    with (e.g., renamed, removed, inspected, etc.) just like "regular"
    projects (i.e., `ConcreteProject`s). However, they cannot be
    assigned to `davos.project` (or `davos.config.project`) and made the
    active project in the current notebook. After moving or renaming a
    notebook, renaming its associated `AbstractProject` to match its new
    filepath will convert it back to a `ConcreteProject`, and cause the
    renamed/moved notebook to continue using it to manage smuggled
    packages.
    """

    def __getattr__(self, item):
        if hasattr(ConcreteProject, item):
            msg = f"{item!r} is not supported for abstract projects"
        else:
            msg = f"{self.__class__.__name__!r} object has no attribute {item!r}"
        raise AttributeError(msg)

    def __repr__(self):
        return f"AbstractProject({self.name!r})"


class ConcreteProject(Project):
    """
    The "normal" Project variant, as opposed to an `AbstractProject`.

    Regular, "non-abstract" projects are instances of this class. It
    mainly exists so that "regular" and "abstract" projects are
    "siblings" on the same level of the class hierarchy, rather than
    `AbstractProject`s being subtypes of "regular" projects.
    Functionally, this makes it easier to dynamically select a `Project`
    class to be instantiated at runtime, and convert existing objects
    between the two types when projects are renamed.

    In conceptualizing davos "projects", the term `ConcreteProject` is
    not used and its instances are simply referred to as "projects".
    Note that unlike the `AbstractProject` class, `ConcreteProject` does
    not redefine the parent `Project` class's `__repr__`, so instances
    of it appear as `Project(<project_name>)`. This is not ambiguous
    with the parent class since instances of it are never actually
    created due the behavior of the `ProjectChecker` metaclass.
    """


def _dir_is_empty(path):
    """
    Check whether a directory is empty, excluding .DS_Store files.

    Parameters
    ----------
    path : pathlib.Path
       The path to the directory to check.

    Returns
    -------
    bool
        Whether the directory is empty (except for possibly a
        `.DS_Store` file).
    """
    for p in path.iterdir():
        if p.name != '.DS_Store':
            return False
    return True


def _project_dirs():
    """
    The project directories in `DAVOS_PROJECT_DIR`.

    Returns
    -------
    list of pathlib.Path
        The directories (an empty list if `DAVOS_PROJECT_DIR` does not
        exist yet: there are no projects).

    Raises
    ------
    davos.core.exceptions.ProjectEnvironmentError
        If `DAVOS_PROJECT_DIR` can't be read (e.g., `DAVOS_HOME` is a
        file, or no home directory could be determined).
    """
    if DAVOS_CONFIG_DIR == NO_HOME_DIR:
        raise ProjectEnvironmentError(_unusable_home_message(DAVOS_PROJECT_DIR, None))
    try:
        return [path for path in DAVOS_PROJECT_DIR.iterdir() if path.is_dir()]
    except FileNotFoundError:
        return []
    except OSError as e:
        raise ProjectEnvironmentError(_unusable_home_message(DAVOS_PROJECT_DIR, e)) from e


def _old_packages_dir(project_dir):
    """
    `<project_dir>/lib` if davos 0.2 installed packages there, else `None`.

    davos 0.2 installed with `pip install --user` and `PYTHONUSERBASE`
    set to the Project directory: `lib/pythonX.Y/site-packages` (or
    `lib/python/site-packages` for a macOS framework Python).
    """
    lib = project_dir / 'lib'
    try:
        if lib.is_symlink() or not lib.is_dir():
            return None
        for site_packages in sorted(lib.glob('python*/site-packages')):
            if site_packages.is_dir() and any(site_packages.iterdir()):
                return lib
    except OSError:
        return None
    return None


def _metadata_is_name_only(metadata_file):
    """Whether `metadata_file` is metadata holding nothing but (at most) a Project name."""
    try:
        document = json.loads(metadata_file.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return False
    return isinstance(document, dict) and set(document) <= {'name'}


def _is_regular_file(path):
    """Whether `path` is a regular file itself (no link to one)."""
    return path.is_file() and not path.is_symlink()


def _dir_is_unused(path):
    """
    Whether a Project directory holds nothing davos has to keep.

    It may contain a `.DS_Store` file, metadata holding only the
    Project's name (written when a notebook/script Project's directory
    is created) and the lock file (left by a creation that failed),
    nothing else. Another process may hold that lock, and so be about to
    use the directory: `_delete_project_dir()` checks that.
    """
    try:
        entries = list(path.iterdir())
    except OSError:
        return False
    for entry in entries:
        if entry.name == '.DS_Store':
            continue
        if entry.name == METADATA_FILENAME and _metadata_is_name_only(entry):
            continue
        if entry.name == LOCK_FILENAME and _is_regular_file(entry):
            continue
        return False
    return True


def _metadata_name(project_dir):
    """The Project name in `project_dir`'s metadata (`None` if it has none or can't be read)."""
    try:
        document = json.loads(
            project_dir.joinpath(METADATA_FILENAME).read_text(encoding='utf-8')
        )
    except (OSError, ValueError):
        return None
    name = document.get('name') if isinstance(document, dict) else None
    return name if isinstance(name, str) else None


def _set_metadata_name(project_dir, name):
    """
    Make `name` the Project name in `project_dir`'s metadata.

    Other fields are kept; metadata that can't be read is left alone
    (`ensure_env()` reports it).
    """
    metadata_file = project_dir.joinpath(METADATA_FILENAME)
    try:
        document = json.loads(metadata_file.read_text(encoding='utf-8'))
    except FileNotFoundError:
        document = {}
    except (OSError, ValueError):
        return
    if not isinstance(document, dict):
        return
    _atomic_write(metadata_file, json.dumps({**document, 'name': name}, indent=2) + '\n')


def _is_path_name(name):
    """Whether `name` names a notebook or script (a path, or a Colab notebook's name)."""
    return name.endswith(('.ipynb', '.py')) or PATHSEP in name or '/' in name


def project_dirname(name):
    """
    The name of the directory in `DAVOS_PROJECT_DIR` for a Project name.

    A simple name (e.g. "my-project") is its own directory name. A
    notebook or script path (or a Colab notebook's name) gets
    `<stem>-<digest>`: the file name (without `.ipynb`; `.py` is kept),
    with every character other than ASCII letters, digits, `.`, `_` and
    `-` replaced by `_`, cut to 40 characters; then the first 16
    hexadecimal digits of the SHA-256 of the full name. That is at most
    57 bytes, however long the path, and the full name is kept in the
    directory's `davos-project.json`.

    Parameters
    ----------
    name : str
        A Project name as `Project` stores it (an absolute path for
        notebook and script Projects).

    Returns
    -------
    str
        The directory name.
    """
    if not _is_path_name(name):
        return name
    stem = os.path.basename(name).removesuffix('.ipynb')
    stem = _STEM_UNSAFE_RE.sub('_', stem)[:_STEM_MAX_CHARS]
    # 'surrogateescape': a path with bytes that aren't UTF-8 (decoded by
    # Python with that handler) still has a digest
    digest = hashlib.sha256(name.encode('utf-8', 'surrogateescape')).hexdigest()
    return f'{stem}-{digest[:_DIGEST_HEX_CHARS]}'


def _fold(text):
    """`text` as file systems that ignore letter case and Unicode normalization compare it."""
    return unicodedata.normalize('NFC', text).casefold()


def _dir_entry(parent, name):
    """
    The entry of the directory `parent` that the name `name` opens.

    `name` itself if `parent` lists it. On a file system that ignores
    letter case or Unicode normalization (e.g. APFS and HFS+, macOS's
    default), another spelling can open an entry: then the one entry
    that matches it that way. `None` if nothing (or nothing
    identifiable) is there.
    """
    try:
        entries = os.listdir(parent)
    except (OSError, ValueError):
        return None
    if name in entries:
        return name
    matches = [entry for entry in entries if _fold(entry) == _fold(name)]
    if len(matches) == 1 and os.path.lexists(os.path.join(parent, name)):
        return matches[0]
    return None


def _on_disk_spelling(path):
    """
    The existing absolute `path`, each part spelled as its directory lists it.

    On a file system that ignores letter case or Unicode normalization,
    `/a/Nb.ipynb` and `/A/nb.ipynb` (or NFC and NFD spellings of `Ü`)
    open the same file; this gives the one spelling stored on disk. A
    part is changed only when exactly one entry matches it, so on a file
    system that tells names apart (where an existing path's parts are
    always listed as given) nothing changes, and distinct files stay
    distinct.
    """
    spelled = Path(path.parts[0])
    for part in path.parts[1:]:
        spelled = spelled.joinpath(_dir_entry(spelled, part) or part)
    return spelled if spelled.exists() else path


def _legacy_dir_of(name):
    """
    The directory an earlier davos version made for the notebook/script `name`, if it is there.

    Those directories are named for the whole path (`_filepath_to_safename`)
    and have no name in their metadata. A directory of that name whose
    metadata names another Project is not this one's. A Colab notebook's
    directory of davos 0.2 (`Untitled0` for `Untitled0.ipynb`) is not
    looked for: it can't be told from a simple-named Project "Untitled0"
    (0.2 wrote no metadata), and it is still listed under that name.
    """
    if PATHSEP not in name:
        return None
    # as listed on disk: the earlier version may have spelled the path
    # in another letter case than the file's (case-insensitive systems)
    legacy = _dir_entry(DAVOS_PROJECT_DIR, _filepath_to_safename(name))
    if legacy is None:
        return None
    legacy_dir = DAVOS_PROJECT_DIR.joinpath(legacy)
    try:
        if not legacy_dir.is_dir():
            return None
    except (OSError, ValueError):
        return None
    if _metadata_name(legacy_dir) not in (None, name):
        return None
    return legacy


def _project_folder(name):
    """
    The directory name of the Project `name` (a cleaned name, as `Project` stores it).

    `project_dirname(name)`, unless an earlier davos version made a
    directory for this notebook/script: the Project keeps using it, so
    its installed packages aren't left behind (davos never moves a
    directory by itself; `Project.rename()` does).
    """
    dirname = project_dirname(name)
    if dirname != name:
        legacy = _legacy_dir_of(name)
        if legacy is not None and legacy != dirname:
            return legacy
    return dirname


def _owns(name, folder):
    """Whether the Project `name` would be kept in the directory `folder`, new style or old."""
    return project_dirname(name) == folder or (
        PATHSEP in name and _filepath_to_safename(name) == folder
    )


def _check_folder_owner(name, folder, own_folder=None):
    """
    Refuse a directory that belongs to a Project with another name.

    Two names never share an environment. A notebook/script Project's
    directory (`<stem>-<digest>`) whose metadata holds another name is
    refused. A simple-named directory is refused when the name in its
    metadata is a Project that this directory is made for (a simple name
    spelled like a notebook Project's directory); a name copied there
    with the directory's contents does not make it another Project's.
    On a file system that ignores letter case or Unicode normalization,
    a name whose directory opens another spelling's directory ("foo"
    opening "Foo"), or a directory holding such a spelling of the name,
    is refused too. `own_folder` (`Project.rename()`) is the renamed
    Project's directory, which a new spelling of its name may open.

    Raises
    ------
    davos.core.exceptions.DavosProjectError
        If the directory belongs to another Project.
    """
    project_dir = DAVOS_PROJECT_DIR.joinpath(folder)
    entry = _dir_entry(DAVOS_PROJECT_DIR, folder)
    if entry is not None and entry != folder:
        if entry == own_folder:
            return
        other = _metadata_name(DAVOS_PROJECT_DIR.joinpath(entry)) or entry
        raise DavosProjectError(
            f"Project {name!r} would use the directory "
            f"{DAVOS_PROJECT_DIR.joinpath(entry)} of Project {other!r}: this "
            "file system does not tell their names apart (letter case or "
            "Unicode normalization), and davos never lets two projects share "
            f"an environment. Use the name {other!r} for that project, or "
            "another name."
        )
    owner = _metadata_name(project_dir)
    if owner is None or owner == name:
        return
    if _fold(owner) == _fold(name):
        raise DavosProjectError(
            f"The directory {project_dir} for Project {name!r} belongs to "
            f"Project {owner!r} (named in its {METADATA_FILENAME}), another "
            "spelling of the name; davos never lets two projects share an "
            f"environment. Use the name {owner!r}, or another name."
        )
    hashed = folder != name and folder == project_dirname(name)
    if hashed or _owns(owner, folder):
        raise DavosProjectError(
            f"The directory {project_dir} for Project {name!r} belongs to "
            f"Project {owner!r} (named in its {METADATA_FILENAME}); davos never "
            "lets two projects share an environment. Use another project "
            f"name, or remove that project with davos.get_project({owner!r}).remove()."
        )


def _name_max():
    """The longest file name (bytes) allowed in `DAVOS_PROJECT_DIR` (or its nearest parent)."""
    path = DAVOS_PROJECT_DIR
    while True:
        try:
            limit = os.pathconf(path, 'PC_NAME_MAX')
        except (FileNotFoundError, NotADirectoryError):
            if path.parent == path:
                return _DEFAULT_NAME_MAX
            path = path.parent
            continue
        except (OSError, ValueError, AttributeError):
            # e.g. no `os.pathconf` (Windows)
            return _DEFAULT_NAME_MAX
        return limit if limit > 0 else _DEFAULT_NAME_MAX


# errors `pathlib` reads as "nothing is there" in `is_dir()`/`is_file()`
_NOT_THERE_ERRNOS = frozenset({errno.ENOENT, errno.ENOTDIR, errno.EBADF, errno.ELOOP})
# their Windows counterparts (ERROR_NOT_READY, ERROR_INVALID_NAME,
# ERROR_CANT_RESOLVE_FILENAME)
_NOT_THERE_WINERRORS = frozenset({21, 123, 1921})


def _path_kind(path, project_name):
    """
    What is at the notebook/script `path` the user named as `project_name`.

    `'dir'`, `'file'`, `'other'` (e.g. a socket), or `None` if nothing
    is there. Unlike `Path.is_dir()`/`is_file()`, which raise some
    `OSError`s on one Python version and return `False` on another,
    an error that doesn't mean "nothing is there" (e.g. a file-name
    part longer than the file system allows, or a directory that may
    not be searched) is always a `DavosProjectError`.

    Raises
    ------
    davos.core.exceptions.DavosProjectError
        If `path` can't be checked.
    """
    try:
        mode = os.stat(path).st_mode
    except OSError as e:
        if (
                e.errno in _NOT_THERE_ERRNOS or
                getattr(e, 'winerror', None) in _NOT_THERE_WINERRORS
        ):
            return None
        raise DavosProjectError(
            f"Invalid project name: {project_name!r}. Can't check '{path}': "
            f"{e.strerror or e}."
        ) from e
    except ValueError:
        # e.g. a character the operating system can't take in a path
        return None
    if stat.S_ISDIR(mode):
        return 'dir'
    if stat.S_ISREG(mode):
        return 'file'
    return 'other'


def _project_type_of(name):
    """`AbstractProject` for a notebook/script path that is no file, else `ConcreteProject`."""
    # (os.path.isfile: a name read from the disk that can't be checked
    # is no file, whatever the Python version)
    if PATHSEP in name and not os.path.isfile(name):
        return AbstractProject
    return ConcreteProject


def _folder_project(project_dir):
    """
    The name and type of the Project kept in `project_dir`.

    The name in its metadata, if that Project is kept here; else the
    directory name read as a Project name (a simple name, or a
    directory of an earlier davos version named for a path).

    Raises
    ------
    davos.core.exceptions.DavosProjectError
        If no Project name leads to this directory.
    """
    folder = project_dir.name
    owner = _metadata_name(project_dir)
    if owner is not None and _project_folder(owner) == folder:
        return owner, _project_type_of(owner)
    name, project_type = _get_project_name_type(folder)
    if _project_folder(name) != folder:
        raise DavosProjectError(
            f"no project name leads to {project_dir} (its metadata names "
            f"{owner!r}); remove or rename the directory by hand"
        )
    return name, project_type


def _listed_projects():
    """
    The Projects in `DAVOS_PROJECT_DIR` (`davos.all_projects`).

    A directory no Project name leads to (e.g. copied by hand) is
    skipped with a `UserWarning`.
    """
    projects = []
    for project_dir in _project_dirs():
        try:
            name, project_type = _folder_project(project_dir)
            projects.append(type.__call__(project_type, name))
        except DavosProjectError as e:
            warnings.warn(f"Skipping {project_dir}: {e}", category=UserWarning, stacklevel=3)
    return projects


def _filepath_to_safename(filepath):
    """
    Convert a filepath to a project name in "safe" format.

    Takes an absolute path to a notebook file and returns it in a format
    that can be used as a valid directory name. This is the format
    earlier davos versions used to name notebook-specific project
    directories in `davos.DAVOS_PROJECT_DIR` (see `project_dirname()`
    for the current one); such directories are still found and used.

    Parameters
    ----------
    filepath : str
        An absolute path to a Jupyter notebook (.ipynb) or Python
        script (.py) file, or a simple project name. The `.ipynb`
        extension is dropped and `.py` is kept.

    Returns
    -------
    str
        The filepath in "safe" format.
    """
    # script (.py) names keep their extension
    return filepath.replace(PATHSEP, PATHSEP_REPLACEMENT).replace('.ipynb', '')


class _FoundPath(str):
    """
    A file path davos found, not one a user typed.

    The current notebook's path (from the notebook lookup) or script's
    path (from `__main__.__file__`): `_get_project_name_type` expands
    neither `$NAME` nor `~` in it, since they are part of the file's
    real name (`we ird$HOME.ipynb`), and accepts `:` and a backslash in it
    (except on Windows). Names a user types are expanded, and may contain
    neither, unless they are an existing Project's (`_names_known_file`).
    """
    __slots__ = ()


def _names_known_file(name):
    """
    Whether `name` is, letter for letter, the name of a notebook/script Project that exists.

    Such a name (`davos.project.name`, or one from `davos.all_projects`)
    is a file's real path, as davos found it: `get_project(name)` must
    lead to that Project, whatever characters the path has.
    """
    if not (os.path.isabs(name) and name.endswith(('.ipynb', '.py'))) or '\0' in name:
        return False
    return _metadata_name(DAVOS_PROJECT_DIR.joinpath(project_dirname(name))) == name


def _expanded(project_name, found):
    """`project_name` as a path, `$NAME` and `~` expanded unless `found` (see `_FoundPath`)."""
    if found:
        return Path(project_name)
    try:
        return Path(expandvars(project_name)).expanduser()
    except RuntimeError as e:
        raise DavosProjectError(
            f"invalid project name {project_name!r}: davos could not find the home "
            "directory it starts with. Use the full path."
        ) from e


def _get_project_name_type(project_name):
    """
    Normalize the project name and determine the project type.

    Handles the various formats in which a project name might be
    specified (e.g., a "simple" name, a path to a notebook file,
    the "safe" name format used for directories in `DAVOS_PROJECT_DIR`,
    etc.) and coerces them into a common format (simple name or absolute
    path, as a string). Determines based on this whether the project
    will be a `ConcreteProject` or `AbstractProject` instance. Also does
    some quick validation of user-specified project names.

    Parameters
    ----------
    project_name : str or pathlib.Path
        The name for the project, as specified by the user or read from
        `DAVOS_PROJECT_DIR`.

    Returns
    -------
    str
        The valid project name in a standardized format: a fully
        substituted, OS-specific, absolute path to a Jupyter notebook
        (.ipynb) file, or a simple/general project name (in Colab, also
        the current notebook's name, as given).
    type
        The class of the Project object to be instantiated. If the
        project's name is a path to a notebook file that is
        syntactically valid but does not (yet) exist, the returned class
        will be `AbstractProject`. Otherwise, it will be
        `ConcreteProject`.
    """
    # a path davos found (the notebook's or script's), now or when it made
    # that file's Project: taken as it is
    found = isinstance(project_name, _FoundPath)
    if isinstance(project_name, (Path, _FoundPath)):
        # if user passed a pathlib.Path, convert it to a str so it can
        # be properly expanded, substituted, resolved, etc. below
        project_name = str(project_name)
    elif not isinstance(project_name, str):
        raise TypeError(
            "Project name must be either a str or pathlib.Path, not "
            f"{type(project_name)}"
        )

    if (
            config.environment == 'Colaboratory' and
            project_name == _notebook_path_or_fallback()
    ):
        # A Colab notebook isn't a file on the VM: the current notebook's
        # Project is named for the notebook's name (the lookup's cached
        # result), whatever characters Colab allows in it. Any other
        # name (a simple name, a path to a file on the VM, a Project
        # directory name) is handled as in Jupyter below.
        return project_name, ConcreteProject
    found = found or _names_known_file(project_name)
    if os.name == 'nt':
        # (there, a backslash separates the parts of a path)
        invalid_chars = ':'
    else:
        invalid_chars = '' if found else ':\\'
    if project_name == '' or any(char in project_name for char in invalid_chars):
        raise DavosProjectError(
            f"Invalid project name: '{project_name}'. A project name (or "
            "notebook or script path) you give davos must be at least one "
            "character and may not contain ':' or '\\'. A notebook or script "
            "whose own path contains one gets its Project when it imports "
            "davos; while that Project exists, its full name (the file's "
            "absolute path) is accepted."
        )
    if '\0' in project_name:
        raise DavosProjectError(
            f"Invalid project name: {project_name!r}. Project names may not "
            "contain a NUL character."
        )

    project_type = ConcreteProject
    if project_name.endswith('.ipynb'):
        # `project_name` is a path to a notebook file, either the
        # default (absolute path to the current notebook) or
        # user-specified (can be absolute or relative). File doesn't
        # strictly have to exist at this point (and will be an
        # `AbstractProject`, if not), but must at least point to what
        # could eventually be a notebook
        nb_path = _expanded(project_name, found).resolve()
        if nb_path.name == '.ipynb':
            raise DavosProjectError(
                f"Invalid project name: {project_name!r}. A project name "
                "ending in '.ipynb' must be a valid path to a Jupyter "
                "notebook file. Notebook file names must contain at least one "
                "character."
            )
        nb_kind = _path_kind(nb_path, project_name)
        if nb_kind == 'dir':
            raise DavosProjectError(
                f"Invalid project name: {project_name!r}. Project names ending"
                " in '.ipynb' must point to Jupyter notebook files. "
                f"'{nb_path}' is a directory."
            )
        if nb_kind == 'file':
            # one Project per file, however its path is spelled
            nb_path = _on_disk_spelling(nb_path)
        else:
            project_type = AbstractProject
        project_name = str(nb_path)
    elif project_name.endswith('.py') and (
            PATHSEP in project_name or PATHSEP_REPLACEMENT not in project_name
    ):
        # `project_name` is a path to a script file (the default for a
        # script run as `python script.py`). As with notebooks, the file
        # doesn't have to exist, but then the project is abstract.
        script_path = _expanded(project_name, found).resolve()
        if script_path.name == '.py':
            raise DavosProjectError(
                f"Invalid project name: {project_name!r}. A project name "
                "ending in '.py' must be a valid path to a Python script. "
                "Script file names must contain at least one character."
            )
        script_kind = _path_kind(script_path, project_name)
        if script_kind == 'dir':
            raise DavosProjectError(
                f"Invalid project name: {project_name!r}. Project names ending"
                f" in '.py' must point to Python script files. '{script_path}'"
                " is a directory."
            )
        if script_kind == 'file':
            script_path = _on_disk_spelling(script_path)
        else:
            project_type = AbstractProject
        project_name = str(script_path)
    elif PATHSEP in project_name or project_name in ('.', '..'):
        # if `project_name` doesn't end in '.ipynb' but does contain a
        # PATHSEP, it's either a path to a non-notebook file/directory
        # or a simple name containing '/' (or '\' on Windows), neither
        # of which is valid. Also catch "." and ".." here, both of which
        # are invalid because they're either relative paths to the CWD &
        # parent dir (rather than a notebook file) or simple names that
        # would be illegal directory names since they're reserved.
        raise DavosProjectError(
            f"Invalid project name: {project_name!r}. Project names may be "
            "either a path to a Jupyter notebook file (ending in '.ipynb'), a "
            "path to a Python script (ending in '.py'), or a general name not "
            f"containing {PATHSEP!r}."
        )
    elif PATHSEP_REPLACEMENT in project_name:
        # `project_name` is a path-like project directory name read from
        # `DAVOS_PROJECT_DIR`. Convert back to normal path format to
        # check whether it exists, but don't do any validation here in
        # case the user somehow ended up with malformed Project
        # directory name, since that could cause impassable errors until
        # manually fixed. Instead, just make it an AbstractProject and
        # let the user rename or delete it via the davos interface.
        nb_path = Path(_safename_to_filepath(project_name))
        if nb_path.is_file() and nb_path.is_absolute():
            nb_path = _on_disk_spelling(nb_path)
        elif not nb_path.is_file():
            project_type = AbstractProject
        project_name = str(nb_path)

    elif len(os.fsencode(project_name)) > _name_max():
        # a simple name is its directory's name (`project_dirname()`)
        raise DavosProjectError(
            f"Invalid project name: {project_name!r} is "
            f"{len(os.fsencode(project_name))} bytes long. A project name that "
            "is not a notebook or script path is the name of the project's "
            f"directory in {DAVOS_PROJECT_DIR}, where file names may be at most "
            f"{_name_max()} bytes long."
        )

    # otherwise, `project_name` is a simple/general name and no
    # formatting or validation (beyond type, valid character and
    # length checks above) is needed
    return project_name, project_type


def _safename_to_filepath(safename):
    """
    Convert a project name in "safe" format to a filepath.

    Takes the name of a notebook-specific project directory in
    `davos.DAVOS_PROJECT_DIR` and returns the path to its associated
    Jupyter notebook or Python script file. This is the inverse of
    `_filepath_to_safename()`.

    Parameters
    ----------
    safename : str
        A project directory name in "safe" format.

    Returns
    -------
    str
        The absolute path to the Jupyter notebook (.ipynb) or Python
        script (.py) file associated with the project.
    """
    filepath = safename.replace(PATHSEP_REPLACEMENT, PATHSEP)
    if filepath.endswith('.py'):
        return filepath
    return f'{filepath}.ipynb'


def cleanup_project_dir_atexit(dirpath):
    """
    Remove project directory on interpreter termination, if empty.

    Each Project instance eagerly creates its `.project_dir` on
    instantiation so it's available for use, then if it isn't used,
    removes it in its finalizer method (`Project.__del__`) to avoid
    cluttering up the user's `DAVOS_PROJECT_DIR` with empty directories.
    However, IPython stores its own internal references to objects in
    the user namespace and releases them after the kernel shuts down and
    this module is unloaded, so Projects that exist at interpreter
    shutdown can't be cleaned up. IPython also stores references to any
    objects that appear in cell outputs via its output caching system
    (https://ipython.readthedocs.io/en/stable/interactive/reference.html#output-caching-system)
    so any Project whose repr is displayed in the notebook also won't
    have its reference count drop to zero before shutdown.

    As a backup, each Project instance registers a call to this function
    with `atexit.register()`, so any empty project dirs that still exist
    at shutdown will be caught and removed. This function is defined
    outside the Project class so the atexit registry doesn't store a
    reference to the instance unnecessarily for the whole session.

    Parameters
    ----------
    dirpath : pathlib.Path
        The path to the project directory to be removed.
    """
    _remove_dir_if_empty(dirpath)


def _notebook_path_or_fallback():
    """
    Get the notebook path, or `"davos-fallback"` if it can't be found.

    Any failure of the notebook lookup (no Jupyter server, a kernel run
    through an IDE, a network error, unexpected server output, ...)
    degrades to the generic fallback project with a `UserWarning`, shown
    at most once per session (the lookup's failure is cached, so every
    later call would repeat it); `import davos` must never raise because
    of it.

    Returns
    -------
    str
        The notebook's path or name (a `_FoundPath`), or
        `"davos-fallback"`.
    """
    try:
        return _FoundPath(get_notebook_path())
    except Exception as e:    # pylint: disable=broad-exception-caught
        if not _FALLBACK_WARNED:
            _FALLBACK_WARNED.append(True)
            warn_safely(
                "Failed to identify notebook path "
                f"({type(e).__name__}: {e}). Falling back to generic default "
                "project",
                category=UserWarning
            )
        return "davos-fallback"


def default_project_name():
    """
    Determine the name of the default Project for the current session.

    Returns
    -------
    str
        In a notebook, the notebook's path (or `"davos-fallback"` if it
        can't be determined); in a Jupyter kernel with no notebook
        (e.g., a JupyterLab console), `"davos-fallback"`; in an IPython
        terminal shell,
        `"ipython-shell"`; in a Python script, the script's absolute
        path; in any other plain Python session (REPL, `python -c`),
        `"python-shell"`.
    """
    if config._ipython_shell is None:
        script = getattr(sys.modules.get('__main__'), '__file__', None)
        if isinstance(script, str) and script.endswith('.py'):
            return _FoundPath(Path(script).resolve())
        return "python-shell"
    # a terminal shell's class lives in `IPython.terminal`, which is loaded
    # only when a terminal shell runs (a kernel never loads it, and
    # importing it costs ~40 ms: prompt_toolkit)
    if 'IPython.terminal.interactiveshell' in sys.modules:
        from IPython.terminal.interactiveshell import (    # pylint: disable=import-outside-toplevel
            TerminalInteractiveShell
        )
        if isinstance(config._ipython_shell, TerminalInteractiveShell):
            return "ipython-shell"
    if non_notebook_session() is not None:
        # a kernel with no notebook (e.g., a JupyterLab console)
        return "davos-fallback"
    return _notebook_path_or_fallback()


def get_project(project_name, create=False):
    """
    Get a Project by its name.

    Return the `Project` instance for the project named `project_name`,
    optionally creating it if it doesn't already exist. If the project
    does not exist and `create` is `False`, return `None`
    (mirrors behavior of built-in `dict.get()`)

    Parameters
    ----------
    project_name : str or pathlib.Path
        The name of the project to get. As is the case when creating a
        new `Project` or setting the `davos.project` field, project
        names that represent notebook filepaths may be provided as an
        absolute or relative path, or in the directory-name format of
        earlier davos versions (path separators replaced by "___").
    create : bool, optional
        Whether to create the project if it doesn't already exist
        (default: `False`).

    Returns
    -------
    davos.core.project.Project or None
        The `Project` instance for the project named `project_name`, or
        `None` if the project does not exist and `create` is `False`.

    """
    if create:
        # if we're going to create a Project instance whether the
        # project directory exists or not, no need to check for it first
        return Project(project_name)

    # rather than creating `Project(project_name)` and checking for it
    # in `davos.all_projects`, determine what the project's directory
    # *would* be named and check whether it exists. This avoids creating
    # a bunch of `Project` instances and registering duplicate `atexit`
    # callbacks unnecessarily
    cleaned_name, project_cls = _get_project_name_type(project_name)
    project_dir = DAVOS_PROJECT_DIR.joinpath(_project_folder(cleaned_name))
    if project_dir.is_dir():
        # since we already got the project's name and type above, we can
        # call `type.__call__` directly and bypass the `ProjectChecker`
        # metaclass's `__call__` method.
        return type.__call__(project_cls, cleaned_name)

    # else, the project doesn't exist
    return None


def _prune_dir(dirname):
    """Delete the Project directory `dirname`; no error if another process has just done so."""
    project_dir = DAVOS_PROJECT_DIR.joinpath(dirname)
    # (again: the user may have taken a while to confirm)
    _check_project_location(project_dir, dirname)
    try:
        _delete_project_dir(project_dir)
    except FileNotFoundError:
        if project_dir.exists():
            raise


def prune_projects(yes=False):
    """
    Remove unused local projects.

    Delete any notebook-specific projects from `davos.DAVOS_PROJECT_DIR`
    whose corresponding notebooks no longer exist (i.e., any
    `AbstractProject`s). See "Notes" section below for more info.

    Parameters
    ----------
    yes : bool, optional
        If `True` (default: `False`), don't prompt for confirmation
        before removing each unused project.

    Notes
    -----
    1. By default, user confirmation (y/n input) is required before
       deleting each project, but this can be bypassed by passing
       `yes=True`. Note that if davos's non-interactive mode is enabled
       (i.e., `davos.noninteractive` has been set to `True`), `yes=True`
       *must* be explicitly passed to prune projects. This serves as a
       safeguard against unintentionally deleting projects, since
       non-interactive mode disables all user input and confirmation.
    2. The function will also remove any project directories (other than
       the currently active project's) that contain no installed
       packages. However, this is done silently since the intended
       behavior is for empty projects to be removed automatically when
       the interpreter is shut down -- they're only checked for and
       dealt with here as a fallback in case one somehow sneaks through.
    3. A project whose environment the running interpreter belongs to is
       never removed, nor one whose environment another process is
       creating: with a warning, it is skipped (or, when confirming each
       removal, the latter is shown as "failed to remove").
    """
    if config.noninteractive and not yes:
        raise DavosProjectError(
            "To remove projects when noninteractive mode is enabled, you must "
            "explicitly pass 'yes=True'."
        )

    # dict of projects to remove -- keys: project directory names;
    # values: corresponding notebook filepaths
    to_remove = {}
    # iterate through project directory and do checks manually rather
    # than checking `davos.all_projects` to avoid creating a bunch of
    # Project instances and registering duplicate `atexit` callbacks
    # unnecessarily
    current_project = config.project
    for project_dir in _project_dirs():
        if current_project is not None and project_dir.name == current_project.safe_name:
            # skip the project currently in use
            continue
        try:
            _check_project_location(project_dir, project_dir.name)
        except ProjectEnvironmentError as e:
            # never delete through a link
            warnings.warn(f"Skipping {project_dir}: {e}", category=UserWarning)
            continue

        try:
            name, project_type = _folder_project(project_dir)
        except DavosProjectError:
            # no project name leads here: not davos's to delete
            name, project_type = None, None
        if name is not None and project_type is AbstractProject:
            # the project is notebook-specific and the associated
            # notebook does not exist (i.e., it's an "AbstractProject"):
            # mark it for removal
            if _holds_running_python(project_dir):
                # never delete the environment davos runs in
                warnings.warn(
                    f"Skipping {project_dir}: davos is running in the environment "
                    f"of Project {name!r} ({sys.executable}). To remove it, do "
                    "this in davos run by another Python.",
                    category=UserWarning
                )
                continue
            to_remove[project_dir.name] = name
            continue
        if _dir_is_unused(project_dir):
            # if the project directory is somehow unused (empty, or only
            # its name), clean it up (see "Notes" section of docstring)
            _remove_dir_if_empty(project_dir)

    if yes:
        # don't list to-be-removed projects or prompt for confirmation
        for dirname in to_remove:
            try:
                _prune_dir(dirname)
            except BlockingIOError:
                warnings.warn(
                    f"Skipping {DAVOS_PROJECT_DIR.joinpath(dirname)}: another "
                    "process is using it",
                    category=UserWarning
                )
            except (OSError, ProjectEnvironmentError) as e:
                # go on with the others
                reason = e.reason if isinstance(e, _LockError) else f"{type(e).__name__}: {e}"
                warnings.warn(
                    f"Could not remove {DAVOS_PROJECT_DIR.joinpath(dirname)} ({reason})",
                    category=UserWarning
                )
    elif to_remove:
        # escape codes for styled output
        ansi_bold = '\033[1m'
        ansi_red = '\033[31m'
        ansi_green = '\033[32m'
        ansi_blue = '\033[34m'
        ansi_yellow = '\033[93m'
        ansi_reset = '\033[0m'
        right_arrow = '\u2192'
        current_project_indicator = f'{ansi_bold}{ansi_blue}      {right_arrow}{ansi_reset}'
        # removed/kept/failed to remove/current selection indicators for
        # each project as they're iteratively processed
        statuses = [current_project_indicator] + ["       "] * (len(to_remove) - 1)
        template = f"{ansi_bold}Found {len(to_remove)} unused projects:{ansi_reset}"
        for filepath in to_remove.values():
            template = f"{template}\n{{}} AbstractProject({filepath})"

        for i, (dirname, as_filepath) in enumerate(to_remove.items()):
            prompt = (
                f"{template.format(*statuses)}\n\n"
                f"Remove {ansi_bold}AbstractProject({as_filepath}){ansi_reset}?"
            )
            remove = prompt_input(prompt, default='y')
            if remove:
                try:
                    _prune_dir(dirname)
                except (OSError, ProjectEnvironmentError):
                    statuses[i] = f"{ansi_bold}{ansi_yellow}failed to remove{ansi_reset}"
                else:
                    statuses[i] = f"{ansi_bold}{ansi_red}removed{ansi_reset}"
            else:
                statuses[i] = f"   {ansi_bold}{ansi_green}kept{ansi_reset}"

            if i + 1 < len(to_remove):
                statuses[i + 1] = current_project_indicator
            # update project removal statuses and prompt in place
            if config._ipython_shell is not None:
                # imported here since IPython is only guaranteed to be
                # available when running under it
                from IPython.display import clear_output    # pylint: disable=import-outside-toplevel
                clear_output(wait=False)
        # print final status for all projects processed
        print(template.format(*statuses))
    elif not config.suppress_stdout:
        print("No unused projects found.")


def use_default_project():
    """
    Switch (back) to using the default project.

    Determine the default davos Project from the environment (see
    `default_project_name()`) and set `davos.project` to it. In IPython
    notebooks, this is a notebook-specific project named for the
    notebook's filepath, or `"davos-fallback"` if the path can't be
    found. A Jupyter kernel with no notebook (e.g., a JupyterLab
    console) uses `"davos-fallback"`, and says so in one line. In an
    IPython shell, it is "ipython-shell", shared by all
    IPython shell instances. In a Python script, it is a project named
    for the script's path; in other plain Python sessions, it is
    "python-shell". A worker process that a library started (e.g.,
    joblib's) uses the Project of the process that started it.
    """
    inherited = take_inherited()
    proj_name = default_project_name()
    if inherited is not None and config._ipython_shell is None:
        proj_name = inherited
    if (
            proj_name == "davos-fallback" and
            non_notebook_session() is not None and
            not config.suppress_stdout
    ):
        # only where that is the Project chosen: e.g. a script run from a
        # console (`!python script.py`) inherits JPY_SESSION_NAME, but its
        # Project is the script's
        print("davos: this kernel has no notebook (e.g., it runs a console), "
              "so it uses the shared project 'davos-fallback'. To use another "
              "one, set davos.project.")
    try:
        project = Project(proj_name)
    except DavosProjectError as e:
        # a session name that is no valid project name;
        # `import davos` must not raise
        warn_safely(
            f"The default project name {proj_name!r} is not a valid project "
            f"name ({e}). Falling back to generic default project",
            category=UserWarning
        )
        project = Project("davos-fallback")
    if isinstance(project, AbstractProject):
        # the notebook/script the environment points to does not exist
        # (e.g., a stale JPY_SESSION_NAME); `import davos` must not raise
        warn_safely(
            f"The file for the default project {proj_name!r} does not exist. "
            "Falling back to generic default project",
            category=UserWarning
        )
        project = Project("davos-fallback")
    # `import davos` never raises: a warning from activating the Project
    # is shown, but can't raise (even under `-W error`). (Setting
    # `davos.project` by hand still raises it then, and keeps the old one.)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        config.project = project
    for w in caught:
        # shown where it was given, as it would be without `record`
        warn_safely(w.message, w.category, origin=(w.filename, w.lineno))
