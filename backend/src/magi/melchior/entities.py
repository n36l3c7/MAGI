"""Regex entity extractor.

Pure and dependency-free: ``extract(text)`` finds IPv4/IPv6 addresses, domains, hashes
(MD5, SHA-1, SHA-256, SHA-512), CVE ids, AS numbers and MITRE ATT&CK technique ids.
Values are normalized (lowercase hashes and domains, uppercase CVE, canonical IPs) and
defanged indicators (``hxxp``, ``[.]``, ``(.)``, ``[:]``, ``[at]``) are recognized.
``start`` and ``end`` are offsets into the original text.

``extract_all(text)`` adds URLs, email addresses and file names. These may overlap the
entities above: a URL also yields its domain or IP, an email address its domain. File
names are recognized only with an extension from a short list relevant to security work
(executables, scripts, archives, macro documents, disk images), so ordinary prose and
domains are not taken for file names.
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
TYPE_URL = "url"
TYPE_EMAIL = "email"
TYPE_FILENAME = "filename"
CORE_TYPES = (TYPE_IP, TYPE_DOMAIN, TYPE_HASH, TYPE_CVE, TYPE_ASN, TYPE_MITRE)
EXTRA_TYPES = (TYPE_URL, TYPE_EMAIL, TYPE_FILENAME)
ENTITY_TYPES = CORE_TYPES + EXTRA_TYPES

MAX_ASN = 4_294_967_295
MAX_DOMAIN_LENGTH = 253
MAX_URL_LENGTH = 2048
MAX_EMAIL_LENGTH = 254
MAX_FILENAME_LENGTH = 255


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
    r"|\[://\]|\[:\]|\[@\]|\[at\]",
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
        else:  # "[@]" or "[at]"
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


def _core(clean: str, starts: list[int], ends: list[int]) -> list[Entity]:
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
    return found


def extract(text: str) -> list[Entity]:
    """Entities of the core types (IP, domain, hash, CVE, ASN, MITRE) in ``text``,
    ordered by position, never overlapping. Duplicates are kept."""
    found = _core(*_refang(text))
    found.sort(key=lambda e: (e.start, e.end))
    return found


# --- URLs, email addresses, file names -----------------------------------------------

_URL = re.compile(
    r"(?<![\w.+\-])(?P<scheme>https?|ftps?|sftp)://(?P<rest>[^\s<>\"'`{}|\\^]+)",
    re.IGNORECASE,
)
_URL_TRAILING = ".,;:!?*"
_PORT = re.compile(r"\d{1,5}")
_EMAIL = re.compile(
    r"(?<![\w.+\-/%])"
    r"(?P<local>[A-Za-z0-9_%+\-](?:[A-Za-z0-9._%+\-]{0,62}[A-Za-z0-9_%+\-])?)"
    r"@(?P<host>[A-Za-z0-9](?:[A-Za-z0-9.\-]{0,251}[A-Za-z0-9])?)"
    r"(?![\w\-@]|\.\w)"
)
# Extensions that matter in incident work: executables and libraries, scripts,
# shortcuts and installers, macro-enabled Office files, archives and disk images.
# Plain documents (pdf, docx, txt) are left out on purpose: too common in prose; so is
# ``com``, a TLD.
_FILE_EXTENSIONS = (
    "exe dll sys drv scr cpl ocx pif msi msp "
    "ps1 psm1 bat cmd vbs vbe js jse wsf wsh hta lnk jar "
    "docm dotm xlsm xltm xlsb xlam pptm ppam xll one "
    "zip rar 7z tgz cab ace arj iso img vhd vhdx dmg apk"
).split()
_FILENAME = re.compile(
    r"(?<![\w\-.$~%@])"
    r"(?P<name>[A-Za-z0-9_$~\-]+(?:\.[A-Za-z0-9_$~\-]+)*)"
    rf"\.(?P<ext>{'|'.join(sorted(_FILE_EXTENSIONS, key=len, reverse=True))})"
    r"(?![\w\-$~]|\.\w)",
    re.IGNORECASE,
)
# Well-known JavaScript libraries written like file names in prose ("Node.js").
_JS_LIBRARIES = frozenset(
    "node vue next nuxt react express three d3 chart ember backbone angular p5 "  # noqa: SIM905
    "moment nest deno solid alpine svelte knockout socket.io pdf tf ml5 anime".split()
)


def _host(raw: str) -> str | None:
    """Canonical host of a URL or email address: an IP or a domain, else None. File-like
    two-letter TLDs count here (the host follows ``://`` or ``@``)."""
    host = raw.lower()
    if host.startswith("[") and host.endswith("]"):
        v6 = _valid_ipv6(host[1:-1])
        return f"[{v6[0]}]" if v6 is not None and v6[1] == len(host) - 2 else None
    if (v4 := _valid_ipv4(host)) is not None:
        return v4
    if len(host) > MAX_DOMAIN_LENGTH or host.endswith((".tar.gz", ".tar.bz2", ".tar.xz")):
        return None
    return host if _DOMAIN.fullmatch(host) else None


def _trim_url(rest: str) -> str:
    """Drop sentence punctuation and unbalanced closing brackets at the end."""
    while rest:
        last = rest[-1]
        if last in _URL_TRAILING or (
            (last == ")" and rest.count("(") < rest.count(")"))
            or (last == "]" and rest.count("[") < rest.count("]"))
        ):
            rest = rest[:-1]
            continue
        break
    return rest


def _url_value(scheme: str, rest: str) -> str | None:
    cut = min((i for i in (rest.find(c) for c in "/?#") if i >= 0), default=len(rest))
    authority, tail = rest[:cut], rest[cut:]
    userinfo = ""
    if "@" in authority:
        userinfo, authority = authority.rsplit("@", 1)
        userinfo += "@"
    port = ""
    if authority.startswith("["):
        close = authority.find("]")
        if close < 0:
            return None
        host, port = authority[: close + 1], authority[close + 1 :]
        if port and not port.startswith(":"):
            return None
        port = port[1:]
    elif ":" in authority:
        host, port = authority.rsplit(":", 1)
        if not port:
            return None
    else:
        host = authority
    if port and (not _PORT.fullmatch(port) or not 0 < int(port) <= 65535):
        return None
    canonical = _host(host)
    if canonical is None:
        return None
    value = f"{scheme.lower()}://{userinfo}{canonical}{':' + port if port else ''}{tail}"
    return value if len(value) <= MAX_URL_LENGTH else None


def _extras(clean: str, starts: list[int], ends: list[int]) -> list[Entity]:
    found: list[Entity] = []

    def add(kind: str, value: str, a: int, b: int) -> None:
        found.append(Entity(kind, value, starts[a], ends[b - 1]))

    for m in _URL.finditer(clean):
        rest = _trim_url(m.group("rest"))
        if rest and (value := _url_value(m.group("scheme"), rest)) is not None:
            add(TYPE_URL, value, m.start(), m.start("rest") + len(rest))
    for m in _EMAIL.finditer(clean):
        local, host = m.group("local"), m.group("host")
        if ".." in local or _valid_ipv4(host) is not None:
            continue
        domain = _host(host)
        if domain is not None and len(m.group(0)) <= MAX_EMAIL_LENGTH:
            add(TYPE_EMAIL, f"{local.lower()}@{domain}", m.start(), m.end())
    for m in _FILENAME.finditer(clean):
        name, ext = m.group("name").lower(), m.group("ext").lower()
        if len(m.group(0)) > MAX_FILENAME_LENGTH:
            continue
        if ext == "js" and name in _JS_LIBRARIES:
            continue
        add(TYPE_FILENAME, f"{name}.{ext}", m.start(), m.end())
    return found


def extract_all(text: str) -> list[Entity]:
    """Entities of every type in ``text``, ordered by position. The core types never
    overlap each other (as in ``extract``); URLs, email addresses and file names may
    overlap them and each other. Duplicates are kept."""
    clean, starts, ends = _refang(text)
    found = _core(clean, starts, ends) + _extras(clean, starts, ends)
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
    if entity_type in CORE_TYPES:
        found = extract(candidate)
        if len(found) != 1:
            return None
        entity = found[0]
        if entity.type != entity_type or entity.start != 0 or entity.end != len(candidate):
            return None
        return entity.value
    whole = [
        e
        for e in extract_all(candidate)
        if e.type == entity_type and e.start == 0 and e.end == len(candidate)
    ]
    return whole[0].value if len(whole) == 1 else None
