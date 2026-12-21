"""Model ids: what may be sent to each kind of provider.

A model id chosen through the API reaches the provider adapter. For most kinds it goes
in the JSON body, but the Google SDK builds a URL from it, and treats an id that starts
with ``projects/`` as a full resource path, ignoring the configured project. So every
kind has a closed pattern, checked when a session is created or changed and again right
before a request is sent.
"""

import re
from typing import Final

_BARE: Final = r"[A-Za-z0-9][A-Za-z0-9._:@-]{0,127}"

PATTERNS: Final[dict[str, re.Pattern[str]]] = {
    # Part of the request URL: bare lowercase ids only, never a path.
    "gemini": re.compile(r"[a-z0-9][a-z0-9._@-]{0,127}"),
    "claude": re.compile(_BARE),
    "openai": re.compile(_BARE),
    # Local servers name models like ``huihui_ai/qwen3:14b``; the id travels in the body.
    "openai_compatible": re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@/+-]{0,199}"),
}
DEFAULT_PATTERN: Final = PATTERNS["openai_compatible"]

# Kinds whose model id is part of the URL: a model list that cannot be read must not be
# an excuse to accept an unchecked id.
FAIL_CLOSED_KINDS: Final = frozenset({"gemini"})


def is_valid(kind: str, model: str) -> bool:
    if not PATTERNS.get(kind, DEFAULT_PATTERN).fullmatch(model):
        return False
    # No path tricks, whatever the kind allows (``a/../b``, ``a//b``).
    return all(part not in ("", ".", "..") for part in model.split("/"))
