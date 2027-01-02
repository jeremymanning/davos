"""pip, driven through `--python <target>` and `--report -` JSON."""

from __future__ import annotations

import configparser
import json
import locale
import os
import re
import site
import subprocess
import sys
import tempfile
from pathlib import Path
from collections.abc import Mapping, Sequence
from dataclasses import replace
from importlib.metadata import distributions
from typing import ClassVar, Final

from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from davos.core.exceptions import InstallerError, UnsafeTargetError
from davos.core.installers.base import (
    PARENT_PTH,
    InstallPlan,
    Installer,
    InstallTarget,
    installer_env,
    same_path,
    visible_site_dirs,
)
from davos.core.installers.sources import (
    Copy,
    parse_direct,
    same_source,
    source_from,
    source_of,
)
from davos.core.onion import InstallerName
from davos.core.process import run_command

__all__ = ["PIP_LOCATION_ENV", "PipInstaller", "location_settings"]

MIN_PIP_VERSION: Final = Version("22.3")  # first pip with the `--python` option

# pip maps every long option to `PIP_<OPTION>`; these would move an install
# (or add requirements) outside the target environment.
PIP_LOCATION_ENV: Final[tuple[str, ...]] = (
    "PIP_TARGET",
    "PIP_PREFIX",
    "PIP_ROOT",
    "PIP_USER",
    "PIP_SRC",
    "PIP_PYTHON",
    "PIP_REQUIREMENT",
    "PIP_EDITABLE",
    # `_PIP_RUNNING_IN_SUBPROCESS` makes pip ignore `--python` entirely
    # (pip/_internal/cli/main_parser.py); the others would stop the install
    # (`PIP_DRY_RUN`) or collide with davos's own `--report`.
    "_PIP_RUNNING_IN_SUBPROCESS",
    "PIP_DRY_RUN",
    "PIP_REPORT",
)


# set by pip's `--python` for the pip it starts in that Python: that one then
# ignores any `python` setting (pip/_internal/cli/main_parser.py)
_RUNS_IN_TARGET: Final = "_PIP_RUNNING_IN_SUBPROCESS"

_version_cache: dict[tuple[str, ...], Version] = {}
_location_cache: dict[tuple[str, ...], Path] = {}

# `pip --version`: "pip 26.3 from /path/to/site-packages/pip (python 3.11)"
_PIP_LOCATION_RE: Final = re.compile(r"^pip \S+ from (.+) \(python [^)]*\)\s*$")

# Runs pip in a conda Project's interpreter as if it were a virtual
# environment whose base is the parent environment (argv: pip's
# `__pip-runner__.py`, the parent's prefix, then pip's arguments). A conda
# environment is no virtual environment, and there pip counts every
# directory on `sys.path` as its own ("If we're not in a virtualenv, all
# paths are considered 'local'", pip/_internal/utils/misc.py `is_local`):
# with `--python`, pip uninstalls a parent package the Project sees through
# `_davos_parent.pth` when it installs another version of it. As in a venv
# Project, pip then leaves the parent alone ("Not uninstalling ...,
# outside environment") and installs into the Project only.
# This relies on two pip internals (pip 26.3): `running_under_virtualenv()`
# is `sys.prefix != sys.base_prefix`, and pip ships `__pip-runner__.py` (what
# its own `--python` runs). test_engine.py's
# `test_pip_in_conda_project_leaves_the_parents_packages_alone` and
# `test_pip_in_a_conda_projects_own_python_leaves_the_parent_alone` guard them.
#
# This pip gets no `--python`, so a `python` in the user's pip configuration
# would count: pip would start itself again with that Python and install
# there. pip's own `--python` tells the pip it starts that it already runs in
# the right Python, with `_PIP_RUNNING_IN_SUBPROCESS`; the runner does the same
# (pip 22.3 to 26.3.1). Should a pip not know that variable, the audit hook
# stops it from starting any command that ends with this pip's own arguments
# (on Windows the event has the command as one string).
_VENV_RUNNER: Final = f"""\
import os, runpy, subprocess, sys
runner, sys.base_prefix = sys.argv[1], sys.argv[2]
sys.base_exec_prefix = sys.base_prefix
del sys.argv[1:3]
sys.argv[0] = runner
os.environ["{_RUNS_IN_TARGET}"] = "1"
own_args = subprocess.list2cmdline(sys.argv[1:])
def stay_here(event, args):
    if event == "subprocess.Popen":
        command = args[1] if isinstance(args[1], str) else subprocess.list2cmdline(args[1])
        if command.endswith(own_args):
            sys.exit(
                f"davos stopped pip: it was about to run with {{args[0]}} instead of the "
                "Project's Python, and to install there. Nothing was installed. Remove the "
                "`python` setting from pip's configuration and smuggle again."
            )
sys.addaudithook(stay_here)
runpy.run_path(runner, run_name="__main__")
"""

# pip configuration keys that move an install (or, `src`, the checkouts of
# editable VCS requirements) out of the target environment; `user` only
# when true (pip's own truth values)
LOCATION_KEYS: Final[frozenset[str]] = frozenset({"target", "prefix", "root", "src", "user"})
_FALSE_VALUES: Final[frozenset[str]] = frozenset({"0", "false", "f", "no", "n", "off", ""})


def _moves_install(key: str, value: str) -> bool:
    """Whether pip setting `key` (normalized) with `value` moves the install."""
    if key not in LOCATION_KEYS:
        return False
    return key != "user" or value.strip().strip("'\"").lower() not in _FALSE_VALUES
# `pip config debug` lines: a variant (`env_var:`, `env:`, `global:`, ...),
# then per file `  <path>, exists: <bool>` and its `    <section>.<key>: <value>`
_DEBUG_FILE_RE: Final = re.compile(r"  (\S.*), exists: (True|False)")
_DEBUG_SETTING_RE: Final = re.compile(r"    ([^.\s]+)\.([^:\s]+): (.*)")
_DEBUG_ENV_VAR_RE: Final = re.compile(r"  PIP_(\w+)=(.*)")


def _file_settings(path: str) -> list[tuple[str, str]]:
    """`(section.key, value)` per setting in pip configuration file `path`, read as pip reads it."""
    parser = configparser.RawConfigParser()
    try:
        parser.read(path, encoding=locale.getpreferredencoding(False))
    except (OSError, UnicodeDecodeError, configparser.Error):
        # pip can't read it either and fails on its own
        return []
    # keys normalized as pip normalizes them (and prints them in `pip config debug`)
    return [
        (f"{section}.{key.lower().replace('_', '-')}", value)
        for section in parser.sections()
        for key, value in parser.items(section)
    ]


def _loads_no_files(lines: Sequence[str]) -> bool:
    """Whether the `pip config debug` lines show `PIP_CONFIG_FILE` set to `os.devnull`.

    pip then loads no configuration file at all (`Configuration.
    _load_config_files`), though `pip config debug` still lists them.
    """
    variant = ""
    for line in lines:
        if not line.startswith(" "):
            variant = line.rstrip(":")
            continue
        file_line = _DEBUG_FILE_RE.fullmatch(line)
        if variant == "env" and file_line is not None:
            return file_line.group(1) == os.devnull
    return False


def location_settings(debug_output: str, *, isolated: bool = False) -> list[tuple[str, str, str]]:
    """`(setting, value, where it is set)` per location setting in `pip config debug` output.

    Every configuration file the output lists as existing is also read
    directly: some pip versions print no settings at all (pip 26.2.2 with
    `user = yes` in a `[global]` section runs `pip config debug` as if
    `--user` were given, so it shows only the per-user files' settings,
    while `pip install` still applies the setting).

    Only the files pip would load are read, as pip decides it: pip lists
    no per-user files when `PIP_CONFIG_FILE` names an existing file or
    pip runs with `--isolated` (`Configuration.iter_config_files`), and
    it loads none of the listed files when `PIP_CONFIG_FILE` is
    `os.devnull`. With `isolated` (pip runs with `--isolated`), the
    `PIP_*` environment variables are skipped too: pip ignores them then,
    though `pip config debug` prints them.
    """
    found: list[tuple[str, str, str]] = []
    source = ""
    lines = debug_output.splitlines()
    read_files = not _loads_no_files(lines)
    for line in lines:
        if not line.startswith(" "):
            source = ""
            continue
        env_var = _DEBUG_ENV_VAR_RE.fullmatch(line)
        if env_var is not None:
            if isolated:
                continue
            key = env_var.group(1).lower().replace("_", "-")
            if _moves_install(key, env_var.group(2)):
                found.append((f"PIP_{env_var.group(1)}", env_var.group(2), "environment variable"))
            continue
        file_line = _DEBUG_FILE_RE.fullmatch(line)
        if file_line is not None:
            source = file_line.group(1) if read_files else ""
            if read_files and file_line.group(2) == "True":
                for name, value in _file_settings(source):
                    key = name.partition(".")[2].lower().replace("_", "-")
                    if _moves_install(key, value) and (name, value, source) not in found:
                        found.append((name, value, source))
            continue
        setting = _DEBUG_SETTING_RE.fullmatch(line)
        if setting is not None and source:
            key = setting.group(2).lower().replace("_", "-")
            entry = (f"{setting.group(1)}.{setting.group(2)}", setting.group(3), source)
            if _moves_install(key, setting.group(3)) and entry not in found:
                found.append(entry)
    return found


def _pip_command() -> list[str]:
    from davos import config

    if config.pip_executable_explicit and config.pip_executable is not None:
        return [config.pip_executable]
    # `-m` puts the working directory on `sys.path`, unless `-P` is given
    safe_path = ["-P"] if sys.flags.safe_path else []
    return [sys.executable, *safe_path, "-m", "pip"]


def _pip_env() -> dict[str, str]:
    """
    The environment pip runs in, in which it sees the same directories as this Python.

    The options this Python was started with decide which those are, and a
    new process doesn't get them (nor does the target's Python, which
    pip's `--python` starts). pip uninstalls a package it replaces from
    the per-user site, if it sees that; davos checks only what this
    Python sees.
    """
    env = installer_env(PIP_LOCATION_ENV)
    if sys.flags.ignore_environment:  # `-E`, `-I`
        env = {k: v for k, v in env.items() if not k.upper().startswith("PYTHON")}
    env.pop("PYTHONNOUSERSITE", None)
    if sys.flags.no_user_site:  # `-s`, `-I`, PYTHONNOUSERSITE
        env["PYTHONNOUSERSITE"] = "1"
    # (Python read the variable when it started, with `-E` too; it may have
    # been set, changed or removed since)
    env["PYTHONUSERBASE"] = site.getuserbase()
    return env


def _linked_parent_prefix(target: InstallTarget) -> str | None:
    """
    The parent environment a conda environment sees through `_davos_parent.pth`.

    `None` if `target` has no such link (it is no Project). Otherwise the
    nearest ancestor of the first directory the link lists that is an
    environment (has `conda-meta` or `pyvenv.cfg`), else that directory.
    A link that can't be read, lists no absolute directory or leads back
    to `target` itself raises `UnsafeTargetError`: pip would count what
    it may list as the Project's own (and may uninstall it).
    """
    link = target.site_packages / PARENT_PTH
    if not link.exists():
        return None
    try:
        lines = link.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as e:
        raise UnsafeTargetError(_bad_link_message(link, f"it can't be read ({e})")) from e
    listed = next((Path(line) for line in lines if line.strip() and Path(line).is_absolute()), None)
    if listed is None:
        raise UnsafeTargetError(_bad_link_message(link, "it lists no absolute directory"))
    parent = next(
        (
            candidate
            for candidate in (listed, *listed.parents)
            if (candidate / "conda-meta").is_dir() or (candidate / "pyvenv.cfg").is_file()
        ),
        listed,
    )
    if same_path(parent, target.prefix) or parent.is_relative_to(target.prefix):
        raise UnsafeTargetError(_bad_link_message(link, "it links the environment to itself"))
    return str(parent)


def _bad_link_message(link: Path, why: str) -> str:
    """Text of the `UnsafeTargetError` for an unusable `_davos_parent.pth`."""
    return (
        f"davos will not run pip in the conda environment of {link}: {why}. "
        "Without the environment it was made from, pip would count that "
        "environment's packages as the Project's own and could uninstall "
        "them. Remove the Project (davos.get_project(<name>).remove()) and "
        "smuggle again."
    )


def _pip_runner() -> Path:
    """The `__pip-runner__.py` of the pip davos runs (what `--python` runs in the target)."""
    cmd = [*_pip_command(), "--version"]
    key = tuple(cmd)
    if key not in _location_cache:
        try:
            out = run_command(cmd, live=False, env={**_pip_env(), _RUNS_IN_TARGET: "1"}).stdout
        except (OSError, subprocess.CalledProcessError) as e:
            raise InstallerError(
                returncode=1, cmd=" ".join(cmd), stderr=f"could not run pip: {e}", show_output=True
            ) from e
        match = _PIP_LOCATION_RE.match(out.strip())
        location = Path(match.group(1)) if match is not None else None
        runner = location / "__pip-runner__.py" if location is not None else None
        if location is None or runner is None or not runner.is_file():
            archive = next(
                (p for p in (location.parents if location is not None else ()) if p.is_file()),
                None,
            )
            what = (
                f"pip runs from inside the file {archive} (a zipapp, such as pip.pyz)"
                if archive is not None
                else f"could not find pip's __pip-runner__.py from {out.strip()!r}"
            )
            raise InstallerError(
                returncode=1,
                cmd=" ".join(cmd),
                stderr=(
                    f"{what}. To install into a conda Project, davos runs pip's "
                    "__pip-runner__.py with the Project's Python, so that pip leaves "
                    "the packages of the environment running davos alone; that needs "
                    "pip installed as a package directory. Set "
                    "davos.config.pip_executable to such a pip, or install with conda."
                ),
                show_output=True,
            )
        _location_cache[key] = runner
    return _location_cache[key]


def _parse_pip_version(text: str) -> Version:
    match = re.match(r"pip (\S+)", text)
    if match is None:
        raise ValueError(f"could not read the pip version from {text!r}")
    try:
        return Version(match.group(1))
    except InvalidVersion as e:
        raise ValueError(f"could not parse the pip version {match.group(1)!r}") from e


class PipInstaller(Installer):
    """pip, run as `pip --python <target python> install ...`."""

    name: ClassVar[InstallerName] = "pip"
    drop_env: ClassVar[tuple[str, ...]] = PIP_LOCATION_ENV

    def _env(self) -> dict[str, str]:
        return _pip_env()

    def _version(self) -> tuple[Version | None, str]:
        """(pip's version, "") or (None, why it could not be determined).

        Cached per pip command, so a changed `config.pip_executable` re-probes;
        failures are not cached (pip may be installed later).
        """
        cmd = [*_pip_command(), "--version"]
        # (without the variable, pip asks the Python of a `python` setting)
        return self._probe_version(
            cmd, _parse_pip_version, _version_cache, set_env={_RUNS_IN_TARGET: "1"}
        )

    def unavailable_reason(self) -> str:
        version, reason = self._version()
        if version is None:
            return f"pip is not usable: {reason}"
        if version < MIN_PIP_VERSION:
            return (
                f"pip {version} is too old: davos needs pip >= {MIN_PIP_VERSION} "
                "for the `--python` option"
            )
        return ""

    def _command(
        self,
        requirements: Sequence[str],
        target: InstallTarget,
        args: Sequence[str],
        extra: Sequence[str],
    ) -> list[str]:
        from davos import config

        # `--src`: pip checks editable VCS requirements out into
        # `sys.prefix/src` only in a virtualenv; anywhere else (e.g. a conda
        # environment) into `<cwd>/src`. Users can't pass `--src` (reserved).
        parent = _linked_parent_prefix(target) if target.kind == "conda" else None
        if parent is not None:
            # a conda Project (also when it is the running environment, e.g.
            # davos run by the Project's own Python with `project = None`):
            # pip runs as in a venv Project (`_VENV_RUNNER`)
            # (`-P`: the working directory is not put on `sys.path`)
            runner = [str(target.python), "-P", "-c", _VENV_RUNNER, str(_pip_runner()), parent]
        else:
            runner = [*_pip_command(), "--python", str(target.python)]
        # `--no-user`: where site-packages isn't writable, pip would otherwise
        # install into the per-user site ("Defaulting to user installation
        # because normal site-packages is not writeable"), which every
        # environment of this Python version shares; after the user's options,
        # so that none of them can undo it
        return [
            *runner,
            "install",
            "--disable-pip-version-check",
            "--src",
            str(target.prefix / "src"),
            *(["--no-input"] if config.noninteractive else []),
            *args,
            *extra,
            "--no-user",
            "--",
            *requirements,
        ]

    def _check_configuration(self, target: InstallTarget, args: Sequence[str]) -> None:
        """Refuse a pip configuration that would install outside `target`.

        pip reads configuration files (and `PIP_CONFIG_FILE`) for every run;
        `target`, `prefix`, `root`, `src` or a true `user` in any of them
        would move (part of) the install out of the target environment.
        `pip config debug` is run exactly as the install would run pip
        (same pip, `--python`, environment, and `--isolated` when the
        install's options include it: pip then skips the per-user files
        and the `PIP_*` variables).
        """
        isolated = "--isolated" in args
        isolation = ["--isolated"] if isolated else []
        cmd = [*_pip_command(), *isolation, "--python", str(target.python), "config", "debug"]
        settings = location_settings(self._run(cmd, live=False).stdout, isolated=isolated)
        if settings:
            listed = "; ".join(f"{key} = {value} (in {where})" for key, value, where in settings)
            raise UnsafeTargetError(
                f"pip's configuration sets {listed}, so pip would install outside "
                f"{target.prefix}. davos installs only into it: remove the setting (or "
                "point PIP_CONFIG_FILE at a configuration without it) and smuggle again."
            )

    # pip sees the parent's packages (through `_davos_parent.pth`), so it
    # is never given `pins`; in a conda Project it runs as in a venv, so it
    # never uninstalls them either (`_VENV_RUNNER`)
    def dry_run(
        self,
        requirements: Sequence[str],
        target: InstallTarget,
        args: Sequence[str],
        *,
        pins: Mapping[str, str] | None = None,
    ) -> InstallPlan:
        self._check_configuration(target, args)
        new, requested = self._report(requirements, target, args)
        anew: tuple[str, ...] = ()
        if requested is None and any(parse_direct(req) is not None for req in requirements):
            # pip takes any copy of the same version for what a URL asks for,
            # wherever that copy is from: ask it what the URL has
            probe = [*args, "--ignore-installed", "--no-deps"]
            _, requested = self._report(requirements, target, probe)
            if requested is not None:
                dirs = visible_site_dirs(target)
                dist = next(iter(distributions(name=requested.name, path=dirs)), None)
                installed = source_of(dist) if dist is not None else None
                if installed is None or not same_source(installed, requested.source):
                    new[requested.name] = requested.version
                    anew = ("--force-reinstall", "--no-deps")
        plan = self._plan_from_new_versions(new, target)
        return replace(plan, requested=requested, anew=anew)

    def _report(
        self, requirements: Sequence[str], target: InstallTarget, args: Sequence[str]
    ) -> tuple[dict[str, str | None], Copy | None]:
        """
        What pip would install (name -> version), according to a dry run.

        Also the one of them that a VCS, URL or path requirement asks for.
        """
        with tempfile.TemporaryDirectory(prefix="davos-pip-") as tmp:
            report_file = Path(tmp) / "report.json"
            extra = ["--dry-run", "--quiet", "--report", str(report_file)]
            cmd = self._command(requirements, target, args, extra)
            self._run(cmd, live=False)
            new: dict[str, str | None] = {}
            requested = None
            try:
                report = json.loads(report_file.read_text(encoding="utf-8"))
                for item in report["install"]:
                    name, version = item["metadata"]["name"], item["metadata"]["version"]
                    new[name] = version
                    source = source_from(item["download_info"])
                    if item["requested"] and item["is_direct"] and source is not None:
                        requested = Copy(canonicalize_name(name), version, source)
            except (OSError, ValueError, KeyError, TypeError) as e:
                found, _ = self._version()
                raise self._unreadable_output(cmd, "installation report", found, e) from e
        return new, requested

    def install(
        self,
        requirements: Sequence[str],
        target: InstallTarget,
        args: Sequence[str],
        *,
        live: bool,
        pins: Mapping[str, str] | None = None,
    ) -> None:
        self._check_configuration(target, args)
        self._run(self._command(requirements, target, args, []), live=live)
