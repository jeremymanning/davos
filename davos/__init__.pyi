from pathlib import Path
from types import ModuleType
from typing import Final, Literal
from davos.core.config import DavosConfig, _Environment, _IpythonShell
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

# `davos.config`'s fields, which `ConfigProxyModule` makes module
# attributes (`davos.auto_rerun = True` sets `davos.config.auto_rerun`).
# A module attribute has one type for reading and assigning: `project`
# and `pip_executable` take what can be assigned (read
# `davos.config.project` for the active Project's type), and the
# read-only fields are `Final`.
active: bool
allow_outside_project: bool
auto_rerun: bool
bubbles: bool
confirm_install: bool
noninteractive: bool
pip_executable: Path | str | None
project: Project | Path | str | None
restart_timeout: float
suppress_stdout: bool
conda_avail: Final[bool]
environment: Final[_Environment]
ipython_shell: Final[_IpythonShell | None]
pip_executable_explicit: Final[bool]
smuggled: Final[dict[str, str]]
# `ConfigProxyModule.all_projects`
all_projects: Final[list[AbstractProject | ConcreteProject]]

class ConfigProxyModule(ModuleType):
    def __getattr__(self, name: str) -> object: ...
    def __setattr__(self, name: str, value: object) -> None: ...
    @property
    def all_projects(self) -> list[AbstractProject | ConcreteProject]: ...

def configure(*, active: bool = ..., allow_outside_project: bool = ..., auto_rerun: bool = ..., bubbles: bool = ...,
              confirm_install: bool = ..., noninteractive: bool = ...,
              pip_executable: Path | str = ...,
              project: Project | Path | str | None = ...,
              restart_timeout: float = ..., suppress_stdout: bool = ...) -> None: ...
def require_pip(version_spec: str, warn: bool | None = ..., extra_msg: str | None = ...,
                prereleases: bool | None = ...) -> None: ...
def require_python(version_spec: str, warn: bool | None = ..., extra_msg: str | None = ...,
                   prereleases: bool | None = ...) -> None: ...
