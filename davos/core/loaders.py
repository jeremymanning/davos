"""
Loaders: how a smuggled module is imported once it is installed.

In 0.3.0.dev0 every smuggle is unbubbled: the module is imported from
`sys.path` (the active Project's environment first) like any other
import. `get_loader()` is the hook through which a later milestone plugs
in bubbles (`davos.config.bubbles`).
"""

from __future__ import annotations

import importlib
import sys
from typing import Protocol

from davos.core.installers.base import InstallPlan
from davos.core.onion import SmuggleRequest

__all__ = ["Loader", "UnbubbledLoader", "get_loader"]


class Loader(Protocol):    # pylint: disable=too-few-public-methods
    """Imports the object a `SmuggleRequest` names."""

    def load(self, request: SmuggleRequest, plan: InstallPlan | None) -> object:
        """The smuggled object (`plan` is what was just installed, if anything)."""


class UnbubbledLoader:    # pylint: disable=too-few-public-methods
    """Imports from `sys.path`, as a plain `import` would."""

    def load(self, request: SmuggleRequest, plan: InstallPlan | None) -> object:
        """`request.name` (or its top-level package when `request.top_level`)."""
        del plan  # unbubbled: what was installed doesn't change how to import
        # the core module is looked up at call time (it imports the
        # environment-specific implementations)
        from davos.core import core

        importlib.invalidate_caches()
        obj = core.import_name(request.name)
        if request.top_level:
            return sys.modules[request.top_name]
        return obj


def get_loader() -> Loader:
    """The loader for the next smuggle (always unbubbled in 0.3.0.dev0)."""
    return UnbubbledLoader()
