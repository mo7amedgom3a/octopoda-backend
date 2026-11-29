"""Field-level provenance and authority (08 §3.7, decision WH14).

One table, two consumers: the apply step writes a provenance row per touched path, and conflict
detection asks whether the current writer of that path is protected (``user``).
"""

from app.modules.warehouse.domain.value_objects import ChangeOrigin
from app.shared.vocabulary import Authority

#: Origin → authority. An import is the only writer that can claim ``terraform``; everything a
#: person or an agent does is ``user`` (an accepted agent proposal is a human decision).
_AUTHORITY_BY_ORIGIN: dict[ChangeOrigin, Authority] = {
    ChangeOrigin.IMPORT: Authority.TERRAFORM,
}

#: Authority that may be overwritten silently (only by a stronger writer).
PROTECTED_AUTHORITY = Authority.USER


def authority_for(origin: ChangeOrigin) -> Authority:
    return _AUTHORITY_BY_ORIGIN.get(origin, Authority.USER)


def is_protected(authority: Authority | None) -> bool:
    """``user`` fields are never overwritten silently (I5)."""
    return authority == PROTECTED_AUTHORITY
