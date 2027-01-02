"""
What a VCS, URL or path requirement asks for, and what an installed copy is from.

Two copies of a distribution can have the same version number and still
differ: two commits of a repository, two archives, two directories.
Installers record where a copy is from in its `direct_url.json`
(https://packaging.python.org/specifications/direct-url/). A copy
without that file is from an index, or from an installer that doesn't
write it, and is never taken for a requested one.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from importlib.metadata import Distribution, distributions
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit, urlunsplit
from urllib.request import url2pathname

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import InvalidWheelFilename, canonicalize_name, parse_wheel_filename

from davos.core.installers.base import installer_env, name_and_version

__all__ = [
    "Copy",
    "DirectRequest",
    "Source",
    "checkout_commit",
    "find_copy",
    "names_commit",
    "parse_direct",
    "same_source",
    "source_from",
    "source_of",
]

_URL_RE = re.compile(r"(?:(?P<vcs>git|hg|svn|bzr)\+)?(?P<url>[A-Za-z][\w.-]+:.*)", re.DOTALL)
_FULL_COMMIT_RE = re.compile(r"[0-9a-f]{40}")
_COMMIT_RE = re.compile(r"[0-9a-f]{7,40}")
# seconds to wait for a repository's list of branches and tags
_REMOTE_TIMEOUT = 60.0


@dataclass(frozen=True)
class Source:
    """Where a copy of a distribution is from."""

    #: without credentials, and without what the other fields say
    url: str
    #: the full commit id (VCS; also the one checked out, for an editable VCS install)
    commit: str | None = None
    subdirectory: str = ""
    is_dir: bool = False
    editable: bool = False
    #: the archive's SHA-256, if known
    sha256: str | None = None

    @property
    def path(self) -> str | None:
        """The local file or directory `url` names, without symbolic links."""
        parts = urlsplit(self.url)
        return os.path.realpath(url2pathname(parts.path)) if parts.scheme == "file" else None

    @property
    def label(self) -> str:
        """This source in a message."""
        if self.commit is not None:
            return f"git commit {self.commit[:8]}"
        return self.path or self.url


@dataclass(frozen=True)
class Copy:
    """A distribution, its version (`None`: known only after the install) and where it is from."""

    name: str
    version: str | None
    source: Source


@dataclass(frozen=True)
class DirectRequest:
    """A requirement that names a repository, an archive or a directory."""

    #: as given: with credentials, without the VCS prefix, `@<ref>` and the fragment
    url: str
    vcs: str | None
    ref: str | None
    #: the distribution's name, if the requirement has it
    name: str | None
    extras: tuple[str, ...]
    subdirectory: str
    editable: bool
    sha256: str | None

    @property
    def not_editable(self) -> str:
        """The requirement of the same commit for an ordinary install, without extras."""
        parts = urlsplit(self.url)
        fields = [("egg", self.name), ("subdirectory", self.subdirectory)]
        return urlunsplit((
            f"{self.vcs}+{parts.scheme}",
            parts.netloc,
            f"{parts.path}@{self.ref}" if self.ref is not None else parts.path,
            parts.query,
            "&".join(f"{key}={value}" for key, value in fields if value),
        ))

    @property
    def source(self) -> Source:
        """What it asks for, as far as that is known without asking the repository."""
        url = _plain(self.url)
        commit = self.ref if self.vcs and _FULL_COMMIT_RE.fullmatch(self.ref or "") else None
        if self.vcs and commit is None and self.ref is not None:
            url = f"{url}@{self.ref}"
        source = Source(url, commit, self.subdirectory, editable=self.editable, sha256=self.sha256)
        return replace(source, is_dir=self.vcs is None and os.path.isdir(source.path or ""))


def _plain(url: str) -> str:
    """`url` without credentials and fragment."""
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc.rpartition("@")[2], parts.path, parts.query, ""))


def parse_direct(requirement: str, *, editable: bool = False) -> DirectRequest | None:
    """`requirement` if it names a repository, archive or directory (`None`: a name to look up)."""
    name: str | None = None
    extras: tuple[str, ...] = ()
    text = requirement
    try:
        req = Requirement(requirement)
    except InvalidRequirement:
        pass
    else:
        if req.url is None:
            if not editable:
                return None
        else:
            name, extras, text = req.name, tuple(sorted(req.extras)), req.url
    match = _URL_RE.fullmatch(text)
    if match is None:
        found = re.fullmatch(r"(.*[^\s\[])\[([^\[\]]*)\]", text)
        if found is not None and not os.path.exists(text):
            text = str(found[1])
            extras = tuple(sorted(e.strip() for e in str(found[2]).split(",")))
        url, vcs = Path(text).expanduser().absolute().as_uri(), None
    else:
        url, vcs = str(match["url"]), match["vcs"]
    parts = urlsplit(url)
    fields = parse_qs(parts.fragment)
    path, ref = parts.path, None
    if vcs is not None and "@" in path:
        path, _, ref = path.rpartition("@")
    if name is None and "egg" in fields:
        with contextlib.suppress(InvalidRequirement):
            egg = Requirement(fields["egg"][0])
            name, extras = egg.name, tuple(sorted(egg.extras))
    if name is None and path.endswith(".whl"):
        with contextlib.suppress(InvalidWheelFilename):
            name = parse_wheel_filename(unquote(path.rpartition("/")[2]))[0]
    return DirectRequest(
        url=urlunsplit((parts.scheme, parts.netloc, path, parts.query, "")),
        vcs=vcs,
        ref=ref or None,
        name=canonicalize_name(name) if name is not None else None,
        extras=extras,
        subdirectory=fields.get("subdirectory", [""])[0].strip("/"),
        editable=editable,
        sha256=fields.get("sha256", [""])[0].lower() or None,
    )


def source_from(document: object) -> Source | None:
    """The source that `document` (the content of a `direct_url.json`) records."""
    if not isinstance(document, dict) or not isinstance(document.get("url"), str):
        return None
    vcs, archive, folder = (document.get(k) for k in ("vcs_info", "archive_info", "dir_info"))
    subdirectory = str(document.get("subdirectory") or "").strip("/")
    source = Source(_plain(str(document["url"])), subdirectory=subdirectory)
    if isinstance(vcs, dict):
        return replace(source, commit=str(vcs.get("commit_id")))
    if isinstance(folder, dict):
        return replace(source, is_dir=True, editable=folder.get("editable") is True)
    if isinstance(archive, dict):
        hashes = archive.get("hashes")
        digest: object = hashes.get("sha256") if isinstance(hashes, dict) else None
        if digest is None:
            # (the older form)
            algorithm, _, value = str(archive.get("hash") or "").partition("=")
            digest = value if algorithm == "sha256" else None
        return replace(source, sha256=digest if isinstance(digest, str) else None)
    return None


def source_of(dist: Distribution) -> Source | None:
    """Where installed distribution `dist` is from (`None` if that isn't recorded)."""
    try:
        document: object = json.loads(dist.read_text("direct_url.json") or "null")
    except (OSError, ValueError):
        return None
    return source_from(document)


def same_source(a: Source, b: Source) -> bool:
    """Whether `a` and `b` are the same commit, archive or directory."""
    if a.is_dir or b.is_dir:
        return a.is_dir == b.is_dir and a.editable == b.editable and a.path == b.path
    if a.subdirectory != b.subdirectory or a.commit != b.commit:
        return False
    if a.commit is not None:
        return True
    if a.sha256 is not None and b.sha256 is not None:
        return a.sha256 == b.sha256
    return a.url == b.url


def checkout_commit(folder: str) -> str | None:
    """The commit checked out in `folder` (`None` if it isn't the top of a git repository)."""
    git = shutil.which("git")
    if git is None or not os.path.exists(os.path.join(folder, ".git")):
        return None
    try:
        return subprocess.run(
            [git, "-C", folder, "rev-parse", "HEAD"],
            capture_output=True, text=True, check=True, env=_git_env(),
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def _git_env() -> dict[str, str]:
    """git's environment: no questions, and no other repository (pip removes these two too)."""
    return {**installer_env(("GIT_DIR", "GIT_WORK_TREE")), "GIT_TERMINAL_PROMPT": "0"}


def _end_group(proc: subprocess.Popen[str]) -> None:
    """
    End `proc`, which was started in a session of its own, and every process it started.

    That they have ended already is no error (macOS: `PermissionError` for
    a group whose processes have all exited), so this never takes the
    place of the exception it is called for.
    """
    with contextlib.suppress(OSError):
        if sys.platform == "win32":
            # (ends a process with its child processes)
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, check=False
            )
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(OSError):
        proc.kill()


def _remote_commit(request: DirectRequest, timeout: float = _REMOTE_TIMEOUT) -> str | None:
    """
    The commit that the branch or tag `request` names has now (`None` if that isn't clear).

    Only the repository's list of branches and tags is read. git leaves
    the connection to helper processes, which are ended too when there is
    no answer within `timeout` seconds or Python is interrupted.
    """
    git = shutil.which("git")
    if git is None or request.vcs != "git":
        return None
    ref = request.ref or "HEAD"
    try:
        with subprocess.Popen(
            [git, "ls-remote", "--", request.url, ref, f"{ref}^{{}}"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, env=_git_env(), start_new_session=True,
        ) as proc:
            try:
                listed = proc.communicate(timeout=timeout)[0]
            except BaseException:
                _end_group(proc)
                raise
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    refs = {name: commit for commit, _, name in (x.partition("\t") for x in listed.splitlines())}
    tag = f"refs/tags/{ref}"
    # (an annotated tag is listed itself, and as `^{}` the commit it is of)
    commits = {
        refs[name]
        for name in (ref, f"refs/heads/{ref}", f"{tag}^{{}}" if f"{tag}^{{}}" in refs else tag)
        if name in refs
    }
    return commits.pop() if len(commits) == 1 else None


def names_commit(request: DirectRequest, commit: str) -> bool:
    """Whether `request` asks for `commit` (a branch or tag: the repository is asked)."""
    if _COMMIT_RE.fullmatch(request.ref or "") and commit.startswith(request.ref or ""):
        return True
    return request.source.commit is None and _remote_commit(request) == commit


def _repository(url: str) -> str:
    """`url` in a form in which two spellings of one repository are mostly equal."""
    return _plain(url).rstrip("/").removesuffix(".git").lower()


def _copies(dirs: Sequence[str]) -> Iterator[Copy]:
    """The distributions in `dirs` that record where they are from, if Python sees them first."""
    for dist in distributions(path=list(dirs)):
        source = source_of(dist)
        known = name_and_version(dist) if source is not None else None
        if source is None or known is None:
            continue
        name = canonicalize_name(known[0])
        first = next((d for d in distributions(name=name, path=list(dirs))), None)
        if first is not None and first.locate_file("") == dist.locate_file(""):
            yield Copy(name, known[1], source)


def _is_archive(request: DirectRequest, copy: Copy, trust_url: bool) -> bool:
    """Whether `copy` is from the archive `request` names."""
    wanted = request.source
    if wanted.path is not None:
        try:
            if copy.source.sha256 is not None:
                with open(wanted.path, "rb") as file:
                    return hashlib.file_digest(file, "sha256").hexdigest() == copy.source.sha256
        except OSError:
            pass
        return False
    if wanted.sha256 is not None and copy.source.sha256 is not None:
        return wanted.sha256 == copy.source.sha256
    return trust_url and same_source(wanted, copy.source)


def find_copy(request: DirectRequest, dirs: Sequence[str], *, trust_url: bool) -> Copy | None:
    """
    The copy in `dirs` that is what `request` asks for, if that can be told without an installer.

    A commit id is compared without the network; for a branch or tag, the
    repository is asked. What an `http(s)` URL holds can change:
    `trust_url` says whether a copy from the same URL counts anyway. A
    directory counts as what it was when it was installed.
    """
    wanted = request.source
    remote: str | None = None
    asked = False
    for copy in _copies(dirs):
        source = copy.source
        if request.name not in (None, copy.name):
            continue
        if wanted.is_dir:
            if same_source(wanted, source):
                return copy
            continue
        if source.is_dir or source.subdirectory != wanted.subdirectory or request.editable:
            continue
        if request.vcs is None:
            if source.commit is None and _is_archive(request, copy, trust_url):
                return copy
            continue
        if source.commit is None:
            continue
        ref = request.ref or ""
        if _COMMIT_RE.fullmatch(ref) and source.commit.startswith(ref):
            return copy
        if wanted.commit is not None or _repository(request.url) != _repository(source.url):
            continue
        if not asked:
            remote, asked = _remote_commit(request), True
        if remote == source.commit:
            return copy
    return None
