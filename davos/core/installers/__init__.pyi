from typing import Final, Literal

from davos.core.installers.base import Installer
from davos.core.onion import InstallerName

__all__ = list[Literal['FALLBACKS', 'get_installer']]

FALLBACKS: Final[dict[InstallerName, tuple[InstallerName, ...]]]
_INSTALLER_CLASSES: Final[dict[InstallerName, str]]
_instances: dict[InstallerName, Installer]

def get_installer(name: InstallerName) -> Installer: ...
