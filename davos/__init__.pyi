from pathlib import PosixPath
from types import ModuleType
from typing import Final, Literal
from davos.core.config import DavosConfig
from davos.core.engine import smuggle as smuggle
from davos.core.project import (
    AbstractProject as AbstractProject,
    ConcreteProject as ConcreteProject,
    DAVOS_CONFIG_DIR as DAVOS_CONFIG_DIR,
    DAVOS_PROJECT_DIR as DAVOS_PROJECT_DIR,
    Project as Project,
    get_project as get_project,
    prune_projects as prune_projects,
    use_default_project as use_default_project,
)

__all__ = [
    'DAVOS_CONFIG_DIR',
    'DAVOS_PROJECT_DIR',
    'config',
    'configure',
    'get_project',
    'Project',
    'prune_projects',
    'require_pip',
    'require_python',
    'smuggle',
    'use_default_project',
]
__version__: Final[str]

config: DavosConfig

class ConfigProxyModule(ModuleType):
    def __getattr__(self, name: str) -> object: ...
    def __setattr__(self, name: str, value: object) -> None: ...
    @property
    def all_projects(self) -> list[AbstractProject | ConcreteProject]: ...

def configure(*, active: bool = ..., allow_outside_project: bool = ..., auto_rerun: bool = ..., bubbles: bool = ...,
              confirm_install: bool = ..., noninteractive: bool = ...,
              pip_executable: PosixPath | str = ..., project: ConcreteProject | PosixPath | str | None = ...,
              restart_timeout: float = ..., suppress_stdout: bool = ...) -> None: ...
def require_pip(version_spec: str, warn: bool | None = ..., extra_msg: str | None = ...,
                prereleases: bool | None = ...) -> None: ...
def require_python(version_spec: str, warn: bool | None = ..., extra_msg: str | None = ...,
                   prereleases: bool | None = ...) -> None: ...
