from typing import Final, Literal

__all__ = [
    'ENV_ALLOW_OUTSIDE_PROJECT',
    'ensure_outside_project_allowed',
    'env_allows_outside_project',
    'request_outside_project_consent',
    'stdin_is_interactive',
]

ENV_ALLOW_OUTSIDE_PROJECT: Final[str]

def env_allows_outside_project() -> bool: ...
def stdin_is_interactive() -> bool: ...
def request_outside_project_consent() -> bool: ...
def ensure_outside_project_allowed() -> None: ...
