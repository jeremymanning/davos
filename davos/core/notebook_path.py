"""
Find the notebook file the running kernel belongs to.

A notebook's default davos Project is named for the notebook's absolute
path. The kernel doesn't know that path for certain, so
`get_notebook_path()` asks, in order:
    0. (not a step that finds a path) if the `JPY_SESSION_NAME`
       environment variable, which Jupyter Server >= 2 sets in every
       kernel it starts, names no notebook file (a JupyterLab console:
       `<cwd>/Console 1`), the kernel has no notebook, and the lookup
       fails without asking further (see `non_notebook_session()`); if
       it names a missing file with a suffix other than `.ipynb` (a text
       notebook renamed since its kernel started, or a console), the
       servers are asked (step 1) first: if the kernel's session is a
       console's, the kernel has no notebook; if it is a notebook's
       whose file is gone, see step 4; if no server could be asked or
       none had a session for this kernel, the lookup fails, naming
       what was tried;
    1. (in a kernel with a kernel id) the Jupyter servers listed in the
       user's Jupyter runtime directory (the `jpserver-*.json` /
       `nbserver-*.json` files that `jupyter server list` reads):
       `GET <server>/api/sessions` with the server's token, looking for
       the session whose kernel is this kernel. Its path is used only if
       it is an existing file that is a `.ipynb` file or the session's
       type is "notebook" or "file" (never "console"; such a path that
       is no existing file is kept for step 4): JupyterLab and
       Notebook 7 open a session of type "file" for a text notebook (a
       `.py` or `.md` file opened as a notebook with Jupytext), as for
       any document that isn't a `.ipynb` file; a console's session has
       type "console", also when it is a console for a file in the
       editor, whose path it takes. The server that started the kernel
       (the kernel's parent process) is asked first, then the servers
       whose root directory holds the kernel's working directory, then
       the rest.
       A file whose server is gone is skipped (see `running_servers()`).
       The server knows the notebook's current path: `JPY_SESSION_NAME`
       keeps the name the session had when the kernel started
       (JupyterLab names a new notebook `Untitled.ipynb` and starts its
       kernel before the user renames it), and VS Code on a Jupyter
       server opens sessions with made-up names;
    2. `JPY_SESSION_NAME`, if it names an existing file (not if it
       names a directory: nbclassic's sessions have no file name; not
       if step 1 kept a notebook session's path whose file is gone: the
       name is the one the notebook had when the kernel started);
    3. VS Code's `__vsc_ipynb_file__` variable in the user namespace,
       if it names an existing file;
    4. failing those, the path of the kernel's notebook session from
       step 1 if its file doesn't exist (moved or deleted outside
       Jupyter), else `JPY_SESSION_NAME`'s path if it names a file that
       doesn't exist (davos then warns and uses its fallback Project),
       else the lookup fails, naming what was tried.
    (Colab, instead of 0-4) the notebook's *name*, from
    `colab_notebook_name()`: the Colab runtime's Jupyter server session
    for this kernel; without one (a kernel that Colab's front-end didn't
    start, e.g. `jupyter nbconvert --execute other.ipynb` on the VM),
    `JPY_SESSION_NAME`'s path if it names an existing `.ipynb` file.
Every request is a read-only GET with a short timeout, and the whole
lookup is bounded by `LOOKUP_BUDGET` seconds. The result (or the
failure, including an unexpected error, which is reported as a failure
to find the notebook) is cached for the rest of the session. A server's
token is only sent to the URL in that server's own runtime-dir file,
never through a proxy or a redirect, and only if the file has a pid
(as `jupyter server list` requires) that is a running process of this
user's that (on Linux and macOS) isn't a zombie and started at most
`_START_SLACK` seconds after the file was written (on Linux, a later
start is accepted only for the kernel's parent when it listens on the
file's port; see `running_servers()`). These checks can't tell apart a
file whose pid was reused within `_START_SLACK` seconds of its writing,
or a file written on another machine that shares this home folder,
whose pid names an older process here; on Windows none of them is made.
The token never appears in a repr, a warning or an exception message
(which name server URLs only).
"""


# pylint: disable=too-many-lines
# (the lookup, the server-file checks and the HTTP client together
# exceed pylint's 1000-line default)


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
import struct
import sys
import threading
import time
from dataclasses import dataclass, field
from http.client import HTTPConnection, HTTPSConnection
from pathlib import Path
from urllib.parse import unquote, urlsplit, urlunsplit

from davos import config
from davos.core.exceptions import ProjectNotebookNotFoundError


# seconds for one HTTP request
LOOKUP_TIMEOUT = 2.0
# seconds for the whole lookup
LOOKUP_BUDGET = 5.0
# seconds for each server request of the Colab name lookup
COLAB_LOOKUP_TIMEOUT = 1.0

# server info files, in the order they are read (jupyter_server writes
# `jpserver-<pid>.json`, the classic NotebookApp wrote `nbserver-<pid>.json`)
_SERVER_FILE_PATTERNS = ('jpserver-*.json', 'nbserver-*.json')
# a sessions list bigger than this is not a Jupyter server's answer
_MAX_RESPONSE_BYTES = 16 * 1024 * 1024
# the result of the last lookup: {'result': (found, path or message, no_notebook)}
_CACHE = {}
# a server file with a token is stale if its pid's process started more
# than this many seconds after the file was written: the pid is another
# process's now (generous, for clock adjustments and coarse timestamps)
_START_SLACK = 60.0
# macOS: the size of the `struct kinfo_proc` that
# sysctl({CTL_KERN, KERN_PROC, KERN_PROC_PID, pid}) fills
_KINFO_PROC_SIZE = 648
# the largest pid a server file may hold: a process id is a `DWORD` on
# Windows, a `pid_t` (a signed 32-bit int) on Linux and macOS, so a
# larger one can't name a process (and `os.kill` would raise
# `OverflowError` for it)
_MAX_PID = 2**32 - 1 if os.name == 'nt' else 2**31 - 1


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


def _pid_alive(pid, mine=False):
    """
    Whether process `pid` exists (signal 0 checks without sending).

    With `mine`, whether it is a process of this user's: one that
    signal 0 may be sent to (another user's raises `PermissionError`).
    """
    if os.name == 'nt':
        # os.kill(pid, 0) would terminate the process on Windows
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (OverflowError, ValueError):
        # no process can have this pid (`_read_server_file` skips such
        # files before asking)
        return False
    except PermissionError:
        # the process exists, and is another user's
        return not mine
    except OSError:
        return True
    return True


def _linux_process_start(pid):
    """`_process_start` on Linux, from `/proc` (raises `OSError` if `pid` doesn't exist)."""
    with open(f'/proc/{pid}/stat', 'rb') as f:
        stat = f.read()
    # after `(<command name>)`, which may hold spaces and parentheses,
    # field 3 (the state) comes first and field 22 (the start time, in
    # clock ticks after boot) 20th
    fields = stat[stat.rindex(b')') + 2:].split()
    with open('/proc/stat', 'rb') as f:
        boot = next(int(line.split()[1]) for line in f if line.startswith(b'btime '))
    started = boot + int(fields[19]) / os.sysconf('SC_CLK_TCK')
    return started, fields[0] in (b'Z', b'X')


def _macos_process_start(pid):
    """`_process_start` on macOS, from `sysctl` (`ps` reads the same)."""
    import ctypes    # pylint: disable=import-outside-toplevel
    libc = ctypes.CDLL(None, use_errno=True)
    # CTL_KERN, KERN_PROC, KERN_PROC_PID
    mib = (ctypes.c_int * 4)(1, 14, 1, pid)
    buf = ctypes.create_string_buffer(_KINFO_PROC_SIZE)
    size = ctypes.c_size_t(_KINFO_PROC_SIZE)
    if (
            libc.sysctl(mib, 4, buf, ctypes.byref(size), None, ctypes.c_size_t(0)) != 0 or
            size.value != _KINFO_PROC_SIZE
    ):
        # an error, no such process (size 0), or another layout
        return None
    raw = buf.raw
    # kp_proc: p_starttime (a struct timeval) at 0, p_stat at 36, p_pid at 40
    seconds, microseconds = struct.unpack_from('=qi', raw, 0)
    (proc_pid,) = struct.unpack_from('=i', raw, 40)
    if proc_pid != pid:
        return None
    # p_stat 5 is SZOMB
    return seconds + microseconds / 1e6, raw[36] == 5


def _process_start(pid):
    """
    When process `pid` started, and whether it has exited.

    Returns
    -------
    tuple of (float, bool), or None
        The start (seconds since the epoch) and whether the process has
        ended but isn't reaped yet (a zombie); `None` where that can't
        be read (other platforms than Linux and macOS, no such process,
        any error).
    """
    try:
        if sys.platform.startswith('linux'):
            return _linux_process_start(pid)
        if sys.platform == 'darwin':
            return _macos_process_start(pid)
    except Exception:    # pylint: disable=broad-exception-caught
        pass
    return None


def _linux_listens_on(pid, port):
    """
    Whether process `pid` has a listening TCP socket on `port` (Linux).

    The socket inodes among `/proc/<pid>/fd`'s links (`socket:[N]`)
    are matched against the entries of `/proc/net/tcp` and
    `/proc/net/tcp6` in state `0A` (LISTEN) whose local port is
    `port`. `False` if that can't be read (never raises).
    """
    try:
        fd_dir = f'/proc/{pid}/fd'
        inodes = set()
        for fd in os.listdir(fd_dir):
            try:
                link = os.readlink(f'{fd_dir}/{fd}')
            except OSError:
                continue
            if link.startswith('socket:[') and link.endswith(']'):
                inodes.add(link[8:-1])
        if not inodes:
            return False
        for table in ('/proc/net/tcp', '/proc/net/tcp6'):
            try:
                with open(table, encoding='ascii') as f:
                    lines = f.read().splitlines()[1:]
            except OSError:
                continue
            for line in lines:
                # sl, local_address (<hex address>:<hex port>), rem_address,
                # st, tx_queue:rx_queue, tr:tm->when, retrnsmt, uid,
                # timeout, inode
                fields = line.split()
                if (
                        len(fields) > 9 and
                        fields[3] == '0A' and
                        fields[9] in inodes and
                        int(fields[1].rpartition(':')[2], 16) == port
                ):
                    return True
    except Exception:    # pylint: disable=broad-exception-caught
        return False
    return False


def _same_process(pid, written, port=None):
    """
    Whether process `pid` can be the server that wrote its file at `written`.

    Not if it has exited (a zombie), or if it started more than
    `_START_SLACK` seconds after the file was written: the file
    outlived its server (a crash, or a reboot that kept the runtime
    dir) and the pid now names another process. Where that can't be
    read (Windows), yes.

    On Linux, a process's start is computed from the boot time, which
    moves when the wall clock is stepped (e.g. a virtual machine
    resumed after a pause), while the file's mtime doesn't: after a
    forward step of more than `_START_SLACK` seconds every older
    server would look stale. So there, a process that started too late
    still counts if it is this kernel's parent and listens on the
    file's `port` (`_linux_listens_on`): it is the server that serves
    that port (a kernel's parent that is no server, e.g. nbclient,
    doesn't listen on it). On macOS the start time is recorded when
    the process starts and doesn't move with the clock.
    """
    process = _process_start(pid)
    if process is None:
        return True
    started, exited = process
    if exited:
        return False
    if started <= written + _START_SLACK:
        return True
    return (
        sys.platform.startswith('linux') and
        port is not None and
        pid == os.getppid() and
        _linux_listens_on(pid, port)
    )


def _read_server_file(path, stale=None):
    """
    The `ServerInfo` in server info file `path`, or `None` to skip it.

    A file with a token skipped because its pid's process can't be the
    server that wrote it is counted in `stale` (a list), by its reason:
    `'other-user'` (the pid is another user's process; on Linux with
    `/proc` mounted `hidepid`, one this user can't see either) or
    `'not-writer'` (a process that has exited but isn't reaped yet, or
    one that started after the file was written: the pid was reused). A
    file with a token and no pid (none, or `null`) is skipped too, as
    `jupyter server list` skips it: no process shows that its server is
    running; it is counted as `'no-pid'`.
    """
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
    if not isinstance(token, str) or not _usable_root_dir(root_dir):
        return None
    pid = info.get('pid')
    if pid is None and token:
        # nothing to check the token's server against (a leftover or
        # hand-made file): never send the token
        if stale is not None:
            stale.append('no-pid')
        return None
    if pid is not None:
        if not isinstance(pid, int) or isinstance(pid, bool) or not 0 < pid <= _MAX_PID:
            # malformed: no process can have this pid
            return None
        if not _pid_alive(pid):
            return None
        # its port may be anyone's now: never send the token there (a
        # server that wrote into this user's runtime dir is this user's)
        if token:
            if not _pid_alive(pid, mine=True):
                reason = 'other-user'
            elif not _same_process(pid, _mtime(path), _url_port(url)):
                reason = 'not-writer'
            else:
                reason = None
            if reason is not None:
                if stale is not None:
                    stale.append(reason)
                return None
    return ServerInfo(url=url, token=token, root_dir=Path(root_dir), pid=pid,
                      connect_host=_loopback_for(info.get('hostname')))


def _usable_root_dir(root_dir):
    """
    Whether `root_dir` (a server file's value) can be a path.

    Not if it isn't a string, or holds a NUL or a character the file
    system's encoding can't encode (e.g. a lone surrogate): path
    handling (`Path.resolve()`) raises `ValueError` for those.
    """
    if not isinstance(root_dir, str) or '\0' in root_dir:
        return False
    try:
        os.fsencode(root_dir)
    except ValueError:
        return False
    return True


def _url_port(url):
    """The TCP port of usable URL `url` (`_usable_url`)."""
    parts = urlsplit(url)
    return parts.port or (443 if parts.scheme == 'https' else 80)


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
    Unparsable files (including one whose URL can't be parsed, whose
    root directory can't be a path, or whose pid is no positive integer
    within the platform's range of process ids), servers listening on a
    UNIX socket and servers whose process no longer exists are skipped.
    So is a file with a token whose pid is another user's process, or
    (on Linux and macOS) a process that has exited but isn't reaped yet
    or that started more than `_START_SLACK` seconds after the file was
    written (on Linux, unless it is the kernel's parent and listens on
    the file's port: see `_same_process`): its server is gone and the
    pid is another process's, so whatever listens on its port now must
    not get the token. A file with a token and no pid is skipped as
    well (`jupyter server list` skips it too): nothing shows that its
    server is running. Nothing is deleted and no subprocess is run.

    Parameters
    ----------
    runtime_dir : pathlib.Path, optional
        The directory to read (default: the user's Jupyter runtime
        directory).

    Returns
    -------
    list of ServerInfo
    """
    return _running_servers(runtime_dir)


def _running_servers(runtime_dir=None, stale=None):
    """`running_servers`; why each stale file was skipped is appended to `stale` (a list)."""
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
            server = _read_server_file(path, stale)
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
    return _session_path(server, session)


def _session_path(server, session):
    """`<root_dir>/<session path>` of `server`'s `session`, or `None` without a path."""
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
    stale = []
    servers = [] if runtime_dir is None else _running_servers(runtime_dir, stale)
    asked = []
    for server in servers:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        asked.append(_display_url(server.url))
        session = _session_for_kernel(server, kernel_id, min(timeout, remaining))
        if session is None:
            continue
        # Colab URL-quotes the session's name and path (hosted Colab,
        # 2026-12: "a 100%.ipynb" is 'a%20100%25.ipynb')
        notebook = session.get('notebook')
        name = notebook.get('name') if isinstance(notebook, dict) else None
        if isinstance(name, str) and name:
            return unquote(name)
        path = session.get('path')
        if not isinstance(path, str) or not path:
            path = notebook.get('path') if isinstance(notebook, dict) else None
        if isinstance(path, str) and path:
            name = unquote(path).rstrip('/').rpartition('/')[2]
            if name:
                return name
    if tried is not None:
        tried.append(_servers_tried(runtime_dir, servers, asked, kernel_id, stale))
    return None


# why a stale server file was skipped (`_read_server_file`), for one
# file and for several
_STALE_REASONS = {
    'other-user': ("pid is another user's process",
                   "pids are other users' processes"),
    'not-writer': ("pid is not the process that wrote it",
                   "pids are not the processes that wrote them"),
}


def _stale_note(stale):
    """
    The part of the lookup's message that counts the `stale` files
    skipped, by reason (`'no-pid'`: a file with a token and no pid).
    """
    notes = []
    counts = {reason: stale.count(reason) for reason in _STALE_REASONS if reason in stale}
    if len(counts) == 1:
        ((reason, count),) = counts.items()
        one, several = _STALE_REASONS[reason]
        if count == 1:
            notes.append(f"skipped 1 server file as stale: its {one}")
        else:
            notes.append(f"skipped {count} server files as stale: their {several}")
    elif counts:
        parts = ', '.join(
            f"{count} whose {_STALE_REASONS[reason][count != 1]}"
            for reason, count in counts.items()
        )
        notes.append(f"skipped {sum(counts.values())} server files as stale: {parts}")
    no_pid = stale.count('no-pid')
    if no_pid == 1:
        notes.append("skipped 1 server file that has a token but no pid")
    elif no_pid:
        notes.append(f"skipped {no_pid} server files that have a token but no pid")
    return '; '.join(notes)


def _servers_tried(runtime_dir, servers, asked, kernel_id, stale=()):
    """
    What asking `servers` (of which `asked`) in `runtime_dir` for `kernel_id` found: nothing.

    `stale` holds the reason each server file with a token was skipped
    for (see `_read_server_file`).
    """
    where = 'no Jupyter runtime directory' if runtime_dir is None else str(runtime_dir)
    skipped = _stale_note(list(stale)) if stale else ''
    if not servers:
        found = f"none asked; {skipped}" if stale else "none running"
        return f"Jupyter servers in {where} ({found})"
    unasked = len(servers) - len(asked)
    note = f"; {unasked} not asked: time budget used up" if unasked else ""
    if stale:
        note += f"; {skipped}"
    return (
        f"sessions of the Jupyter servers in {where} (asked "
        f"{', '.join(asked) or 'none'}: no session for kernel "
        f"{kernel_id} found{note})"
    )


def _colab_name(kernel_id, timeout, deadline, tried=None):
    """
    `colab_notebook_name` with a deadline (see there); never raises.

    Without a name, each step that ran is described in `tried` (a list).
    """
    try:
        if kernel_id is None:
            if tried is not None:
                tried.append('Jupyter server sessions (not running in a Jupyter kernel)')
            return None
        return _colab_name_from_servers(kernel_id, timeout, deadline, tried)
    except Exception as e:    # pylint: disable=broad-exception-caught
        if tried is not None:
            tried.append(f"the Colab notebook name (failed: {type(e).__name__})")
        return None


def colab_notebook_name(timeout=COLAB_LOOKUP_TIMEOUT):
    """
    The name of the Colab notebook this kernel runs, or `None`.

    Colab notebooks aren't files on the VM, so a Colab notebook's
    default Project is named for the notebook's name: the name of the
    session for this kernel on the servers listed in the Jupyter
    runtime directory (`running_servers()`), else the last part of the
    session's path, URL-unquoted (Colab quotes both). Without such a
    session (e.g. `colab run`, which opens none), `None`.

    Colab's front-end isn't asked (`get_ipynb`): in hosted Colab
    (2026-12) its reply carried no notebook name, for a notebook opened
    from GitHub or saved in Drive, and without a browser it gets no
    reply at all, so asking only cost time.

    Parameters
    ----------
    timeout : float, optional
        Seconds for each request (default: `COLAB_LOOKUP_TIMEOUT`); the
        whole call takes at most `LOOKUP_BUDGET` seconds.

    Returns
    -------
    str or None
        The notebook's name, or `None` if no session names it. Never
        raises.
    """
    deadline = time.monotonic() + LOOKUP_BUDGET
    try:
        kernel_id = current_kernel_id()
    except Exception:    # pylint: disable=broad-exception-caught
        kernel_id = None
    return _colab_name(kernel_id, timeout, deadline)


def _serves_cwd(server):
    """Whether `server`'s root directory holds the working directory."""
    try:
        cwd = Path.cwd().resolve()
        root = server.root_dir.resolve()
    except (OSError, RuntimeError, ValueError):
        # ValueError: a path no file system can hold (`_read_server_file`
        # skips such a root, but one may get past any check)
        return False
    return root == cwd or root in cwd.parents


def _ask_servers(kernel_id, deadline, tried):
    """
    Ask the runtime dir's servers for `kernel_id`'s notebook.

    The server that started the kernel is its parent process: it is
    asked first (in JupyterLab, Notebook and nbclassic its answer is the
    only request). Then (a kernelspec that wraps the kernel gives it
    another parent) the servers whose root holds the working directory
    (a kernel started by a server runs in its notebook's folder), then
    the rest, newest first in each group. So a listed server that never
    answers (e.g., one suspended in its terminal) doesn't delay the
    lookup. Kernel ids are unique, so once a server has a session for
    `kernel_id`, no other server is asked. That session names the
    notebook if its path is a `.ipynb` file or its type is "notebook"
    or "file": its path is returned as found if the file exists, else
    as gone (the notebook was moved or deleted outside Jupyter, or it is
    VS Code's made-up path). A console's session (type "console", also
    for a file in the editor) names no notebook.

    Returns
    -------
    tuple of (str or None, str or None, bool)
        The notebook's path if it exists (or `None`); the path of a
        notebook session whose file doesn't exist (or `None`); and
        whether a server had a session for `kernel_id` (it answered: if
        it named neither, the kernel has no notebook).
    """
    runtime_dir = _runtime_dir()
    stale = []
    servers = [] if runtime_dir is None else _running_servers(runtime_dir, stale)
    parent = os.getppid()
    # stable: newest first within each group
    servers.sort(key=lambda server: (server.pid != parent, not _serves_cwd(server)))
    asked = []
    for server in servers:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        asked.append(_display_url(server.url))
        session = _session_for_kernel(server, kernel_id, min(LOOKUP_TIMEOUT, remaining))
        if session is None:
            continue
        path = _session_path(server, session)
        if path is None:
            continue
        try:
            path = str(Path(path).resolve())
        except (OSError, RuntimeError, ValueError):
            # e.g. a NUL in the path: no file can have it
            tried.append(
                f"sessions of the Jupyter servers ({_display_url(server.url)}'s "
                f"session for kernel {kernel_id} names no usable path)"
            )
            return None, None, True
        # a text notebook (e.g. a `.py` file opened with Jupytext) is a
        # session whose path is no `.ipynb`: of type "file" in JupyterLab
        # and Notebook 7 (they set "notebook" only for a `.ipynb` file),
        # "notebook" in the classic Notebook; a console's is "console"
        if path.endswith('.ipynb') or session.get('type') in ('notebook', 'file'):
            if os.path.isfile(path):
                return path, None, True
            tried.append(
                f"sessions of the Jupyter servers ({_display_url(server.url)}'s "
                f"session for kernel {kernel_id} names a notebook file that "
                f"doesn't exist: {path!r})"
            )
            return None, path, True
        tried.append(
            f"sessions of the Jupyter servers ({_display_url(server.url)}'s "
            f"session for kernel {kernel_id} names no notebook file: {path!r})"
        )
        return None, None, True
    tried.append(_servers_tried(runtime_dir, servers, asked, kernel_id, stale))
    return None, None, False


def _session_name_kind(session_name):
    """
    What `JPY_SESSION_NAME` (`session_name`) says about this kernel's notebook.

    Returns
    -------
    str or None
        `'none'` if it names no notebook: neither a `.ipynb` path nor an
        existing file, and no file suffix (a JupyterLab console:
        `<cwd>/Console 1`); `'ask'` if it names a missing file with a
        suffix (a text notebook renamed since its kernel started, e.g.
        `Untitled.py`, or a console for a file in the editor that was
        renamed): only the servers can tell;
        `None` if it may name a notebook (not set, a directory, a
        `.ipynb` path, an existing file, a name that can't be resolved,
        or in Colab, whose names are notebook names, not files on the
        VM).
    """
    if (
            not session_name or
            session_name.endswith(('/', os.sep)) or
            config.environment == 'Colaboratory'
    ):
        return None
    try:
        path = _from_session_name(session_name)
    except (OSError, RuntimeError):
        # no working directory (deleted), or a symlink loop: can't tell,
        # so not "no notebook"; the lookup then fails and falls back
        return None
    if path.endswith('.ipynb') or os.path.exists(path):
        return None
    return 'ask' if Path(path).suffix else 'none'


def non_notebook_session():
    """
    The kernel's Jupyter session name if it is no notebook's, or `None`.

    jupyter_server sets `JPY_SESSION_NAME` for every kernel it starts,
    notebook or not: a JupyterLab console's kernel gets `<cwd>/Console
    1`. A session name that is neither a `.ipynb` path nor an existing
    file names no notebook. If it has a file suffix, the notebook
    lookup (`get_notebook_path()`, which asks the servers then) decides
    instead: it may find the notebook (a text notebook renamed since
    its kernel started), and if no server could be asked, it can't
    tell, so the name isn't taken as a console's (the lookup's failure
    is then warned about). (Outside Colab only: Colab's names are
    notebook names, not files on the VM.) Never raises: any error
    gives `None`, and the notebook lookup then reports it.

    Returns
    -------
    str or None
        `JPY_SESSION_NAME` if it is set and names no notebook, else
        `None` (also when it names a directory: nbclassic's sessions,
        whose notebook the server lookup finds).
    """
    session_name = os.environ.get('JPY_SESSION_NAME')
    try:
        kind = _session_name_kind(session_name)
        if kind == 'ask':
            try:
                get_notebook_path()
            except ProjectNotebookNotFoundError:
                # no notebook only if a server's session for this kernel
                # says so, not if the lookup couldn't ask
                return session_name if _CACHE['result'][2] else None
            return None
    # `import davos` must never raise because of the lookup
    except Exception:    # pylint: disable=broad-exception-caught
        return None
    return session_name if kind == 'none' else None


def _colab_session_file(tried):
    """
    (Colab) `JPY_SESSION_NAME`'s path if it names an existing `.ipynb` file, else `None`.

    Without one, what it names (if it is set) is appended to `tried`.
    """
    session_name = os.environ.get('JPY_SESSION_NAME')
    if not session_name:
        return None
    try:
        path = _from_session_name(session_name)
    except (OSError, RuntimeError, ValueError) as e:
        tried.append(f'JPY_SESSION_NAME (cannot be resolved: {type(e).__name__})')
        return None
    if path.endswith('.ipynb') and os.path.isfile(path):
        return path
    tried.append(f'JPY_SESSION_NAME (names no .ipynb file: {path!r})')
    return None


def _lookup():
    """
    One lookup: `(True, path, False)` or `(False, message, no_notebook)`.

    `no_notebook`: the failure is that this kernel has no notebook (a
    console), not that the notebook couldn't be found.
    """
    deadline = time.monotonic() + LOOKUP_BUDGET
    if config.environment == 'Colaboratory':
        # A Colab notebook is no file on the VM: its name comes from the
        # session. JPY_SESSION_NAME, which Colab's server sets for kernels
        # started from the browser, is `<kernel cwd>/<the session's name
        # when the kernel started>`: a made-up path, and for a Drive
        # notebook the file id (hosted Colab, 2026-12: '/content/<id>').
        tried = []
        name = _colab_name(current_kernel_id(), COLAB_LOOKUP_TIMEOUT, deadline, tried)
        if name is not None:
            return True, name, False
        # no session for this kernel: it wasn't started from Colab's
        # front-end, but by code on the VM that runs a notebook file in
        # Colab's kernel (`jupyter nbconvert --execute other.ipynb`,
        # nbclient), whose JPY_SESSION_NAME names that file, as outside
        # Colab
        notebook = _colab_session_file(tried)
        if notebook is not None:
            return True, notebook, False
        return False, ("Could not find the notebook for this kernel. Tried: "
                       + '; '.join(tried)), False
    session_name = os.environ.get('JPY_SESSION_NAME')
    kind = _session_name_kind(session_name)
    no_notebook = (f"This kernel's Jupyter session ({session_name!r}) is "
                   "not a notebook (e.g., a JupyterLab console)")
    if kind == 'none':
        return False, no_notebook, True
    tried = []
    # 1. the servers: they know the notebook's current path
    kernel_id = current_kernel_id()
    answered = False
    gone = None
    if kernel_id is None:
        tried.append('Jupyter server sessions (not running in a Jupyter kernel)')
    else:
        found, gone, answered = _ask_servers(kernel_id, deadline, tried)
        if found is not None:
            return True, found, False
    if kind == 'ask' and gone is None:
        if answered:
            # the kernel's session names no notebook (a console's): the
            # missing file is no renamed notebook
            return False, no_notebook, True
        # no server could tell (none asked, a stale file skipped, no
        # answer): say what was tried, not "no notebook"
        tried.append(f'JPY_SESSION_NAME (names no file: {_from_session_name(session_name)!r})')
        return False, ("Could not find the notebook for this kernel. Tried: "
                       + '; '.join(tried)), False
    # 2. JPY_SESSION_NAME, if it names an existing file
    named = None
    if gone is not None:
        # the server's session names the notebook's current path; this
        # is the name the notebook had when the kernel started, and a
        # file of that name now is another one (renamed, then reused)
        pass
    elif not session_name:
        tried.append('JPY_SESSION_NAME (not set)')
    elif session_name.endswith(('/', os.sep)):
        # a session opened without a file name (nbclassic sends an empty
        # one): jupyter_server sets `<kernel cwd>/`, which names no notebook
        tried.append('JPY_SESSION_NAME (names a directory, not a notebook)')
    else:
        try:
            named = _from_session_name(session_name)
        except (OSError, RuntimeError) as e:
            # a relative name and no working directory (deleted), or a
            # symlink loop
            tried.append(f'JPY_SESSION_NAME (cannot be resolved: {type(e).__name__})')
        else:
            if os.path.isfile(named):
                return True, named, False
            tried.append(f'JPY_SESSION_NAME (names no file: {named!r})')
    # 3. VS Code's variable, if it names an existing file
    shell = config.ipython_shell
    vsc_file = None if shell is None else shell.user_ns.get('__vsc_ipynb_file__')
    if isinstance(vsc_file, str) and vsc_file:
        vsc_path = str(Path(vsc_file).resolve())
        if os.path.isfile(vsc_path):
            return True, vsc_path, False
        tried.append(f"VS Code's __vsc_ipynb_file__ (names no file: {vsc_path!r})")
    else:
        tried.append("VS Code's __vsc_ipynb_file__ (not set)")
    # 4. the notebook file that doesn't exist (moved or deleted outside
    # Jupyter): the caller warns about that file and uses the fallback
    # Project. The server's session names its current path; the
    # session's name, the one it had when the kernel started.
    if gone is not None:
        return True, gone, False
    if named is not None:
        return True, named, False
    return False, ("Could not find the notebook for this kernel. Tried: "
                   + '; '.join(tried)), False


def get_notebook_path(*, refresh=False):
    """
    Get the absolute path to the current notebook.

    In a Colab notebook, this is the notebook's name instead (Colab
    notebooks aren't files on the VM; a notebook file that other code
    runs in Colab's kernel on the VM has its path). The first call looks
    the path up (see the module docstring), within `LOOKUP_BUDGET`
    seconds; later calls return the cached result, or raise the cached
    failure again.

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
        tried. An unexpected error of the lookup is reported (and
        cached) this way too, so nothing else is raised.
    """
    if refresh or 'result' not in _CACHE:
        try:
            _CACHE['result'] = _lookup()
        # e.g. a malformed server file or session the checks didn't
        # foresee: `import davos` must never raise because of it
        except Exception as e:    # pylint: disable=broad-exception-caught
            _CACHE['result'] = (
                False, f"The notebook lookup failed ({type(e).__name__}: {e})", False
            )
    found, value, _ = _CACHE['result']
    if found:
        return value
    raise ProjectNotebookNotFoundError(value)
