"""
Find the notebook file the running kernel belongs to.

A notebook's default davos Project is named for the notebook's absolute
path. The kernel doesn't know that path for certain, so
`get_notebook_path()` asks, in order:
    1. the `JPY_SESSION_NAME` environment variable, which Jupyter
       Server >= 2 sets in the kernels it starts (unless it names a
       directory: nbclassic's sessions have no file name). If it names
       no notebook file (a JupyterLab console: `<cwd>/Console 1`), the
       kernel has no notebook, and the lookup fails without asking
       further (see `non_notebook_session()`);
    2. (Colab, instead of 3 and 4) the notebook's *name*, from
       `colab_notebook_name()`: the Colab runtime's Jupyter server
       session for this kernel, else Colab's front-end;
    3. the Jupyter servers listed in the user's Jupyter runtime
       directory (the `jpserver-*.json` / `nbserver-*.json` files that
       `jupyter server list` reads): `GET <server>/api/sessions` with
       the server's token, looking for the session whose kernel is this
       kernel;
    4. VS Code's `__vsc_ipynb_file__` variable in the user namespace.
Every request is a read-only GET with a short timeout, and the whole
lookup is bounded by `LOOKUP_BUDGET` seconds. The result (or the
failure) is cached for the rest of the session. Server tokens are only
sent to the server they belong to: they never appear in a repr, a
warning or an exception message (which name server URLs only).
"""


__all__ = [
    'COLAB_LOOKUP_TIMEOUT',
    'LOOKUP_BUDGET',
    'LOOKUP_TIMEOUT',
    'ServerInfo',
    'colab_notebook_name',
    'current_kernel_id',
    'get_notebook_path',
    'non_notebook_session',
    'notebook_from_sessions',
    'running_servers'
]


import contextlib
import ipaddress
import json
import os
import socket
import ssl
import sys
import threading
import time
from dataclasses import dataclass, field
from http.client import HTTPConnection, HTTPSConnection
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from davos import config
from davos.core.exceptions import ProjectNotebookNotFoundError


# seconds for one HTTP request
LOOKUP_TIMEOUT = 2.0
# seconds for the whole lookup
LOOKUP_BUDGET = 5.0
# seconds for each step of the Colab name lookup
COLAB_LOOKUP_TIMEOUT = 1.0

# server info files, in the order they are read (jupyter_server writes
# `jpserver-<pid>.json`, the classic NotebookApp wrote `nbserver-<pid>.json`)
_SERVER_FILE_PATTERNS = ('jpserver-*.json', 'nbserver-*.json')
# a sessions list bigger than this is not a Jupyter server's answer
_MAX_RESPONSE_BYTES = 16 * 1024 * 1024
# the result of the last lookup: {'result': (found, path or message)}
_CACHE = {}


@dataclass(frozen=True)
class ServerInfo:
    """
    A running Jupyter server, as described by its runtime-dir file.

    `connect_host` is the loopback address to connect to instead of
    `url`'s host, for a server listening on every interface (its file's
    `hostname` is an unspecified address such as `0.0.0.0` or `::`):
    jupyter_server then writes the machine's host name into `url`,
    and resolving that name could take longer than any timeout (see
    `_addresses`). `url` stays as written: its host is still sent as
    the `Host` header and checked against the server's TLS certificate.
    """
    url: str
    # the token must never be shown
    token: str = field(repr=False)
    root_dir: Path
    pid: int | None
    connect_host: str | None = None


def _runtime_dir():
    """The user's Jupyter runtime directory, or `None` without jupyter_core."""
    try:
        # pylint: disable-next=import-outside-toplevel
        from jupyter_core.paths import jupyter_runtime_dir
    except ImportError:
        return None
    return Path(jupyter_runtime_dir())


def _mtime(path):
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _pid_alive(pid):
    """Whether process `pid` exists (signal 0 checks without sending)."""
    if os.name == 'nt':
        # os.kill(pid, 0) would terminate the process on Windows
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        # e.g. PermissionError: the process exists (another user's)
        return True
    return True


def _read_server_file(path):
    """The `ServerInfo` in server info file `path`, or `None` to skip it."""
    try:
        with open(path, encoding='utf-8') as f:
            info = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(info, dict) or info.get('sock'):
        # unparsable, or a server listening on a UNIX socket
        return None
    url = info.get('url')
    if not isinstance(url, str) or not _usable_url(url):
        return None
    token = info.get('token') or ''
    root_dir = info.get('root_dir') or info.get('notebook_dir')
    if not isinstance(token, str) or not isinstance(root_dir, str):
        return None
    pid = info.get('pid')
    if pid is not None:
        if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
            return None
        if not _pid_alive(pid):
            return None
    return ServerInfo(url=url, token=token, root_dir=Path(root_dir), pid=pid,
                      connect_host=_loopback_for(info.get('hostname')))


def _usable_url(url):
    """
    Whether `url` is an `http`/`https` URL with a host and a valid port.

    `urlsplit` raises `ValueError` for an unclosed IPv6 bracket, and
    its `port` attribute for a port that isn't a number in 0-65535.
    """
    try:
        parts = urlsplit(url)
        _ = parts.port
    except ValueError:
        return False
    return parts.scheme in ('http', 'https') and bool(parts.hostname)


def _loopback_for(bind_host):
    """
    The loopback address that reaches a server bound to `bind_host`.

    `None` unless `bind_host` is an unspecified address ("every
    interface"), e.g. `0.0.0.0` or `::`.
    """
    if not isinstance(bind_host, str):
        return None
    try:
        address = ipaddress.ip_address(bind_host)
    except ValueError:
        return None
    if not address.is_unspecified:
        return None
    return '127.0.0.1' if address.version == 4 else '::1'


def running_servers(runtime_dir=None):
    """
    List the running Jupyter servers in a Jupyter runtime directory.

    Reads the same files `jupyter server list --json` reads:
    `jpserver-*.json`, then `nbserver-*.json`, each newest first.
    Unparsable files (including one whose URL can't be parsed),
    servers listening on a UNIX socket and servers whose process no
    longer exists are skipped. Nothing is deleted and
    no subprocess is run.

    Parameters
    ----------
    runtime_dir : pathlib.Path, optional
        The directory to read (default: the user's Jupyter runtime
        directory).

    Returns
    -------
    list of ServerInfo
    """
    if runtime_dir is None:
        runtime_dir = _runtime_dir()
        if runtime_dir is None:
            return []
    servers = []
    seen = set()
    for pattern in _SERVER_FILE_PATTERNS:
        try:
            files = sorted(Path(runtime_dir).glob(pattern), key=_mtime, reverse=True)
        except OSError:
            continue
        for path in files:
            server = _read_server_file(path)
            if server is not None and server.url not in seen:
                seen.add(server.url)
                servers.append(server)
    return servers


def current_kernel_id():
    """
    The id of the running IPython kernel, or `None` outside a kernel.

    Read from the kernel's connection file name (`kernel-<id>.json`).
    """
    if 'ipykernel' not in sys.modules:
        # not running in a kernel: don't import ipykernel
        return None
    try:
        import ipykernel.connect    # pylint: disable=import-outside-toplevel
        connection_file = ipykernel.connect.get_connection_file()
    except (ImportError, RuntimeError, OSError):
        return None
    return Path(connection_file).stem.removeprefix('kernel-')


def _display_url(url):
    """`url` without credentials, query or fragment (for messages)."""
    parts = urlsplit(url)
    netloc = parts.netloc.rpartition('@')[2]
    return urlunsplit((parts.scheme, netloc, parts.path, '', ''))


def _addresses(host, port):
    """
    The addresses to try for `host`:`port`, as `socket.getaddrinfo` lists them.

    An IP address and `localhost` (always loopback, RFC 6761) are
    turned into addresses without a name lookup. Any other host name is
    resolved by the system resolver, which can't be given a timeout or
    interrupted from Python: if it hangs, the request's deadline still
    ends the lookup (`_get_json` stops waiting), but the daemon request
    thread stays blocked in the resolver until the resolver gives up
    (its own timeouts and retries). That thread has no socket and has
    sent nothing; when the resolver returns, the deadline has passed,
    so `_connect` raises without connecting and the thread ends. Hosts
    in runtime-dir files are this machine's: `localhost` (the default),
    an IP address, or the host name jupyter_server writes for a server
    on every interface, which `connect_host` replaces with loopback. So
    only a server started with a host name for `--ip` gets a lookup.
    """
    literal = host.split('%', 1)[0]
    if literal.lower() == 'localhost':
        hosts = ['127.0.0.1', '::1']
    else:
        try:
            ipaddress.ip_address(literal)
        except ValueError:
            return socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        hosts = [host]
    addresses = []
    for numeric in hosts:
        # AI_NUMERICHOST: parse the address, never ask a resolver
        with contextlib.suppress(OSError):
            addresses += socket.getaddrinfo(
                numeric, port, type=socket.SOCK_STREAM, flags=socket.AI_NUMERICHOST
            )
    return addresses


def _connect(host, port, deadline):
    """A TCP socket connected to `host`:`port`, trying no later than `deadline`."""
    error = OSError(f'cannot connect to {host}:{port}')
    for family, kind, proto, _, address in _addresses(host, port):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        sock = socket.socket(family, kind, proto)
        try:
            sock.settimeout(remaining)
            sock.connect(address)
        except OSError as e:
            sock.close()
            error = e
            continue
        return sock
    raise error


def _get_json(url, token, timeout, connect_host=None):
    """
    `GET url` and decode its JSON body, in at most `timeout` seconds.

    The request runs in a daemon thread. Its connect attempts end by
    the deadline; when the deadline passes later, the socket is shut
    down, which ends any blocked read at once, and the thread closes
    the connection and ends. So neither a server that never answers nor
    one that trickles its answer a byte at a time can make this take
    longer (a socket timeout alone bounds each read, not the request),
    and no thread outlives the request. `http.client` is used directly:
    it never uses a proxy and never follows a redirect, so the token
    only reaches this server; its debug output is turned off for this
    connection, so `http.client.HTTPConnection.debuglevel` set by user
    code can't print the token. With `connect_host`, the connection is
    made to that address instead of `url`'s host (see `ServerInfo`);
    name resolution is described in `_addresses`.

    Returns
    -------
    object or None
        The decoded JSON, or `None` on any error, a status other than
        200, a body over `_MAX_RESPONSE_BYTES`, or after `timeout`.
    """
    deadline = time.monotonic() + timeout
    parts = urlsplit(url)
    target = urlunsplit(('', '', parts.path or '/', parts.query, ''))
    headers = {'Authorization': f'token {token}'} if token else {}
    result = []
    lock = threading.Lock()
    abandoned = []
    try:
        host = parts.hostname
        port = parts.port or (443 if parts.scheme == 'https' else 80)
        if parts.scheme == 'https':
            connection = HTTPSConnection(host, port, timeout=timeout)
        else:
            connection = HTTPConnection(host, port, timeout=timeout)
    except Exception:    # pylint: disable=broad-exception-caught
        return None
    # never print the request (and its token), whatever the class default
    connection.set_debuglevel(0)

    def request():
        try:
            raw_sock = _connect(connect_host or host, port, deadline)
            if parts.scheme == 'https':
                try:
                    sock = ssl.create_default_context().wrap_socket(
                        raw_sock, server_hostname=host, do_handshake_on_connect=False
                    )
                except BaseException:
                    # not yet `connection.sock`, so `connection.close()`
                    # below wouldn't close it
                    raw_sock.close()
                    raise
            else:
                sock = raw_sock
            with lock:
                connection.sock = sock
                if abandoned:
                    return
            if parts.scheme == 'https':
                # after `connection.sock` is set, so the deadline can end it
                sock.do_handshake()
            connection.request('GET', target, headers=headers)
            response = connection.getresponse()
            if response.status != 200:
                return
            body = response.read(_MAX_RESPONSE_BYTES + 1)
            if len(body) <= _MAX_RESPONSE_BYTES:
                result.append(json.loads(body.decode('utf-8')))
        # any failure (connection, timeout, bad JSON) means "no answer"
        except Exception:    # pylint: disable=broad-exception-caught
            pass
        finally:
            connection.close()

    worker = threading.Thread(target=request, name='davos-notebook-lookup', daemon=True)
    worker.start()
    worker.join(timeout)
    if worker.is_alive():
        with lock:
            abandoned.append(True)
            sock = connection.sock
            if sock is not None:
                # ends the thread's blocked read; the thread closes it
                with contextlib.suppress(OSError):
                    sock.shutdown(socket.SHUT_RDWR)
        return None
    return result[0] if result else None


def _session_for_kernel(server, kernel_id, timeout):
    """
    The session of `server` whose kernel is `kernel_id`, or `None`.

    `GET <url>api/sessions` (at most `timeout` seconds in all), with
    the header `Authorization: token <token>` when the server has a
    token. Any error, a status other than 200, an answer that isn't a
    list of sessions, or no matching session gives `None`.
    """
    url = server.url if server.url.endswith('/') else f'{server.url}/'
    sessions = _get_json(f'{url}api/sessions', server.token, timeout, server.connect_host)
    if not isinstance(sessions, list):
        return None
    for session in sessions:
        if not isinstance(session, dict):
            continue
        kernel = session.get('kernel')
        if isinstance(kernel, dict) and kernel.get('id') == kernel_id:
            return session
    return None


def notebook_from_sessions(server, kernel_id, timeout):
    """
    The absolute path of `kernel_id`'s notebook according to `server`.

    Parameters
    ----------
    server : ServerInfo
        The server to ask.
    kernel_id : str
        The kernel whose session is looked for.
    timeout : float
        Seconds for the request.

    Returns
    -------
    str or None
        `<root_dir>/<session path>`, or `None` on any error, a status
        other than 200, or no session for `kernel_id`. The session path
        is used as the server returns it: it is the real relative path,
        not URL-quoted (a notebook named `100%25.ipynb` has the path
        `100%25.ipynb`).
    """
    session = _session_for_kernel(server, kernel_id, timeout)
    if session is None:
        return None
    path = session.get('path')
    if not isinstance(path, str) or not path:
        notebook = session.get('notebook')
        path = notebook.get('path') if isinstance(notebook, dict) else None
    if not isinstance(path, str) or not path:
        return None
    return str(server.root_dir / path)


def _from_session_name(session_name):
    # jupyter_server sets this to `<kernel cwd>/<name>` when it knows
    # the file name, else to the session's URL path, which is relative
    # to the server root. The kernel's cwd is the notebook's directory,
    # so a relative value is resolved against it.
    if os.path.isabs(session_name):
        return str(Path(session_name).resolve())
    return str(Path.cwd() / Path(session_name).name)


def _colab_name_from_servers(kernel_id, timeout, deadline, tried=None):
    """
    (Colab) This kernel's notebook name from a server session, or `None`.

    Without a name, what was asked is appended to `tried` (a list).
    """
    runtime_dir = _runtime_dir()
    servers = [] if runtime_dir is None else running_servers(runtime_dir)
    asked = []
    for server in servers:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        asked.append(_display_url(server.url))
        session = _session_for_kernel(server, kernel_id, min(timeout, remaining))
        if session is None:
            continue
        notebook = session.get('notebook')
        name = notebook.get('name') if isinstance(notebook, dict) else None
        if isinstance(name, str) and name:
            return name
        path = session.get('path')
        if not isinstance(path, str) or not path:
            path = notebook.get('path') if isinstance(notebook, dict) else None
        if isinstance(path, str) and path:
            name = path.rstrip('/').rpartition('/')[2]
            if name:
                return name
    if tried is not None:
        tried.append(_servers_tried(runtime_dir, servers, asked, kernel_id))
    return None


def _servers_tried(runtime_dir, servers, asked, kernel_id):
    """What asking `servers` (of which `asked`) in `runtime_dir` for `kernel_id` found: nothing."""
    where = 'no Jupyter runtime directory' if runtime_dir is None else str(runtime_dir)
    if not servers:
        return f"Jupyter servers in {where} (none running)"
    unasked = len(servers) - len(asked)
    note = f"; {unasked} not asked: time budget used up" if unasked else ""
    return (
        f"sessions of the Jupyter servers in {where} (asked "
        f"{', '.join(asked) or 'none'}: no session for kernel "
        f"{kernel_id} found{note})"
    )


def _colab_name_from_frontend(timeout, tried=None):
    """
    (Colab) The notebook name from Colab's front-end, or `None`.

    Asks with `google.colab._message.blocking_request('get_ipynb')`
    and reads `reply['ipynb']['metadata']['colab']['name']`. A notebook
    opened from GitHub has no name there (its reply's metadata, recorded
    in hosted Colab, is only `colab.provenance` and `kernelspec`), so
    for one this returns `None`: its name comes from the server session
    (step 1). Whether a Drive notebook's reply has it is unconfirmed (U1). Without
    a front-end (e.g. `colab run`), the request gets no reply and
    returns `None` after `timeout` seconds. When the request is made and
    gives no name, what happened is appended to `tried` (a list); when
    it isn't made, nothing is.
    """
    if timeout <= 0 or 'google.colab' not in sys.modules:
        # not a Colab kernel; or no time left (a timeout of 0 would
        # make blocking_request wait forever)
        return None
    # google.colab exists only in Colab (and Colab-like) environments
    # pylint: disable-next=import-outside-toplevel,import-error
    from google.colab import _message
    start = time.monotonic()
    try:
        reply = _message.blocking_request('get_ipynb', timeout_sec=timeout)
    except Exception as e:    # pylint: disable=broad-exception-caught
        if tried is not None:
            tried.append(f"the Colab front-end (get_ipynb failed: {type(e).__name__})")
        return None
    if reply is None:
        # blocking_request returns None both after `timeout` without a
        # reply and at once for a reply without a `data` field
        if tried is not None:
            if time.monotonic() - start < timeout:
                tried.append("the Colab front-end (get_ipynb: a reply without notebook data)")
            else:
                tried.append(f"the Colab front-end (get_ipynb: no reply within {timeout:.3g} s)")
        return None
    name = reply
    for key in ('ipynb', 'metadata', 'colab', 'name'):
        name = name.get(key) if isinstance(name, dict) else None
    if isinstance(name, str) and name:
        return name
    if tried is not None:
        tried.append("the Colab front-end (get_ipynb: the reply has no notebook name)")
    return None


def _colab_name(kernel_id, timeout, deadline, tried=None):
    """
    `colab_notebook_name` with a deadline (see there); never raises.

    Without a name, each step that ran is described in `tried` (a list).
    """
    try:
        if kernel_id is not None:
            name = _colab_name_from_servers(kernel_id, timeout, deadline, tried)
            if name is not None:
                return name
        return _colab_name_from_frontend(min(timeout, deadline - time.monotonic()), tried)
    except Exception as e:    # pylint: disable=broad-exception-caught
        if tried is not None:
            tried.append(f"the Colab notebook name (failed: {type(e).__name__})")
        return None


def colab_notebook_name(timeout=COLAB_LOOKUP_TIMEOUT):
    """
    The name of the Colab notebook this kernel runs, or `None`.

    Colab notebooks aren't files on the VM, so a Colab notebook's
    default Project is named for the notebook's name. In order:
        1. the session for this kernel on the servers listed in the
           Jupyter runtime directory (`running_servers()`): the
           session's notebook name, or the last part of its path;
        2. Colab's front-end, asked with `get_ipynb`: the name in the
           notebook's `metadata.colab.name`;
        3. `None`.
    The name is used as given (not URL-unquoted). Outside a Colab
    kernel, step 2 is skipped (google.colab isn't imported).

    Parameters
    ----------
    timeout : float, optional
        Seconds for each request (default: `COLAB_LOOKUP_TIMEOUT`); the
        whole call takes at most `LOOKUP_BUDGET` seconds.

    Returns
    -------
    str or None
        The notebook's name, or `None` if neither step found it. Never
        raises.
    """
    deadline = time.monotonic() + LOOKUP_BUDGET
    try:
        kernel_id = current_kernel_id()
    except Exception:    # pylint: disable=broad-exception-caught
        kernel_id = None
    return _colab_name(kernel_id, timeout, deadline)


def _ask_servers(kernel_id, deadline, tried):
    """Ask the runtime dir's servers for `kernel_id`'s notebook."""
    runtime_dir = _runtime_dir()
    servers = [] if runtime_dir is None else running_servers(runtime_dir)
    asked = []
    for server in servers:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        asked.append(_display_url(server.url))
        path = notebook_from_sessions(server, kernel_id, min(LOOKUP_TIMEOUT, remaining))
        if path is not None:
            return str(Path(path).resolve())
    tried.append(_servers_tried(runtime_dir, servers, asked, kernel_id))
    return None


def non_notebook_session():
    """
    The kernel's Jupyter session name if it is no notebook's, or `None`.

    jupyter_server sets `JPY_SESSION_NAME` for every kernel it starts,
    notebook or not: a JupyterLab console's kernel gets `<cwd>/Console
    1`. A session name that is neither a `.ipynb` path nor an existing
    file names no notebook. (Outside Colab only: Colab's names are
    notebook names, not files on the VM.)

    Returns
    -------
    str or None
        `JPY_SESSION_NAME` if it is set and names no notebook, else
        `None` (also when it names a directory: nbclassic's sessions,
        whose notebook the server lookup finds).
    """
    session_name = os.environ.get('JPY_SESSION_NAME')
    if (
            not session_name or
            session_name.endswith(('/', os.sep)) or
            config.environment == 'Colaboratory'
    ):
        return None
    path = _from_session_name(session_name)
    if path.endswith('.ipynb') or os.path.exists(path):
        return None
    return session_name


def _lookup():
    """One lookup: `(True, path)` or `(False, message)`."""
    deadline = time.monotonic() + LOOKUP_BUDGET
    session_name = os.environ.get('JPY_SESSION_NAME')
    if non_notebook_session() is not None:
        return False, (f"This kernel's Jupyter session ({session_name!r}) is "
                       "not a notebook (e.g., a JupyterLab console)")
    if session_name and not session_name.endswith(('/', os.sep)):
        return True, _from_session_name(session_name)
    if session_name:
        # a session opened without a file name (nbclassic sends an empty
        # one): jupyter_server sets `<kernel cwd>/`, which names no notebook
        tried = ['JPY_SESSION_NAME (names a directory, not a notebook)']
    else:
        tried = ['JPY_SESSION_NAME (not set)']

    kernel_id = current_kernel_id()
    if config.environment == 'Colaboratory':
        name = _colab_name(kernel_id, COLAB_LOOKUP_TIMEOUT, deadline, tried)
        if name is not None:
            return True, name
    elif kernel_id is None:
        tried.append('Jupyter server sessions (not running in a Jupyter kernel)')
    else:
        found = _ask_servers(kernel_id, deadline, tried)
        if found is not None:
            return True, found
    if config.environment != 'Colaboratory':
        shell = config.ipython_shell
        vsc_file = None if shell is None else shell.user_ns.get('__vsc_ipynb_file__')
        if isinstance(vsc_file, str) and vsc_file:
            return True, str(Path(vsc_file).resolve())
        tried.append("VS Code's __vsc_ipynb_file__ (not set)")
    return False, ("Could not find the notebook for this kernel. Tried: "
                   + '; '.join(tried))


def get_notebook_path(*, refresh=False):
    """
    Get the absolute path to the current notebook.

    In a Colab notebook, this is the notebook's name instead (Colab
    notebooks aren't files on the VM). The first call looks the path up
    (see the module docstring), within `LOOKUP_BUDGET` seconds; later
    calls return the cached result, or raise the cached failure again.

    Parameters
    ----------
    refresh : bool, optional
        Look the path up again instead of using the cached result
        (default: `False`).

    Returns
    -------
    str
        The absolute path (Jupyter) or name (Colab) of the current
        notebook.

    Raises
    ------
    davos.core.exceptions.ProjectNotebookNotFoundError
        If the notebook can't be found; the message says what was
        tried.
    """
    if refresh or 'result' not in _CACHE:
        _CACHE['result'] = _lookup()
    found, value = _CACHE['result']
    if found:
        return value
    raise ProjectNotebookNotFoundError(value)
