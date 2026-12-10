"""Installer layer: one `Installer` per package manager, looked up by name."""

from __future__ import annotations

import importlib
from typing import Final, cast

from davos.core.installers.base import Installer
from davos.core.onion import InstallerName

__all__ = ["FALLBACKS", "get_installer"]

FALLBACKS: Final[dict[InstallerName, tuple[InstallerName, ...]]] = {
    "pip": ("uv",),
    "uv": ("pip",),
    "conda": ("mamba", "pip"),
    "mamba": ("conda", "pip"),
}

_INSTALLER_CLASSES: Final[dict[InstallerName, str]] = {
    "pip": "davos.core.installers.pip:PipInstaller",
    "uv": "davos.core.installers.uv:UvInstaller",
    "conda": "davos.core.installers.conda:CondaInstaller",
    "mamba": "davos.core.installers.conda:MambaInstaller",
}

_instances: dict[InstallerName, Installer] = {}


def get_installer(name: InstallerName) -> Installer:
    """The (cached) installer instance for `name`; its module is imported lazily."""
    if name not in _instances:
        module_name, _, class_name = _INSTALLER_CLASSES[name].partition(":")
        cls = cast("type[Installer]", getattr(importlib.import_module(module_name), class_name))
        _instances[name] = cls()
    return _instances[name]
