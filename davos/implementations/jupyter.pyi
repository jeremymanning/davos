from collections.abc import Sequence
from typing import Final, Literal

__all__ = list[Literal['JS_SETTLE', 'auto_restart_rerun', 'prompt_restart_rerun_buttons']]

JS_SETTLE: Final[float]

def auto_restart_rerun(pkgs: Sequence[str], timeout: float) -> None: ...
def prompt_restart_rerun_buttons(pkgs: Sequence[str]) -> None: ...
