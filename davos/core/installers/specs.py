"""Translation of conda match specs into PEP 440 requirements."""

from __future__ import annotations

import re
from typing import Final

from packaging.requirements import InvalidRequirement, Requirement

from davos.core.exceptions import OnionArgumentError

__all__ = ["conda_to_pep440"]

_NAME_RE: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
# `=1.2` / `=1.2=build`, but not `==`, `>=`, `<=`, `!=`, `~=`
_FUZZY_RE: Final = re.compile(r"=(?!=)([^=\s]+)(?:=[^=\s]+)?")


def _rejection(spec: str) -> OnionArgumentError:
    return OnionArgumentError(
        f"conda spec {spec!r} cannot be used in an onion comment; "
        "write name=1.2 or name>=1.2"
    )


def conda_to_pep440(spec: str) -> Requirement:
    """The PEP 440 `Requirement` equivalent to the conda `spec`.

    `name` stays `name`; `name=1.2` and `name=1.2=build` become `name==1.2.*`;
    `==`, `>=`, `<`, `~=` ... specifiers pass through; a `channel::` prefix is
    dropped. Specs with a bracket form, `|` alternatives or a space-separated
    version raise `OnionArgumentError`.
    """
    text = spec.strip()
    if "::" in text:
        text = text.rpartition("::")[2]
    if any(c in text for c in "[]|()") or re.search(r"\s", text):
        raise _rejection(spec)
    name_match = _NAME_RE.match(text)
    if name_match is None:
        raise _rejection(spec)
    name, rest = name_match.group(0), text[name_match.end() :]
    fuzzy = _FUZZY_RE.fullmatch(rest)
    if fuzzy is not None:
        version = fuzzy.group(1)
        rest = f"=={version.removesuffix('*').removesuffix('.')}.*"
    try:
        return Requirement(name + rest)
    except InvalidRequirement as e:
        raise _rejection(spec) from e
