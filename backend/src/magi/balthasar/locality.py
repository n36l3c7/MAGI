"""Whether a provider's destination is local, for its TLP locality.

``host_is_local`` is the one place that decides it: migration 0013 uses it to backfill
``providers.locality`` and the provider PATCH uses it to refuse or reset ``local``. It
fails closed: anything it cannot positively recognise is not local.
"""

import ipaddress
import re
from urllib.parse import urlsplit

from magi.balthasar.provider_config import ENV_BASE_URLS
from magi.config import get_settings

# Names container runtimes give the host machine (a model server on the same machine as
# the API container). Exact names only, never suffixes.
HOST_GATEWAY_NAMES = frozenset(
    {"host.docker.internal", "gateway.docker.internal", "host.containers.internal"}
)

# A single DNS label (a Compose service name such as ``ollama``).
_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


def host_is_local(url: str | None) -> bool:
    """True when ``url`` is an http(s) URL whose host is loopback, in a private or
    link-local range, ``localhost`` (or ``*.localhost``), a single-label name, or one of
    ``HOST_GATEWAY_NAMES`` (the same machine seen from a container).
    Anything else, missing, unparsable or with another scheme: False."""
    if not url or not url.strip():
        return False
    try:
        parts = urlsplit(url.strip())
        host = parts.hostname
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not host:
        return False
    name = host.rstrip(".").lower()
    try:
        address = ipaddress.ip_address(name.split("%", 1)[0])
    except ValueError:
        if name == "localhost" or name.endswith(".localhost") or name in HOST_GATEWAY_NAMES:
            return True
        return bool(_LABEL.match(name))
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    if address.is_unspecified or address.is_multicast:
        return False
    if address.is_loopback:
        return True
    if address.is_reserved:
        return False
    return address.is_link_local or address.is_private


def effective_base_url(provider_id: str, stored: str | None) -> str | None:
    """The base URL the application would use: the stored one, else the environment
    default for that provider (``provider_config.ENV_BASE_URLS``)."""
    if stored:
        return stored
    env = ENV_BASE_URLS.get(provider_id)
    value = env(get_settings()) if env is not None else None
    return value.get_secret_value() if value is not None else None
