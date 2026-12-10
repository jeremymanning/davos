from typing import Literal, Protocol

from davos.core.installers.base import InstallPlan
from davos.core.onion import SmuggleRequest

__all__ = [
    'Loader',
    'UnbubbledLoader',
    'get_loader',
]

class Loader(Protocol):
    def load(self, request: SmuggleRequest, plan: InstallPlan | None) -> object: ...

class UnbubbledLoader:
    def load(self, request: SmuggleRequest, plan: InstallPlan | None) -> object: ...

def get_loader() -> Loader: ...
