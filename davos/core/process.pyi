import os
import subprocess
from collections.abc import Mapping, Sequence
from typing import Literal

__all__ = list[Literal['run_command']]

def run_command(cmd: Sequence[str | os.PathLike[str]], *, live: bool,
                env: Mapping[str, str] | None = ...) -> subprocess.CompletedProcess[str]: ...
