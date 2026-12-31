from collections.abc import Callable, Sequence
from typing import Final

__all__ = ['JS_SETTLE', 'auto_restart_rerun', 'prompt_restart_rerun_buttons']

JS_SETTLE: Final[float]

def auto_restart_rerun(pkgs: Sequence[str], timeout: float, on_request: Callable[[], object]) -> None: ...
def prompt_restart_rerun_buttons(pkgs: Sequence[str]) -> None: ...
