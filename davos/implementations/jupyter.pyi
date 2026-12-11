from collections.abc import Sequence
from typing import Literal

__all__ = list[Literal['auto_restart_rerun', 'prompt_restart_rerun_buttons']]

def auto_restart_rerun(pkgs: Sequence[str], timeout: float) -> None: ...
def prompt_restart_rerun_buttons(pkgs: Sequence[str]) -> None: ...
