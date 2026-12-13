from davos.core.config import _IpythonShell

__all__ = []

def _set_custom_showsyntaxerror() -> None: ...
def _showsyntaxerror_davos(ipy_shell: _IpythonShell, filename: str | None = ...,
                           running_compiled_code: bool = ...) -> None: ...
