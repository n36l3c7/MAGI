"""Regex entity extractor.

Pure and dependency-free: ``extract(text)`` finds IPv4/IPv6 addresses, domains, hashes
(MD5, SHA-1, SHA-256, SHA-512), CVE ids, AS numbers and MITRE ATT&CK technique ids.
Values are normalized (lowercase hashes and domains, uppercase CVE, canonical IPs) and
defanged indicators (``hxxp``, ``[.]``, ``(.)``, ``[:]``) are recognized. ``start`` and
``end`` are offsets into the original text.
"""

import bisect
import ipaddress
import re
from dataclasses import dataclass

TYPE_IP = "ip"
TYPE_DOMAIN = "domain"
TYPE_HASH = "hash"
TYPE_CVE = "cve"
TYPE_ASN = "asn"
TYPE_MITRE = "mitre"
ENTITY_TYPES = (TYPE_IP, TYPE_DOMAIN, TYPE_HASH, TYPE_CVE, TYPE_ASN, TYPE_MITRE)

MAX_ASN = 4_294_967_295
MAX_DOMAIN_LENGTH = 253


@dataclass(frozen=True, slots=True)
class Entity:
    type: str
    value: str
    start: int
    end: int


# --- refanging -----------------------------------------------------------------------

_DEFANG = re.compile(
    r"hxxp(?P<s>s?)(?=://|\[://\]|\[:\])"
    r"|\[\.\]|\(\.\)|\{\.\}|\[dot\]|\(dot\)"
    r"|\[://\]|\[:\]|\[@\]",
    re.IGNORECASE,
)


def _refang(text: str) -> tuple[str, list[int], list[int]]:
    """The text with defanging undone, plus per-character original start/end offsets."""
    out: list[str] = []
    starts: list[int] = []
    ends: list[int] = []
    pos = 0

    def copy(upto: int) -> None:
        for i in range(pos, upto):
            out.append(text[i])
            starts.append(i)
            ends.append(i + 1)

    for m in _DEFANG.finditer(text):
        copy(m.start())
        piece = m.group(0).lower()
        if piece.startswith("hxxp"):
            replacement = "http" + (m.group("s") or "").lower()
        elif piece in ("[.]", "(.)", "{.}", "[dot]", "(dot)"):
            replacement = "."
        elif piece == "[://]":
            replacement = "://"
        elif piece == "[:]":
            replacement = ":"
        else:
            replacement = "@"
        for ch in replacement:
            out.append(ch)
            starts.append(m.start())
            ends.append(m.end())
        pos = m.end()
    copy(len(text))
    return "".join(out), starts, ends


def refang(text: str) -> str:
    """``text`` with defanged indicators restored (``evil[.]com`` -> ``evil.com``)."""
    return _refang(text)[0]


# --- patterns ------------------------------------------------------------------------

_CVE = re.compile(r"(?<![\w-])CVE-(\d{4})-(\d{4,7})(?![\w-])", re.IGNORECASE)
_MITRE = re.compile(r"(?<![\w.\-])T(\d{4})(?:\.(\d{3}))?(?!\w|\.\d|-)")
_ASN = re.compile(r"(?<![\w])AS(?:N)?(\d{1,10})(?!\w)")
_HASH = re.compile(
    r"(?<!\w)(?:[0-9a-fA-F]{128}|[0-9a-fA-F]{64}|[0-9a-fA-F]{40}|[0-9a-fA-F]{32})(?!\w)"
)
_IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?!\w|\.\d)")
_IPV6 = re.compile(
    r"(?<![\w:.])(?=[0-9A-Fa-f:]*:)[0-9A-Fa-f:]{2,}"
    r"(?:(?<=:)\d{1,3}(?:\.\d{1,3}){3})?(?![\w.])"
)

# Generic TLDs that are plausible in security text. Any two-letter TLD is accepted too.
_TLDS = (
    "com net org edu gov mil int info biz pro app dev xyz online site tech cloud top club "
    "shop store live news blog link click work space website today world email download "
    "security systems network group agency digital solutions services support zone host "
    "icu vip cyou bond sbs rest ltd inc win bid loan review trade party stream mobi asia "
    "tel travel jobs cat aero coop museum onion "
    # Internal names: Active Directory and home networks.
    "local lan internal corp home intranet"
).split()
# Two-letter ccTLDs that are also very common file extensions: ``main.py``, ``setup.sh``.
# They count as domains only after ``://`` or ``@``, or with at least three labels.
_FILE_LIKE_CCTLDS = frozenset(
    "py js sh md rs pl rb cc ts pm ps cs jl hh ml pp".split()  # noqa: SIM905
)
_TLD_ALTERNATION = "|".join(sorted(_TLDS, key=len, reverse=True))
_DOMAIN = re.compile(
    r"(?<![\w\-.])(?:[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?\.)+"
    rf"(?P<tld>{_TLD_ALTERNATION}|[A-Za-z]{{2}})(?![\w\-]|\.\w)",
    re.IGNORECASE,
)

_PRIORITY = (TYPE_CVE, TYPE_MITRE, TYPE_HASH, "ipv6", "ipv4", TYPE_ASN, TYPE_DOMAIN)


def _valid_ipv4(raw: str) -> str | None:
    parts = raw.split(".")
    if len(parts) != 4:
        return None
    for p in parts:
        if not p.isdigit() or int(p) > 255 or (len(p) > 1 and p.startswith("0")):
            return None
    return str(ipaddress.IPv4Address(raw))


def _valid_ipv6(raw: str) -> tuple[str, int] | None:
    """Canonical address and how many characters of ``raw`` it uses."""
    if raw.count(":") < 2:
        return None
    candidates = [raw]
    if raw.endswith(":") and not raw.endswith("::"):
        candidates.append(raw[:-1])  # a sentence colon: "see 2001:db8::1: next"
    for candidate in candidates:
        try:
            return str(ipaddress.IPv6Address(candidate)), len(candidate)
        except ValueError:
            continue
    return None


def _hash_ok(raw: str) -> bool:
    return any(c.isdigit() for c in raw) and any(c in "abcdefABCDEF" for c in raw)


def _domain_ok(clean: str, match: re.Match[str]) -> bool:
    value = match.group(0)
    if len(value) > MAX_DOMAIN_LENGTH:
        return False
    if value.lower().endswith((".tar.gz", ".tar.bz2", ".tar.xz")):
        return False
    tld = match.group("tld").lower()
    if len(tld) == 2 and tld in _FILE_LIKE_CCTLDS:
        before = clean[max(0, match.start() - 3) : match.start()]
        return value.count(".") >= 2 or before.endswith("://") or before.endswith("@")
    return True


def extract(text: str) -> list[Entity]:
    """All entities in ``text``, ordered by position. Duplicates are kept."""
    clean, starts, ends = _refang(text)
    # Claimed spans, disjoint and sorted: overlap checks are a binary search.
    taken_starts: list[int] = []
    taken_ends: list[int] = []
    found: list[Entity] = []

    def overlaps(a: int, b: int) -> bool:
        i = bisect.bisect_left(taken_starts, b)  # spans starting before b end at i - 1
        return i > 0 and taken_ends[i - 1] > a

    def add(kind: str, value: str, a: int, b: int) -> None:
        if overlaps(a, b):
            return
        i = bisect.bisect_left(taken_starts, a)
        taken_starts.insert(i, a)
        taken_ends.insert(i, b)
        found.append(Entity(kind, value, starts[a], ends[b - 1]))

    for step in _PRIORITY:
        if step == TYPE_CVE:
            for m in _CVE.finditer(clean):
                add(TYPE_CVE, f"CVE-{m.group(1)}-{m.group(2)}", m.start(), m.end())
        elif step == TYPE_MITRE:
            for m in _MITRE.finditer(clean):
                value = f"T{m.group(1)}" + (f".{m.group(2)}" if m.group(2) else "")
                add(TYPE_MITRE, value, m.start(), m.end())
        elif step == TYPE_HASH:
            for m in _HASH.finditer(clean):
                if _hash_ok(m.group(0)):
                    add(TYPE_HASH, m.group(0).lower(), m.start(), m.end())
        elif step == "ipv6":
            for m in _IPV6.finditer(clean):
                v6 = _valid_ipv6(m.group(0))
                if v6 is not None:
                    add(TYPE_IP, v6[0], m.start(), m.start() + v6[1])
        elif step == "ipv4":
            for m in _IPV4.finditer(clean):
                v4 = _valid_ipv4(m.group(0))
                if v4 is not None:
                    add(TYPE_IP, v4, m.start(), m.end())
        elif step == TYPE_ASN:
            for m in _ASN.finditer(clean):
                if 0 < int(m.group(1)) <= MAX_ASN:
                    add(TYPE_ASN, f"AS{int(m.group(1))}", m.start(), m.end())
        else:
            for m in _DOMAIN.finditer(clean):
                if _domain_ok(clean, m):
                    add(TYPE_DOMAIN, m.group(0).lower(), m.start(), m.end())

    found.sort(key=lambda e: (e.start, e.end))
    return found


def unique(entities: list[Entity]) -> list[tuple[str, str]]:
    """Distinct ``(type, value)`` pairs in order of first appearance."""
    seen: dict[tuple[str, str], None] = {}
    for e in entities:
        seen.setdefault((e.type, e.value), None)
    return list(seen)


def normalize(entity_type: str, raw: str) -> str | None:
    """The normalized value if ``raw`` is exactly one entity of ``entity_type``, else None."""
    candidate = raw.strip()
    if not candidate or entity_type not in ENTITY_TYPES:
        return None
    found = extract(candidate)
    if len(found) != 1:
        return None
    entity = found[0]
    if entity.type != entity_type or entity.start != 0 or entity.end != len(candidate):
        return None
    return entity.value
