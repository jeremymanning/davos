"""
Davos's global configuration object.

The `DavosConfig` class is a singleton whose instance is accessible as
`davos.config`. The config object defines attributes whose values
determine various aspects of the package's behavior. Most of these
attributes can be set by the user to control how, where, and when
smuggled packages are installed. Others are read-only fields that store
information about the notebook environment into which `davos` was
imported and whether or not it supports various `davos` functionality.
The config object's repr displays the current values of all fields, and
multiple fields can be set simultaneously via the `davos.configure()`
function. As of v0.2, `davos.config` fields can also be accessed and set
via attributes of the top-level `davos` module.
"""


__all__ = ['DavosConfig']


import contextlib
import os
import pprint
import shutil
import site
import sys
import sysconfig
import traceback
import warnings
from io import StringIO
from os.path import expandvars
from pathlib import Path

from davos.core.exceptions import (
    DavosConfigError,
    ProjectNotebookNotFoundError,
    warn_safely
)

# the longest `restart_timeout` (seconds, about 31 years): Python's
# `time.sleep` can't wait much longer (about 9.2e9 s) and raises
# `OverflowError` beyond it
_MAX_RESTART_TIMEOUT = 10**9


def _env_allows_outside_project():
    """Whether `DAVOS_ALLOW_OUTSIDE_PROJECT` pre-answers "yes"."""
    from davos.core.consent import env_allows_outside_project
    return env_allows_outside_project()


def _reactivate(project, path):
    """Activate `project` (if any) again, without warnings or errors; `path` was `sys.path` then."""
    if project is not None:
        with warnings.catch_warnings(), contextlib.suppress(Exception):
            warnings.simplefilter('ignore')
            project.activate()
    # (the same entries, where they were)
    if sorted(sys.path, key=str) == sorted(path, key=str):
        sys.path[:] = path


class SingletonConfig(type):
    """Metaclass that enforces singleton behavior for `DavosConfig`"""

    __instance = None

    def __call__(cls, *args, **kwargs):
        if cls.__instance is None:
            cls.__instance = super().__call__(*args, **kwargs)
        return cls.__instance


class DavosConfig(metaclass=SingletonConfig):
    """
    The global `davos` config object.

    Defines the following fields:

        **Configurable fields**:
            active : bool
                Whether the `davos` parser should be run on subsequent
                input (cells, in Jupyter/Colab notebooks, lines in pure
                Python; default: `True`)
            allow_outside_project : bool
                If `True`, installing smuggled packages outside a Project
                (with `project` set to `None`) is allowed without asking
                (default: `False`, or `True` if the environment variable
                `DAVOS_ALLOW_OUTSIDE_PROJECT` is `1`, `true` or `yes` when
                `davos` is imported). See `davos.core.consent`.
            auto_rerun : bool
                If `True` (default: `False`), automatically restart the
                interpreter session and rerun previously executed code
                upon smuggling a package that cannot be dynamically
                reloaded (Note: currently implemented for Jupyter
                notebooks only)
            bubbles : bool
                Whether smuggled packages that conflict with already
                imported ones are loaded in isolated "bubbles" (default:
                `True`). In 0.3.0.dev0 every smuggle is unbubbled
                regardless of this setting; bubbles arrive in a later
                milestone.
            confirm_install : bool
                If `True` (default: `False`), prompt for user input
                before installing any smuggled packages not already
                available locally.
            noninteractive : bool
                If `True` (default: `False`) run `davos` in
                non-interactive mode. All user input and confirmation
                will be disabled. **Note**: In Jupyter environments, the
                value of `auto_rerun` will determine whether `davos`
                restarts the kernel or throws an error when a smuggled
                package cannot be dynamically reloaded.
            pip_executable : str of pathlib.Path
                The path to the `pip` executable that should be used.
                Must be a path to a real file. Defaults to automatically
                discovered executable, if available. Installs use it
                only once it has been assigned explicitly (see
                `pip_executable_explicit`); until then, pip is run as
                `<running Python> -m pip`.
            project : davos.core.project.ConcreteProject
                The "Project" environment into which smuggled packages
                should be installed. The default is a notebook-specific
                Project whose name is the path to the current notebook.
                This field may also be specified as a `str` or
                `pathlib.Path`, which will be converted to a
                `ConcreteProject` instance on assignment. If set to
                `None`, smuggled packages will be installed into the
                regular Python environment rather than isolated in a
                Project, but only after consent: a `[y/N]` prompt
                (default no; refused when no one can answer), or an
                opt-in ahead of time through `allow_outside_project`.
                Projects are a virtual environment-like
                construct specific to `davos`. For additional info, see
                https://github.com/ContextLab/davos#readme and
                the `davos.core.project` module.
            restart_timeout : int or float
                How many seconds `davos` waits for the notebook to
                restart the kernel after asking it to (with `auto_rerun`
                set) before it raises the conflict error with a note on
                restarting by hand (default: `30`). Must be greater than
                0 and at most 1,000,000,000 (about 31 years).
            suppress_stdout: bool
                If `True` (default: `False`), suppress all unnecessary
                output issued by the program. This is often useful when
                smuggling packages that need to install many
                dependencies and therefore generate extensive output.
        **Read-only fields**:
            conda_avail : bool
                Whether or not `conda` or `mamba` is installed and
                usable from the Python interpreter
            environment : {'Python', 'IPython>=7.0', 'Colaboratory'}
                The environment in which `davos` is running. Determines
                which interchangeable implementation functions are used,
                whether certain config fields are writable, and various
                other behaviors.
            ipython_shell : IPython.core.interactiveshell.InteractiveShell
                The global `IPython` interactive shell instance.
            pip_executable_explicit : bool
                Whether `pip_executable` has been assigned explicitly
                (and is therefore used for installs).
            smuggled : dict
                A cache of packages previously smuggled during the
                current interpreter session, implemented as a dict whose
                keys are package names and whose values are the
                arguments supplied via the corresponding Onion comment.
                The cache is implemented as such so that altering any
                arguments passed to the installer will prompt a
                re-installation. It is emptied when the Project in use is
                removed.
    """

    # the fields' accessors are documented in the class docstring
    # pylint: disable=missing-function-docstring

    def __init__(self):
        ########################################
        #           READ-ONLY FIELDS           #
        ########################################
        try:
            # (function exists globally when imported into IPython context)
            self._ipython_shell = get_ipython()
        except NameError:
            # see _block_greedy_ipython_completer() docstring
            _block_greedy_ipython_completer()
            # imported from a non-interactive Python script
            self._ipython_shell = None
            self._environment = 'Python'
        else:
            import IPython

            if IPython.version_info[:2] < (7, 34):
                _msg = (f"davos requires IPython>=7.34 (found "
                        f"{IPython.__version__}); smuggle statements will "
                        f"not be available in this IPython session. Use "
                        f"davos.smuggle() from Python code, or upgrade "
                        f"IPython.")
                warn_safely(_msg, category=RuntimeWarning)
                self._ipython_shell = None
                self._environment = 'Python'
            else:
                # a terminal shell's class lives in `IPython.terminal`, which
                # is loaded only when a terminal shell runs (a kernel never
                # loads it, and importing it costs ~40 ms: prompt_toolkit)
                if 'IPython.terminal.interactiveshell' in sys.modules:
                    from IPython.terminal.interactiveshell import (
                        TerminalInteractiveShell
                    )
                    if isinstance(self._ipython_shell, TerminalInteractiveShell):
                        _msg = ("davos does not officially support IPython "
                                "terminal shells. Some features may not work "
                                "as expected.")
                        warn_safely(_msg, category=RuntimeWarning)
                if 'google.colab' in str(self._ipython_shell):
                    self._environment = 'Colaboratory'
                else:
                    self._environment = 'IPython>=7.0'
        self._default_pip_executable = self._find_default_pip_executable()
        self._ipy_showsyntaxerror_orig = None
        # `smuggled` is shown in insertion order (a history of smuggles)
        self._repr_formatter = pprint.PrettyPrinter(sort_dicts=False)
        self._smuggled = {}
        self._stdlib_modules = frozenset(sys.stdlib_module_names)
        ########################################
        #          CONFIGURABLE FIELDS         #
        ########################################
        self._active = True
        self._allow_outside_project = _env_allows_outside_project()
        self._outside_project_consent = None
        self._auto_rerun = False
        self._bubbles = True
        self._confirm_install = False
        self._noninteractive = False
        self._project = None
        self._restart_timeout = 30.0
        self._suppress_stdout = False
        self._pip_executable = self._default_pip_executable
        self._pip_executable_explicit = False

    def __repr__(self):
        cls_name = self.__class__.__name__
        base_indent = len(cls_name) + 1
        attrs_in_repr = [
            'active',
            'allow_outside_project',
            'auto_rerun',
            'bubbles',
            'conda_avail',
            'confirm_install',
            'environment',
            'ipython_shell',
            'noninteractive',
            'pip_executable',
            'project',
            'restart_timeout',
            'suppress_stdout',
            'smuggled'
        ]
        newline_delim = ',\n' + ' ' * base_indent
        last_item_ix = len(attrs_in_repr) - 1
        stream = StringIO()
        stream.write(f'{cls_name}(')
        for i, attr_name in enumerate(attrs_in_repr):
            attr_indent = base_indent + len(attr_name) + 1
            is_last = i == last_item_ix
            stream.write(f'{attr_name}=')
            if attr_name == 'conda_avail':
                # computed, not stored
                value = self.conda_avail
            else:
                value = getattr(self, f'_{attr_name}')
            self._repr_formatter._format(value,
                                         stream=stream,
                                         indent=attr_indent,
                                         allowance=int(not is_last),
                                         context={},
                                         level=0)
            if not is_last:
                stream.write(newline_delim)
        repr_ = stream.getvalue()
        stream.close()
        return repr_ + ')'

    @property
    def auto_rerun(self):
        return self._auto_rerun

    @auto_rerun.setter
    def auto_rerun(self, value):
        if not isinstance(value, bool):
            raise DavosConfigError('auto_rerun',
                                   "field may be 'True' or 'False'")
        if value and self._environment == 'Colaboratory':
            # False (the default) is the only value in Colab
            raise DavosConfigError(
                'auto_rerun',
                'automatic rerunning of cells not available in Colaboratory'
            )
        self._auto_rerun = value

    @property
    def conda_avail(self) -> bool:
        """Whether conda or mamba is available (read-only)."""
        # imported lazily: the installers import davos.core.exceptions/config
        from davos.core.installers import get_installer
        return any(get_installer(name).available() for name in ('conda', 'mamba'))

    @conda_avail.setter
    def conda_avail(self, _):
        raise DavosConfigError('conda_avail', 'field is read-only')

    @property
    def bubbles(self) -> bool:
        return self._bubbles

    @bubbles.setter
    def bubbles(self, value):
        if not isinstance(value, bool):
            raise DavosConfigError('bubbles', "field may be 'True' or 'False'")
        self._bubbles = value

    @property
    def confirm_install(self):
        return self._confirm_install

    @confirm_install.setter
    def confirm_install(self, value):
        if not isinstance(value, bool):
            raise DavosConfigError('confirm_install',
                                   "field may be 'True' or 'False'")
        if self._noninteractive and value:
            raise DavosConfigError('confirm_install',
                                   "field may not be 'True' in noninteractive "
                                   "mode")
        self._confirm_install = value

    @property
    def environment(self):
        return self._environment

    @environment.setter
    def environment(self, _):
        raise DavosConfigError('environment', 'field is read-only')

    @property
    def ipython_shell(self):
        return self._ipython_shell

    @ipython_shell.setter
    def ipython_shell(self, _):
        raise DavosConfigError('ipython_shell', 'field is read-only')

    @property
    def noninteractive(self):
        return self._noninteractive

    @noninteractive.setter
    def noninteractive(self, value):
        if not isinstance(value, bool):
            raise DavosConfigError('noninteractive',
                                   "field may be 'True' or 'False'")
        if value and self._environment == 'Colaboratory':
            # False (the default) is the only value in Colab
            raise DavosConfigError(
                'noninteractive',
                "noninteractive mode not available in Colaboratory"
            )
        if value and self._confirm_install:
            warnings.warn(
                "noninteractive mode enabled, setting `confirm_install = False`"
            )
            self._confirm_install = False
        self._noninteractive = value

    @property
    def pip_executable(self) -> str | None:
        return self._pip_executable

    @pip_executable.setter
    def pip_executable(self, exe_path):
        try:
            exe_path = Path(expandvars(exe_path)).expanduser().resolve(strict=True)
        except RuntimeError as e:
            # (`~user` of no user; or, before Python 3.13, a loop of links)
            raise DavosConfigError('pip_executable', f"can't find '{exe_path}' ({e})") from e
        except FileNotFoundError as e:
            raise DavosConfigError(
                'pip_executable',  f"No such file or directory: '{exe_path}'"
            ) from e
        if str(exe_path) != self._pip_executable:
            if not exe_path.is_file():
                raise DavosConfigError(
                    'pip_executable', f"'{exe_path}' is not an executable file"
                )
            self._pip_executable = str(exe_path)
        self._pip_executable_explicit = True

    @property
    def pip_executable_explicit(self) -> bool:
        return self._pip_executable_explicit

    @property
    def allow_outside_project(self) -> bool:
        return self._allow_outside_project

    @allow_outside_project.setter
    def allow_outside_project(self, value):
        if not isinstance(value, bool):
            raise DavosConfigError('allow_outside_project',
                                   "field may be 'True' or 'False'")
        self._allow_outside_project = value

    @property
    def project(self):
        return self._project

    @project.setter
    def project(self, proj):
        from davos.core.project import AbstractProject, ConcreteProject, Project
        if proj is None or isinstance(proj, ConcreteProject):
            pass
        elif isinstance(proj, AbstractProject):
            raise ProjectNotebookNotFoundError(
                "The notebook associated with this Project does not exist: "
                f"{proj.name!r}. If the notebook has been moved or renamed, "
                "you can point the Project to its new location with:\n\t"
                "`<project>.rename('<new_notebook_path>')`\nor remove the "
                "project fully with:\n\t`<project>.remove()`"
            )
        elif isinstance(proj, (str, Path)):
            proj = Project(proj)
            if isinstance(proj, AbstractProject):
                raise ProjectNotebookNotFoundError(
                    "To use a project associated with a specific notebook, "
                    "the specified path must point to an existing Jupyter "
                    f"notebook ('.ipynb') file. {proj.name!r} could not be "
                    "found."
                )
        else:
            raise DavosConfigError(
                'project',
                "the project may be set using a str, pathlib.Path, "
                "davos.Project instance, or None"
            )
        # the old Project's environment leaves `sys.path`, the new one's
        # joins it (or will, once its environment is created)
        old_proj = self._project
        if proj is old_proj:
            # already the active Project (or still none): nothing changes
            return
        path = list(sys.path)
        if old_proj is not None:
            old_proj.deactivate()
        try:
            if proj is not None:
                proj.activate()
        except BaseException:
            # e.g. a warning turned into an error: keep the old Project,
            # without letting the restore raise (or warn) a second time
            if proj is not None:
                proj.deactivate()
            _reactivate(old_proj, path)
            raise
        self._project = proj
        if proj is None:
            # Projects are off: ask before davos may install into the
            # running environment (the answer is stored on the config)
            from davos.core.consent import request_outside_project_consent
            request_outside_project_consent()
        else:
            self._outside_project_consent = None

    @property
    def restart_timeout(self) -> float:
        return self._restart_timeout

    @restart_timeout.setter
    def restart_timeout(self, value):
        # compared without converting to float (an int too large for a
        # float, e.g. 10**400, would raise OverflowError); NaN and
        # infinities fail the comparison
        if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not 0 < value <= _MAX_RESTART_TIMEOUT
        ):
            raise DavosConfigError(
                'restart_timeout',
                "field may be a number of seconds greater than 0 and at most "
                f"{_MAX_RESTART_TIMEOUT:,} (an int or a float)"
            )
        self._restart_timeout = float(value)

    @property
    def smuggled(self):
        return self._smuggled

    @smuggled.setter
    def smuggled(self, _):
        raise DavosConfigError('smuggled', 'field is read-only')

    @property
    def suppress_stdout(self):
        return self._suppress_stdout

    @suppress_stdout.setter
    def suppress_stdout(self, value):
        if not isinstance(value, bool):
            raise DavosConfigError('suppress_stdout',
                                   "field may be 'True' or 'False'")
        self._suppress_stdout = value

    def _state_restorer(self):
        """
        Remember every writable field, and what its setter has changed elsewhere.

        Returns
        -------
        callable
            Takes no arguments and puts all of it back: the fields, the
            Project on `sys.path`, the parser, and the name `smuggle`. It
            asks nothing, warns of nothing and raises no `Exception`.
        """
        # (not through the setters: they depend on each other, can ask and
        # warn, and mark `pip_executable` as assigned)
        fields = {
            name: getattr(self, name) for name in (
                '_active', '_allow_outside_project', '_auto_rerun', '_bubbles',
                '_confirm_install', '_noninteractive', '_outside_project_consent',
                '_pip_executable', '_pip_executable_explicit', '_restart_timeout',
                '_suppress_stdout'
            )
        }
        project = self._project
        path = list(sys.path)
        shell = self._ipython_shell
        if shell is not None:
            transformers = list(shell.input_transformers_post)
            had_smuggle = 'smuggle' in shell.user_ns
            smuggle = shell.user_ns.get('smuggle')

        def restore():
            for name, value in fields.items():
                setattr(self, name, value)
            if shell is not None:
                shell.input_transformers_post[:] = transformers
                if had_smuggle:
                    shell.user_ns['smuggle'] = smuggle
                else:
                    shell.user_ns.pop('smuggle', None)
            if self._project is not project:
                if self._project is not None:
                    with contextlib.suppress(Exception):
                        self._project.deactivate()
                self._project = project
                _reactivate(project, path)

        return restore

    def _find_default_pip_executable(self) -> str | None:
        """
        Finds the pip executable in the current Python environment and
        returns its path, or `None` if there isn't one. Never raises.

        The result is kept for display and backward compatibility; the
        installers use `sys.executable -m pip` unless the user assigns
        `davos.config.pip_executable` explicitly.

        Returns
        -------
        str or None
            absolute path to the default pip executable, if found
        """
        if self._environment == 'Colaboratory':
            # Colab currently has a custom `pip` executable installed in
            # a non-standard location, so check that (hard-coded) first,
            # but still check the other locations after in case they
            # ever update it.
            expected_pip_exe_colab = '/usr/local/bin/pip'
            if Path(expected_pip_exe_colab).is_file():
                return expected_pip_exe_colab
        # possible locations for pip executable in standard setups.
        # These are based on how pip internally locates its executable
        # in order to uninstall itself, plus a few additional
        # possibilities to handle edge cases. See:
        #   - https://github.com/pypa/pip/pull/10358
        #   - python.org discussion thread:
        # https://discuss.python.org/t/proper-way-to-determine-install-location-of-console-scripts/7188
        #   - https://github.com/pypa/pip/blob/3fe826c/src/pip/_internal/locations.py#L63-L91
        #   - https://github.com/pypa/pip/blob/7ff4da6/src/pip/_internal/locations/__init__.py
        try:
            scripts_dir = Path(sysconfig.get_path('scripts'))
            user_scripts_dir = Path(
                sysconfig.get_path('scripts', f'{os.name}_user')
            )
            user_base = Path(site.getuserbase())
            user_site = Path(site.getusersitepackages())
        except (KeyError, OSError):
            # unusual platform/scheme: only check the interpreter's own
            # locations
            scripts_dir = user_scripts_dir = user_base = user_site = None
        exe_names = ('pip.exe', 'pip') if os.name == 'nt' else ('pip',)
        bin_dirs = [
            # normal install, newer pip versions
            scripts_dir,
            # normal install, older pip versions
            Path(sys.prefix, 'bin'),
            Path(sys.exec_prefix, 'bin'),
            # Windows
            Path(sys.prefix, 'Scripts'),
            Path(sys.exec_prefix, 'Scripts'),
            # prefixes can be configured when building the interpreter,
            # so also try checking another way on the off chance the
            # user has an unusual/custom Python build
            Path(sys.executable).parent,
            # check possible locations for user-level installation only
            # if a "normal" interpreter-specific installation isn't
            # found, since user install is non-default and generally a
            # fallback solution for when user doesn't have access to the
            # part of the filesystem where the interpreter lives
            # user install, newer pip versions
            user_scripts_dir,
            # user install, older pip versions
            None if user_base is None else user_base / 'bin',
            # some linux distros patch console script locations in weird
            # ways...
            None if user_site is None else user_site / 'bin'
            # ^note: in many cases, some of these will be duplicates
        ]
        for bin_dir in bin_dirs:
            if bin_dir is None:
                continue
            for exe_name in exe_names:
                location = bin_dir / exe_name
                try:
                    if location.is_file():
                        return str(location)
                except OSError:
                    # e.g., PermissionError on an unreadable parent
                    # directory (Path.is_file raises it before 3.12/3.13)
                    continue
        if self._environment == 'Colaboratory':
            # Can also fall back to checking $PATH in Colab, but can't
            # assume this for a regular Jupyter notebook -- if the
            # kernel is running in a virtual environment, this would
            # give us the pip executable for the notebook server
            # environment instead
            return shutil.which('pip')
        return None


def _block_greedy_ipython_completer():
    """
    Prevent `IPython` autocomplete from preemptively importing `davos`.

    `IPython` uses "greedy" TAB-completion, meaning that in some cases,
    it will proactivly execute code in order to provide autocomplete
    suggestions. For instance, if the user presses the TAB key while
    typing an `import` statement, `IPython` will actually import the
    module internally to generate suggestions from the names available
    in its namespace. And because Python caches the module in
    `sys.modules` during this initial "hidden" `import`, any top-level
    (initialization) code it contains is skipped for all subsequent
    imports.

    This is particularly problematic for packages that set
    `IPython`- or notebook-specific options or behaviors on import (like
    `davos`) because the autocomplete mechanism imports them *outside*
    the `IPython` environment. To prevent this, `davos` parses the stack
    trace for any calls originating from IPython's autocomple module
    (`IPython.core.completerlib`) and, if any are found, removes
    the relevant `davos` modules from `sys.modules` so they're reloaded
    when *actually* imported from the notebook. It then raises a generic
    exception that triggers the autocomple process to exit.

    See Also
    --------
    IPython.core.completerlib.try_import :
        runs import statements to generate autocomplete suggestions

    Notes
    -----
    `IPython`'s greedy completion behavior is enabled by default and can
    be disabled by running the following "magic" commands:
    ```python
    %config IPCompleter.greedy = False
    %config IPCompleter.use_jedi = False
    ```
    or the setting the following options in the `IPython` config
    file:
    ```python
    c.IPCompleter.greedy = False
    c.IPCompleter.use_jedi = False
    ```
    """
    # extract 20 most recent entries. Completer module usually appears
    # ~12 entries deep, after davos & importlib, so add small buffer to
    # be safe and start searching from oldest.
    stack_trace = traceback.extract_stack(limit=20)
    # drop most recent 3 frames, which will always be internal davos
    # calls due to package layout
    for frame in stack_trace[:-3]:
        if frame.filename.endswith('IPython/core/completerlib.py'):
            # if stack contains calls to functions in completer module,
            # remove davos.core & davos.core.config from sys.modules so
            # they're reloaded when imported for real and raise generic
            # exception to make completer function return early.
            del sys.modules['davos.core']
            del sys.modules['davos.core.config']
            # pylint: disable=broad-exception-raised
            raise Exception
