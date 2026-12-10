from davos.core.config import IpythonShell

__all__ = list[str]

def _set_custom_showsyntaxerror() -> None: ...
def _showsyntaxerror_davos(ipy_shell: IpythonShell, filename: str | None = ...,
                           running_compiled_code: bool = ...) -> None: ...
