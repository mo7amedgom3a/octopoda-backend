"""URL-slug derivation shared by the modules that expose human-readable keys.

``identity`` derives organization slugs from a name; ``projects`` derives project and architecture
slugs the same way. The rule is identical, so it lives here instead of being copied twice.

Pure string work: no I/O, no logging, no module concepts. Callers decide what an empty result means
(identity falls back to ``org``; projects rejects the name with a 422).
"""

import re

MAX_SLUG_LENGTH = 64

_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def slugify(value: str, *, max_length: int = MAX_SLUG_LENGTH) -> str:
    """Lowercase, dash-separated slug; ``""`` when nothing alphanumeric survives.

    >>> slugify("Orders Platform")
    'orders-platform'
    >>> slugify("!!!")
    ''
    """
    slug = _NON_ALNUM.sub("-", value.strip().lower()).strip("-")
    return slug[:max_length].rstrip("-")
