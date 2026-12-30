"""The only way MAGI talks to a connected instance of Nik.

Where a request goes is decided by the administrator, who sets the origin, and by the API
description, which gives method and path. What a model writes ends up only inside a path segment,
the query string, the JSON body or ``If-Match``, and is checked for each:

- only HTTPS, to the configured scheme, host and port, under ``/api/``; no proxy from the
  environment; redirects are not followed. Private addresses are fine: the instance usually has
  one, and only an administrator chooses it.
- TLS is verified against the certificate authorities of the system, or against the one
  certificate an administrator accepted. That comparison is part of the handshake: with any other
  certificate the connection ends before the key, or anything else, is sent.
- answers are read up to a size, text only. A file (a sample, a capture, a report to download) is
  not read at all: only its type and size are told.
- the API key is in one header and nowhere else. What comes back is searched for it, and errors
  are codes: neither the text of an exception nor an address is in them.
"""

import asyncio
import hashlib
import re
import ssl
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Final
from urllib.parse import quote, unquote, urlsplit

import httpx2
from cryptography import x509
from pydantic import SecretStr

from magi import __version__

API_PREFIX: Final = "/api/"
USER_AGENT: Final = f"MAGI/{__version__}"
CONNECT_SECONDS: Final = 10.0
READ_SECONDS: Final = 60.0
MAX_BODY_BYTES: Final = 4 * 1024 * 1024
MAX_ATTEMPTS: Final = 3
MAX_ETAG_CHARS: Final = 200
MAX_HEADER_BYTES: Final = 256
REMOVED: Final = "[removed]"

_HOST = re.compile(r"[a-z0-9](?:[a-z0-9.\-]*[a-z0-9])?|\[[0-9a-f:.]+\]")
_FINGERPRINT = re.compile(r"[0-9a-f]{64}")
_ETAG = re.compile(r'(?:W/)?"[\x21\x23-\x7e]*"|[\x21\x23-\x7e]+')
_ENCODED = re.compile(r"%(?:2f|5c|2e|00)", re.IGNORECASE)
_TEXT = re.compile(
    r"text/(?!event-stream)[a-z0-9.+\-]+|application/(?:[a-z0-9.\-]+\+)?(?:json|xml|yaml|x-yaml)"
    r"|application/(?:x-ndjson|problem\+json)"
)


class ClientError(Exception):
    """A request that failed. ``code`` is ours and safe to show. ``sent``: it may have reached
    the instance, so whether it had an effect is not known."""

    def __init__(self, code: str, *, sent: bool = False) -> None:
        super().__init__(code)
        self.code = code
        self.sent = sent


class BadArgument(ValueError):
    """An argument that may not go where it should. The message is for the model."""


# --- the address -----------------------------------------------------------------------


def origin_of(url: str) -> str:
    """``https://host[:port]`` of what an administrator typed. ``ValueError`` otherwise."""
    if any(ch <= " " or ch == "\\" or ch > "~" for ch in url.strip()):
        raise ValueError("the address holds characters that are not allowed")
    parts = urlsplit(url.strip())
    if parts.scheme.lower() != "https":
        raise ValueError("the address must start with https://")
    if parts.username is not None or parts.password is not None:
        raise ValueError("the address must not hold credentials")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ValueError("the address must be an origin, without a path")
    host = (parts.netloc.rpartition(":")[0] if parts.port is not None else parts.netloc).lower()
    if _HOST.fullmatch(host) is None or ".." in host:
        raise ValueError("the host is not valid")
    port = "" if parts.port in (None, 443) else f":{parts.port}"
    return f"https://{host}{port}"


def host_port(origin: str) -> tuple[str, int]:
    parts = urlsplit(origin)
    return parts.hostname or "", parts.port or 443


def path_segment(name: str, value: Any) -> str:
    """``value`` as one segment of a path. Refused when a server could read more than one
    segment in it, or none."""
    text = plain(value)
    if text in ("", ".", ".."):
        raise BadArgument(f"{name}: this value cannot be part of an address")
    if any(ch in "/\\" or ch < " " or ch == "\x7f" for ch in text) or _ENCODED.search(text):
        raise BadArgument(f"{name}: slashes, control and encoded characters are not accepted")
    return quote(text, safe="")


def plain(value: Any) -> str:
    """A scalar as it is written in an address."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def check_path(path: str) -> str:
    """The last look at a path before it is sent. ``ClientError`` if it leaves the API."""
    decoded = unquote(path)
    if (
        not path.startswith(API_PREFIX)
        or any(ch in "?#\\" or ch <= " " or ch > "~" for ch in path)
        or any(part in ("", ".", "..") for part in decoded.split("/")[1:-1])
        or decoded.split("/")[-1] in (".", "..")
    ):
        raise ClientError("path_not_allowed")
    return path


def if_match(value: str) -> str:
    if len(value) > MAX_ETAG_CHARS or _ETAG.fullmatch(value) is None:
        raise BadArgument("if_match: not a valid entity tag")
    return value


def header_text(value: str) -> str:
    """A name as the value of an ``X-MAGI-*`` header, which the other side percent-decodes as
    UTF-8. Printable ASCII goes as it is; ``%``, control characters, anything that is not ASCII
    and a space at either end (a header cannot begin or end with one) are written as the
    ``%XX`` of their UTF-8 bytes. At most ``MAX_HEADER_BYTES``: what does not fit is left out, a
    whole character at a time."""
    pieces: list[str] = []
    size = 0
    for at, ch in enumerate(value):
        edge = ch == " " and at in (0, len(value) - 1)
        if " " <= ch <= "~" and ch != "%" and not edge:
            piece = ch
        else:
            piece = "".join(f"%{byte:02X}" for byte in ch.encode("utf-8", "replace"))
        size += len(piece)
        if size > MAX_HEADER_BYTES:
            break
        pieces.append(piece)
    # A cut can leave a space at the end.
    return "".join(pieces).rstrip(" ")


# --- trust -----------------------------------------------------------------------------


def _pinned(fingerprint: str) -> type[ssl.SSLObject]:
    class Pinned(ssl.SSLObject):
        def do_handshake(self) -> None:
            super().do_handshake()
            certificate = self.getpeercert(binary_form=True)
            if certificate is None or hashlib.sha256(certificate).hexdigest() != fingerprint:
                raise ssl.SSLCertVerificationError("the certificate is not the accepted one")

    return Pinned


def tls_context(fingerprint: str | None) -> ssl.SSLContext:
    """Trust the authorities of the system, or only the certificate with this SHA-256."""
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    if fingerprint is not None:
        if _FINGERPRINT.fullmatch(fingerprint) is None:
            raise ClientError("tls_pin_mismatch")
        # The certificate itself is what is trusted, compared before the handshake is over.
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        context.sslobject_class = _pinned(fingerprint)
    return context


@dataclass(frozen=True, slots=True)
class Certificate:
    fingerprint: str
    subject: str
    issuer: str
    not_before: datetime
    not_after: datetime
    # Names it was issued for.
    names: tuple[str, ...]
    # The authorities of the system vouch for it, for this host.
    trusted: bool


async def _handshake(origin: str, context: ssl.SSLContext) -> bytes:
    """The certificate the host presents. Nothing is sent after the handshake."""
    host, port = host_port(origin)
    async with asyncio.timeout(CONNECT_SECONDS):
        _, writer = await asyncio.open_connection(host, port, ssl=context, server_hostname=host)
        try:
            tls = writer.get_extra_info("ssl_object")
            return bytes(tls.getpeercert(binary_form=True) or b"")
        finally:
            writer.transport.abort()


async def probe(origin: str) -> Certificate:
    """Look at the certificate of ``origin``, for a person to decide on. The connection is not
    verified, which is why nothing is sent on it."""
    unverified = ssl.create_default_context()
    unverified.check_hostname = False
    unverified.verify_mode = ssl.CERT_NONE
    try:
        found = await _handshake(origin, unverified)
        certificate = x509.load_der_x509_certificate(found)
    except ssl.SSLError:
        raise ClientError("tls_failed") from None
    except TimeoutError:
        raise ClientError("timeout") from None
    except (OSError, ValueError):
        raise ClientError("unreachable") from None
    try:
        await _handshake(origin, tls_context(None))
        trusted = True
    except (OSError, TimeoutError):  # ``ssl.SSLError`` is one
        trusted = False
    try:
        names = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName)
        shown = [str(n.value) for n in names.value]
    except (x509.ExtensionNotFound, ValueError):
        shown = []
    return Certificate(
        fingerprint=hashlib.sha256(found).hexdigest(),
        subject=certificate.subject.rfc4514_string()[:300],
        issuer=certificate.issuer.rfc4514_string()[:300],
        not_before=certificate.not_valid_before_utc,
        not_after=certificate.not_valid_after_utc,
        names=tuple(n[:200] for n in shown[:20]),
        trusted=trusted,
    )


# --- requests --------------------------------------------------------------------------

# Tests put a transport in the place of the network; the context is the one that would be used.
TransportFactory = Callable[[ssl.SSLContext], httpx2.AsyncBaseTransport]


def _network(context: ssl.SSLContext) -> httpx2.AsyncBaseTransport:
    return httpx2.AsyncHTTPTransport(verify=context, trust_env=False)


transport_factory: TransportFactory = _network


@dataclass(frozen=True, slots=True)
class Connection:
    """What is needed to reach an instance."""

    origin: str
    api_key: SecretStr = field(repr=False)
    # None: the authorities of the system.
    fingerprint: str | None = None


@dataclass(frozen=True, slots=True)
class Answer:
    status: int
    # Empty for a file, and for an answer that could not be read.
    text: str
    content_type: str
    # Bytes, where the instance says so.
    size: int | None = None
    # Not text, or sent as a file to save: it was not read.
    is_file: bool = False
    # There was more of it than MAGI reads.
    truncated: bool = False
    # It was cut off while it was read.
    lost: bool = False
    etag: str | None = None
    total: str | None = None

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300


def _retry_after(value: str | None) -> float | None:
    if not value:
        return None
    if value.strip().isdigit():
        return float(value)
    try:
        moment = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return max(0.0, (moment - datetime.now(UTC)).total_seconds())


def _written(secret: str) -> re.Pattern[str]:
    """``secret`` in any way an answer can quote it: as it is, or with some of its characters
    escaped as in JSON or in an address."""
    return re.compile(
        "".join(rf"(?:\\?{re.escape(ch)}|(?i:%{ord(ch):02x}|\\u{ord(ch):04x}))" for ch in secret)
    )


def _shown(value: str | None, secret: re.Pattern[str], limit: int = 200) -> str | None:
    """A header as a short line of printable ASCII, without the key."""
    if not value:
        return None
    text = "".join(ch for ch in value if " " <= ch <= "~")
    return secret.sub(REMOVED, text)[:limit] or None


async def request(
    connection: Connection,
    method: str,
    path: str,
    *,
    seconds: float,
    query: Sequence[tuple[str, str]] = (),
    body: Any = None,
    has_body: bool = False,
    headers: Mapping[str, str] | None = None,
    max_bytes: int = MAX_BODY_BYTES,
) -> Answer:
    """One request, repeated only when the instance says that it did nothing yet and when to come
    back (429, or 503 for what reads), within ``seconds`` in all. ``ClientError`` when there is
    no answer."""
    deadline = time.monotonic() + seconds
    url = connection.origin + check_path(path)
    secret = connection.api_key.get_secret_value()
    sent = {
        **(headers or {}),
        "User-Agent": USER_AGENT,
        "Accept": "application/json, text/*;q=0.8",
        # Compressed answers could grow past the size that is checked.
        "Accept-Encoding": "identity",
        "X-API-Key": secret,
    }
    repeatable = method in ("GET", "HEAD")
    context = tls_context(connection.fingerprint)
    async with httpx2.AsyncClient(
        transport=transport_factory(context),
        follow_redirects=False,
        trust_env=False,
        timeout=httpx2.Timeout(READ_SECONDS, connect=CONNECT_SECONDS),
    ) as client:
        for attempt in range(1, MAX_ATTEMPTS + 1):
            answer, wait = await _once(
                client, method, url, query, body, has_body, sent, max_bytes, secret, deadline
            )
            again = answer.status == 429 or (answer.status == 503 and repeatable)
            left = deadline - time.monotonic()
            if not again or wait is None or attempt == MAX_ATTEMPTS or wait + 1 >= left:
                return answer
            await asyncio.sleep(wait)
    raise ClientError("unreachable")  # pragma: no cover - the loop returns


async def _once(
    client: httpx2.AsyncClient,
    method: str,
    url: str,
    query: Sequence[tuple[str, str]],
    body: Any,
    has_body: bool,
    headers: Mapping[str, str],
    max_bytes: int,
    secret: str,
    deadline: float,
) -> tuple[Answer, float | None]:
    params: Any = list(query) or None
    prepared = client.build_request(
        method, url, params=params, headers=headers, **({"json": body} if has_body else {})
    )
    try:
        async with asyncio.timeout(max(0.1, deadline - time.monotonic())):
            response = await client.send(prepared, stream=True)
    except (httpx2.ConnectTimeout, httpx2.PoolTimeout):
        raise ClientError("timeout") from None
    except httpx2.ConnectError as exc:
        raise ClientError(_connect_code(exc)) from None
    except (httpx2.TimeoutException, TimeoutError):
        raise ClientError("timeout", sent=True) from None
    except (httpx2.HTTPError, OSError):
        raise ClientError("connection_lost", sent=True) from None
    try:
        return (
            await _read(response, max_bytes, secret, deadline),
            _retry_after(response.headers.get("Retry-After")),
        )
    finally:
        await response.aclose()


def _connect_code(exc: BaseException) -> str:
    """Why there is no connection: whether the certificate was the reason."""
    seen: BaseException | None = exc
    while seen is not None:
        if isinstance(seen, ssl.SSLCertVerificationError):
            return "tls_untrusted"
        if isinstance(seen, ssl.SSLError):
            return "tls_failed"
        seen = seen.__cause__ or seen.__context__
    return "unreachable"


async def _read(response: httpx2.Response, max_bytes: int, secret: str, deadline: float) -> Answer:
    kind = response.headers.get("Content-Type", "").partition(";")[0].strip().lower()
    length = response.headers.get("Content-Length", "")
    size = int(length) if length.isdigit() and len(length) < 19 else None
    attached = (
        response.headers.get("Content-Disposition", "").strip().lower().startswith("attachment")
    )
    encoded = response.headers.get("Content-Encoding", "identity").strip().lower() != "identity"
    has_none = response.status_code == 204 or size == 0
    key = _written(secret)
    base = Answer(
        status=response.status_code,
        text="",
        content_type=_shown(kind, key, 100) or "",
        size=size,
        etag=_shown(response.headers.get("ETag"), key),
        total=_shown(response.headers.get("X-Total-Count"), key, 20),
    )
    if has_none:
        return base
    if attached or encoded or _TEXT.fullmatch(kind) is None:
        return replace(base, is_file=True)
    parts: list[bytes] = []
    held, truncated, lost = 0, False, False
    try:
        async with asyncio.timeout(max(0.1, deadline - time.monotonic())):
            async for chunk in response.aiter_raw():
                parts.append(chunk[: max_bytes - held])
                held += len(parts[-1])
                if len(parts[-1]) < len(chunk):
                    truncated = True
                    break
    except (httpx2.HTTPError, TimeoutError, OSError):
        lost = True
    text = key.sub(REMOVED, b"".join(parts).decode("utf-8", "replace"))
    return replace(base, text=text, truncated=truncated, lost=lost)
