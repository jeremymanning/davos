from collections.abc import Callable, Sequence
from typing import Literal, NoReturn

__all__ = [
    'auto_restart_rerun',
    'prompt_restart_rerun_buttons',
]

def auto_restart_rerun(pkgs: Sequence[str], timeout: float, on_request: Callable[[], object]) -> NoReturn: ...
def prompt_restart_rerun_buttons(pkgs: Sequence[str]) -> None: ...
