"""What an answer of the connected system becomes for the model, and under which TLP.

The text is untrusted: the loop escapes and fences it (``tool_runner``). Here it is only read
for its TLP, made shorter in a way that says so, and searched for the address of its screen.
"""

import json
import re
from collections.abc import Iterator
from typing import Any, Final
from urllib.parse import urljoin, urlsplit

from magi.melchior.models import Tlp
from magi.orchestrator.pipeline import TLP_SEVERITY

STRICTEST: Final = TLP_SEVERITY[0]
MAX_URL_CHARS = 2000
_INCIDENT_ID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
# Items shown of a list, characters of a text: the largest pair that fits is used.
_CUTS = ((200, 20_000), (100, 8_000), (50, 4_000), (25, 2_000), (10, 1_000), (5, 500), (3, 300))
_MAX_NODES = 200_000

_TLPS: Final = {
    "clear": Tlp.CLEAR.value,
    "white": Tlp.CLEAR.value,
    "green": Tlp.GREEN.value,
    "amber": Tlp.AMBER.value,
    "amber+strict": Tlp.AMBER_STRICT.value,
    "amber_strict": Tlp.AMBER_STRICT.value,
    "amber-strict": Tlp.AMBER_STRICT.value,
    "red": Tlp.RED.value,
}


def parse(text: str) -> tuple[bool, Any]:
    """(whether it is JSON, the value)."""
    try:
        return True, json.loads(text)
    except (ValueError, RecursionError):
        return False, None


def tlp_of(value: object) -> str:
    """A level of Nik as one of MAGI. One nobody knows counts as the strictest."""
    level = str(value).strip().lower().removeprefix("tlp:").strip()
    return _TLPS.get(level, STRICTEST)


def strictest(*levels: str | None) -> str:
    known = [level for level in levels if level is not None]
    if not known:
        return STRICTEST
    return min((v if v in TLP_SEVERITY else STRICTEST for v in known), key=TLP_SEVERITY.index)


def _levels(value: Any) -> Iterator[str]:
    waiting = [value]
    seen = 0
    while waiting:
        seen += 1
        if seen > _MAX_NODES:  # not looked at to the end
            yield STRICTEST
            return
        item = waiting.pop()
        if isinstance(item, dict):
            for key, inner in item.items():
                # Whatever is called something with "tlp" states a level; one that is not
                # understood (null, an object, a number, another word) is the strictest.
                if "tlp" in key.lower():
                    found = inner if isinstance(inner, list) and inner else [inner]
                    yield from (tlp_of(v) if isinstance(v, str) else STRICTEST for v in found)
                if isinstance(inner, (dict, list)):
                    waiting.append(inner)
        elif isinstance(item, list):
            waiting.extend(v for v in item if isinstance(v, (dict, list)))


def found_tlp(value: Any) -> str | None:
    """The strictest TLP anywhere in an answer; None when it states none."""
    levels = list(_levels(value))
    return strictest(*levels) if levels else None


def states_own_tlp(value: Any) -> bool:
    """Whether the answer says at its top level which TLP it has."""
    return isinstance(value, dict) and value.get("tlp") not in (None, "")


def _short(value: Any, items: int, chars: int, depth: int = 0) -> Any:
    if isinstance(value, str) and len(value) > chars:
        return f"{value[:chars]}[... {len(value) - chars} more characters not shown]"
    if depth > 60 and isinstance(value, (dict, list)):
        return "[... nested too deeply, not shown]"
    if isinstance(value, dict):
        return {k: _short(v, items, chars, depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        shown = [_short(v, items, chars, depth + 1) for v in value[:items]]
        if len(value) > items:
            shown.append(f"[... {len(value) - items} more items of {len(value)} not shown]")
        return shown
    return value


def render(value: Any, room: int) -> str:
    """Compact JSON, keys in order. Lists and texts are cut, with what is missing, until it fits
    in ``room`` characters; the loop cuts what still does not."""
    text = ""
    for items, chars in _CUTS:
        text = json.dumps(
            _short(value, items, chars),
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        if len(text) <= room:
            break
    return text


def own_url(origin: str, value: object) -> str | None:
    """``value`` as an address of the connected instance; None for any other."""
    if not isinstance(value, str) or not value or len(value) > MAX_URL_CHARS:
        return None
    if any(ch <= " " or ch > "~" or ch in "\\<>\"'`" for ch in value):
        return None
    try:
        url = urljoin(origin + "/", value)
        parts, own = urlsplit(url), urlsplit(origin)
        same = (parts.scheme, parts.hostname, parts.port or 443) == (
            own.scheme,
            own.hostname,
            own.port or 443,
        )
    except ValueError:
        return None
    if not same or parts.username is not None or parts.password is not None:
        return None
    return url if len(url) <= MAX_URL_CHARS else None


def incident_url(origin: str, incident_id: object) -> str | None:
    """The page of an incident in Nik, ``/incident/{id}``, for when an answer states no
    ``web_url``. The id of an incident is a UUID; for anything else there is no link."""
    if not isinstance(incident_id, str) or _INCIDENT_ID.fullmatch(incident_id) is None:
        return None
    return f"{origin}/incident/{incident_id}"
