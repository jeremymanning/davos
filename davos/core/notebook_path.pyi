from dataclasses import dataclass, field
from email.message import Message
from pathlib import Path
from typing import Final, IO
from urllib.request import HTTPRedirectHandler, OpenerDirector, Request

__all__ = [
    'LOOKUP_BUDGET',
    'LOOKUP_TIMEOUT',
    'ServerInfo',
    'current_kernel_id',
    'get_notebook_path',
    'notebook_from_sessions',
    'running_servers',
]

_Session = dict[str, object]
_LookupResult = tuple[bool, str]

LOOKUP_TIMEOUT: Final[float]
LOOKUP_BUDGET: Final[float]
_SERVER_FILE_PATTERNS: Final[tuple[str, str]]
_MAX_RESPONSE_BYTES: Final[int]
_CACHE: dict[str, _LookupResult]

@dataclass(frozen=True)
class ServerInfo:
    url: str
    token: str = field(repr=False)
    root_dir: Path
    pid: int | None

class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(
        self, req: Request, fp: IO[bytes], code: int, msg: str, headers: Message, newurl: str
    ) -> None: ...

_OPENER: Final[OpenerDirector]

def _runtime_dir() -> Path | None: ...
def _mtime(path: Path) -> float: ...
def _pid_alive(pid: int) -> bool: ...
def _read_server_file(path: Path) -> ServerInfo | None: ...
def running_servers(runtime_dir: Path | None = None) -> list[ServerInfo]: ...
def current_kernel_id() -> str | None: ...
def _display_url(url: str) -> str: ...
def _session_for_kernel(server: ServerInfo, kernel_id: str, timeout: float) -> _Session | None: ...
def notebook_from_sessions(server: ServerInfo, kernel_id: str, timeout: float) -> str | None: ...
def _from_session_name(session_name: str) -> str: ...
def _colab_notebook_name(servers: list[ServerInfo], kernel_id: str, deadline: float) -> str | None: ...
def _ask_servers(kernel_id: str, deadline: float, tried: list[str]) -> str | None: ...
def _lookup() -> _LookupResult: ...
def get_notebook_path(*, refresh: bool = False) -> str: ...
