"""Client address of a request, honouring X-Forwarded-For only from trusted proxies."""

import ipaddress
from collections.abc import Sequence

from starlette.requests import HTTPConnection

from magi.config import get_settings

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


def _parse(raw: str) -> IPAddress | None:
    """A valid address, with IPv4-mapped IPv6 turned into IPv4; ``None`` otherwise.

    Accepts ``[v6]``, ``[v6]:port`` and ``v4:port``; anything else that is not a bare
    address is invalid.
    """
    text = raw.strip()
    if text.startswith("["):
        end = text.find("]")
        if end == -1:
            return None
        rest = text[end + 1 :]
        if rest and not (rest.startswith(":") and rest[1:].isdigit()):
            return None
        text = text[1:end]
    elif text.count(":") == 1:
        host, _, port = text.partition(":")
        if not port.isdigit():
            return None
        text = host
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def _is_trusted(address: IPAddress, trusted: Sequence[IPNetwork]) -> bool:
    return any(address.version == network.version and address in network for network in trusted)


def resolve_client_address(
    peer: str | None, forwarded_for: Sequence[str], trusted: Sequence[IPNetwork]
) -> str | None:
    """The address of the client that made the request.

    ``X-Forwarded-For`` is read only when the connecting peer is a trusted proxy. The
    header is walked from the right, skipping trusted hops; the first untrusted address
    is the client. An entry that is not an address stops the walk: the closest trusted
    hop is returned, never a value the client may have made up.
    """
    if peer is None:
        return None
    peer_address = _parse(peer)
    if peer_address is None or not _is_trusted(peer_address, trusted):
        return peer
    accepted = peer_address
    entries = [part for value in forwarded_for for part in value.split(",")]
    for entry in reversed(entries):
        address = _parse(entry)
        if address is None:
            return str(accepted)[:45]
        if _is_trusted(address, trusted):
            accepted = address
            continue
        return str(address)[:45]
    return str(peer_address)[:45]


def request_address(request: HTTPConnection) -> str | None:
    """``resolve_client_address`` of a request, with the configured trusted proxies."""
    return resolve_client_address(
        request.client.host if request.client else None,
        request.headers.getlist("X-Forwarded-For"),
        get_settings().trusted_proxies,
    )


def limit_subject(address: str | None) -> str:
    """What a per-address limit counts: the /64 of an IPv6 address, which one host has all
    of, and the address itself otherwise."""
    if not address:
        return "unknown"
    parsed = _parse(address)
    if isinstance(parsed, ipaddress.IPv6Address):
        return str(ipaddress.ip_network((int(parsed) >> 64 << 64, 64)))
    return address
