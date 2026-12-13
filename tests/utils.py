"""shared utilities for davos tests"""

import functools
import html
import inspect
import json
import math
import os
import re
import signal
import sys
import time
import types
from collections.abc import Sequence
from contextlib import redirect_stdout

# use typing generics for compatibility with Python 3.6
from typing import (
    Any,
    Callable,
    Dict,
    Generic,
    List,
    NoReturn,
    Optional,
    overload,
    Pattern,
    Tuple,
    Type,
    TypeVar,
    Union
)

if sys.version_info < (3, 8):
    import importlib_metadata as metadata
    from typing_extensions import Literal, TypedDict
else:
    from importlib import metadata
    from typing import Literal, TypedDict

import IPython
from IPython.core.ultratb import FormattedTB
from IPython.display import display_html
from packaging.requirements import Requirement


_E = TypeVar('_E', bound=BaseException)
_E1 = TypeVar('_E1', bound=BaseException)
_F = TypeVar('_F', bound=Callable[..., None])
_T = TypeVar('_T')
_IpyVersions = Literal['5.5.0', '7.3.0', '7.15', '7.16', '7.31', 'latest']
_StrOrListStr = TypeVar('_StrOrListStr', str, List[str])
_NbTypes = Literal['colab', 'jupyter']


class _DecoratorData(TypedDict):
    name: str
    args: tuple
    kwargs: Dict[str, Any]


########################################
#           EXCEPTION CLASSES          #
########################################
class DavosTestingError(Exception):
    """Base class for Davos testing-related errors"""


class DavosAssertionError(DavosTestingError, AssertionError):
    """Subclasses AssertionError for pytest-specific handling"""


class TestingEnvironmentError(DavosAssertionError, OSError):
    """Raised due to issues with the testing environment"""


class TestTimeoutError(DavosAssertionError):
    """Raised if a test exceeds its timeout limit"""


########################################
#           HELPER FUNCTIONS           #
########################################
def expected_parser_output(
        name: str,
        as_: Optional[str] = None,
        args_str: Optional[str] = None,
        installer: str = 'pip'
) -> List[str]:
    """
    The input transformer's output for a single smuggled name.

    The binding is `as_`, else `name`; a dotted `name` without `as_`
    binds its top-level package (`smuggle a.b` -> `a = smuggle("a.b",
    top_level=True)`).
    """
    top_level = ''
    if as_ is not None:
        binding = as_
    elif '.' in name:
        binding = name.split('.', maxsplit=1)[0]
        top_level = ', top_level=True'
    else:
        binding = name
    onion = '' if args_str is None else f", {f'{installer}: {args_str}'!r}"
    return [f'{binding} = smuggle("{name}"{onion}{top_level})\n']


def format_traceback(err: _E) -> str:
    tb_formatter = FormattedTB('Context', 'NoColor')
    structured_tb: List[str] = tb_formatter.structured_traceback(
        type(err), err, err.__traceback__
    )
    tb_string: str = tb_formatter.stb2text(structured_tb)
    return html.escape(tb_string)


@overload
def install_davos(
        source: Literal['conda'],
        ref: Optional[str],
        fork: None
) -> NoReturn: ...
@overload
def install_davos(
        source: Literal['github'],
        ref: Optional[str],
        fork: Optional[str]
) -> None: ...
@overload
def install_davos(
        source: Literal['pip', 'pypi', 'testpypi'],
        ref: Optional[str],
        fork: None
) -> None: ...
def install_davos(
        source: Literal['conda', 'github', 'pip', 'pypi', 'testpypi'] = 'github',
        ref: Optional[str] = None,
        fork: Optional[str] = None
) -> None:
    """
    Install a version or revision of davos from the specified source.

    Parameters
    ----------
    source : {'github', 'pip', 'pypi', 'testpypi', 'conda'}, optional
        The remote source from which to install `davos`. `'github'`
        (default) is generally used for CI tests, `'pip'`/`'pypi'` for
        full releases, and `'testpypi'` for test releases.
    ref : str, optional
        The version or revision of `davos` to install. If `source` is
        `'github'`, this can be a branch, commit hash, or tag.
        Otherwise, this may be a valid version string to install from
        the given source. Defaults to most recent revision on the
        default branch of the specified `fork` (GitHub) or the latest
        release version (other sources).
    fork : str, optional
        Optionally, the fork (GitHub username) to install from. Defaults
        to the base repository (ContextLab). If `source` is not
        `'github'`, this has no effect.
    """
    source = source.lower()
    if source == 'github':
        if fork is None:
            fork = 'ContextLab'
        name = f'git+https://github.com/{fork}/davos.git'
        if ref is not None:
            name += f'@{ref}'
        name += '#egg=davos'
    elif source in ('pip', 'pypi', 'testpypi'):
        name = 'davos'
        if source == 'testpypi':
            name = '--index-url https://test.pypi.org/simple/ ' + name
        if ref is not None:
            name += f'=={ref}'
    elif source == 'conda':
        raise NotImplementedError(
            "conda installation is not supported in Colaboratory"
        )
    else:
        raise ValueError(f"Invalid source '{source}'")

    # noinspection PyUnresolvedReferences
    return_code: int = IPython.core.interactiveshell.system(f'pip install {name}')
    if return_code != 0:
        raise DavosTestingError(
            f"Failed to install 'davos'. Ran command:\n\t`pip install {name}`"
        )


def is_imported(dist_name: str) -> bool:
    if dist_name in sys.modules:
        return True
    if any(pkg.startswith(f'{dist_name}.') for pkg in sys.modules):
        return True
    return False


def is_installed(pkg_name: str) -> bool:
    # Note: pkg_name may include version specifiers
    requirement = Requirement(pkg_name)
    try:
        installed_version = metadata.version(requirement.name)
    except metadata.PackageNotFoundError:
        return False
    return not requirement.specifier or installed_version in requirement.specifier


#: a failure of the network between git (or pip) and the remote host, not
#: of the code under test: e.g. "RPC failed; curl 92 HTTP/2 stream 5 was not
#: closed cleanly: CANCEL (err 8)" (GitHub Actions, 2026-12-12)
GIT_TRANSPORT_ERROR = re.compile(
    r"RPC failed|\bcurl \d+\b|early EOF|unexpected disconnect|the remote end hung up"
    r"|Could not resolve host|Failed to connect to|Connection (?:reset|refused|timed out)"
    r"|Operation timed out|gnutls_handshake|SSL_ERROR|returned error: 5\d\d"
    r"|HTTP/2 stream \d+ was not closed cleanly|index-pack failed",
    re.IGNORECASE
)


def _failure_text(error: BaseException) -> str:
    """`error`'s message, captured output and those of the errors it was raised from."""
    parts = []
    seen = set()
    current: Optional[BaseException] = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        parts.append(str(current))
        for attr in ('output', 'stdout', 'stderr'):
            value = getattr(current, attr, None)
            if isinstance(value, str):
                parts.append(value)
        current = current.__cause__ or current.__context__
    return '\n'.join(parts)


#: the limits (seconds) of the `mark.timeout` tests running now, innermost
#: last: `retry_on_transport_error` gives each attempt the whole limit
_RUNNING_TIMEOUTS: List[int] = []


def retry_on_transport_error(
        func: Callable[[], _T],
        *,
        attempts: int = 3,
        backoff: float = 5.0,
        cleanup: Optional[Callable[[], None]] = None
) -> _T:
    """
    `func()`, called again (at most `attempts` times in all, `backoff` x
    the attempt number seconds apart) only while it fails with a
    git/HTTP transport error (`GIT_TRANSPORT_ERROR`). Any other failure,
    and the last attempt's, is raised at once. `cleanup` runs before
    each retry (e.g. to remove a half-made checkout). In a test marked
    with `mark.timeout`, the limit applies to each attempt (after the
    wait before it), not to all of them together.
    """
    for attempt in range(1, attempts + 1):
        try:
            return func()
        except Exception as e:    # pylint: disable=broad-except
            match = GIT_TRANSPORT_ERROR.search(_failure_text(e))
            if match is None or attempt == attempts:
                raise
            print(
                f"transport error on attempt {attempt} of {attempts} "
                f"({match.group(0)!r}); retrying",
                file=sys.stderr
            )
            if cleanup is not None:
                cleanup()
            delay = backoff * attempt
            if _RUNNING_TIMEOUTS:
                # restart the test's alarm: the wait, then a whole limit
                signal.alarm(math.ceil(delay) + _RUNNING_TIMEOUTS[-1])
            time.sleep(delay)
    raise AssertionError("unreachable")


class mark:
    """
    class that serves as a namespace for test marker decorators.
    Essentially mocks pytest.mark module to preserve similar syntax
    (e.g., pytest.mark.skipif -> utils.mark.skipif)
    """

    _IPYTHON_VERSION: _IpyVersions = get_ipython().user_ns.get('IPYTHON_VERSION', 'latest')
    _NOTEBOOK_TYPE: _NbTypes = get_ipython().user_ns['NOTEBOOK_TYPE']

    @staticmethod
    def _set_skiptest_reason(func: _F, reason: str) -> None:
        if hasattr(func, '_skiptest'):
            func._skiptest += f', {reason}'
        else:
            func._skiptest = f'{reason}'

    @classmethod
    def colab(cls, func: _F) -> _F:
        """mark a test that should run only on Google Colab"""
        if cls._NOTEBOOK_TYPE != 'colab':
            cls._set_skiptest_reason(func, "requires Google Colab")
        return func

    @classmethod
    def jupyter(cls, func: _F) -> _F:
        """mark a test that should run only in Jupyter notebooks"""
        if cls._NOTEBOOK_TYPE != 'jupyter':
            cls._set_skiptest_reason(func, "requires Jupyter notebooks")
        return func

    @classmethod
    def skipif(cls, condition: bool, *, reason: str) -> Callable[[_F], _F]:
        """
        mark a test that should be skipped if the given condition
        evaluates to True. Serves as a stand-in for pytest.mark.skipif
        (note: for security reasons, only boolean conditions are
        supported. String conditions are not evaluated)
        """
        def decorator(func: _F) -> _F:
            if condition:
                cls._set_skiptest_reason(func, reason)
            return func

        return decorator

    @staticmethod
    def timeout(timeout: int = 120) -> Callable[[_F], _F]:
        """
        mark a test that should fail after a certain amount of time (in
        seconds). Serves as a stand-in for pytest.mark.timeout (from the
        pytest-timeout plugin)
        """
        def decorator(func: _F) -> _F:
            def handler(signum: int, frame: Optional[types.FrameType]) -> NoReturn:
                raise TestTimeoutError(
                    f"'{func.__name__}' timed out after {timeout} seconds"
                )
            @functools.wraps(func)    # noqa: E306
            def wrapper(*args: Any, **kwargs: Any) -> None:
                signal.signal(signal.SIGALRM, handler)
                _RUNNING_TIMEOUTS.append(timeout)
                signal.alarm(timeout)
                try:
                    return func(*args, **kwargs)
                finally:
                    signal.alarm(0)
                    _RUNNING_TIMEOUTS.pop()
            return wrapper
        return decorator


def matches_expected_output(
        expected: _StrOrListStr,
        result: _StrOrListStr
) -> bool:
    """
    Whether the input transformer's output (`result`) is exactly
    `expected`: the same list of physical lines (or the same string).
    """
    return expected == result


class ExceptionInfo(Generic[_E]):
    """
    Simplified stand-in for _pytest._code.code.ExceptionInfo. Mocks
    some basic functionality useful in 'raises' context manager.
    """
    _common_err_msg = ".{} can only be used after the context manager exits"

    def __init__(
            self,
            excinfo: Optional[Tuple[Type[_E], _E, types.TracebackType]]
    ) -> None:
        self._excinfo = excinfo

    @property
    def type(self) -> Type[_E]:
        assert self._excinfo is not None, self._common_err_msg.format('type')
        return self._excinfo[0]

    @property
    def value(self) -> _E:
        assert self._excinfo is not None, self._common_err_msg.format('value')
        return self._excinfo[1]

    @property
    def tb(self) -> types.TracebackType:
        assert self._excinfo is not None, self._common_err_msg.format('tb')
        return self._excinfo[2]

    @property
    def typename(self) -> str:
        assert self._excinfo is not None, self._common_err_msg.format('typename')
        return self.type.__name__

    def match(self, regexp: Union[str, Pattern[str]]) -> Literal[True]:
        exc_str = str(self.value)
        msg = "Regex pattern {!r} does not match {!r}."
        if regexp == exc_str:
            msg += " Did you mean to `re.escape()` the regex?"
        assert re.search(regexp, exc_str), msg.format(regexp, exc_str)
        # return True so method can be asserted from external code
        return True


class raises:
    """
    Port of `pytest.raises` context manager for notebook-based tests.
    """
    def __init__(
            self,
            expected_exception: Union[Type[_E], Tuple[Type[_E]]],
            *,
            match: Optional[Union[str, Pattern[str]]] = None
    ) -> None:
        if issubclass(expected_exception, BaseException):
            expected_exception = (expected_exception,)
        elif isinstance(expected_exception, Sequence):
            expected_exception = tuple(expected_exception)
        else:
            raise TypeError(
                "expected_exception may be a exception type or a sequence of "
                "exception types"
            )
        self.expected_exceptions: Tuple[Type[_E]] = expected_exception
        self.match_expr = match
        self.excinfo: Optional[ExceptionInfo[_E]] = None

    def __enter__(self) -> ExceptionInfo[_E]:
        self.excinfo = ExceptionInfo(None)
        return self.excinfo

    @overload
    def __exit__(
            self,
            exc_type: None,
            exc_value: None,
            exc_tb: None
    ) -> NoReturn: ...
    @overload    # noqa: E301
    def __exit__(
            self,
            exc_type: Type[_E],
            exc_value: _E,
            exc_tb: types.TracebackType
    ) -> Literal[True]: ...
    @overload    # noqa: E301
    def __exit__(
            self,
            exc_type: Type[_E1],
            exc_value: _E1,
            exc_tb: types.TracebackType
    ) -> Literal[False]: ...
    def __exit__(    # noqa: E301
            self,
            exc_type: Optional[Type[_E]],
            exc_value: Optional[_E],
            exc_tb: Optional[types.TracebackType]
    ) -> bool:
        if exc_type is None:
            raise DavosAssertionError(f"DID NOT RAISE {self.expected_exceptions}")
        if not issubclass(exc_type, self.expected_exceptions):
            # causes exc_value to be raised
            return False
        self.excinfo._excinfo = (exc_type, exc_value, exc_tb)
        if self.match_expr is not None:
            self.excinfo.match(self.match_expr)
        return True


#: `run_tests()` also prints its results as one line of JSON when this
#: environment variable is "1" (the hosted-Colab runner, tests/colab/hosted.py,
#: reads it from the kernel's output)
RESULTS_STDOUT_VAR = 'DAVOS_TEST_RESULTS_STDOUT'
#: start of that line; the rest is `{test name: [status, detail]}`
RESULTS_PREFIX = 'DAVOS-RESULTS '


def run_tests() -> None:
    """
    Run every `test_*` function defined in the calling notebook.

    Each result is displayed as a `<div id='<name>_result'>` (read by
    tests/conftest.py). When `DAVOS_TEST_RESULTS_STDOUT=1`, the results
    are also printed as one line, `DAVOS-RESULTS <json>`, mapping each
    test's name to `[status, detail]`: status is PASSED, SKIPPED (detail:
    the reason) or FAILED (detail: the traceback); detail is "" for
    PASSED.
    """
    caller_globals = inspect.currentframe().f_back.f_globals
    tests: List[Tuple[str, types.FunctionType]] = []
    for name, obj in caller_globals.items():
        if name.startswith('test_') and isinstance(obj, types.FunctionType):
            tests.append((name, obj))

    longest_name_len = len(max((t[0] for t in tests), key=len))
    print(f"collected {len(tests)} items\n")
    results: Dict[str, Tuple[str, str]] = {}
    for test_name, test_func in tests:
        # need at least 1 space between test name and result for parsing
        whitespace = ' ' * (longest_name_len - len(test_name) + 1)
        skip_reason: Optional[str] = getattr(test_func, '_skiptest', None)
        if skip_reason is not None:
            reason_esc: str = f"({html.escape(skip_reason)})"
            status = f'SKIPPED{whitespace}{reason_esc}'
            results[test_name] = ('SKIPPED', skip_reason)
        else:
            try:
                with open(os.devnull, 'w') as devnull, redirect_stdout(devnull):
                    test_func()
            except Exception as e:
                tb = format_traceback(e)
                status = f'FAILED\n{tb}\n{"-" * 75}'
                results[test_name] = ('FAILED', html.unescape(tb))
            else:
                status = 'PASSED'
                results[test_name] = ('PASSED', '')

        html_ = (f"<div id='{test_name}_result' style=\"white-space:pre\">"
                 f"{test_name}{whitespace}{status}</div>")
        # noinspection PyTypeChecker
        display_html(html_, raw=True)

    if os.environ.get(RESULTS_STDOUT_VAR) == '1':
        # one line: json.dumps escapes the newlines in tracebacks
        print(RESULTS_PREFIX + json.dumps(results), flush=True)
