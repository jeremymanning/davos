from typing import Literal

from packaging.requirements import Requirement

__all__ = [
    'conda_to_pep440',
]

def conda_to_pep440(spec: str) -> Requirement: ...
