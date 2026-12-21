"""The single exit towards model providers.

``dispatch`` is the only code allowed to call ``Provider.stream``. It runs the AT
Field check immediately before the call and normalizes failures into
``ProviderError`` so nothing provider-specific (payloads, headers, keys) leaks out.
"""

import logging
from collections.abc import AsyncIterator, Sequence

from magi.balthasar import at_field, model_ids
from magi.balthasar.types import ChatRequest, ContextItem, Provider, ProviderError, StreamEvent

log = logging.getLogger(__name__)


async def dispatch(
    provider: Provider,
    provider_id: str,
    request: ChatRequest,
    items: Sequence[ContextItem] = (),
) -> AsyncIterator[StreamEvent]:
    """Stream ``request`` to ``provider`` after the AT Field check.

    Raises ``ATFieldViolation`` before anything is sent, ``ProviderError`` on any
    provider failure. Cancellation propagates and closes the provider stream.
    """
    at_field.check(provider_id, items)
    if not model_ids.is_valid(provider.kind, request.model):
        raise ProviderError("bad_request", "The model id is not acceptable")
    events: AsyncIterator[StreamEvent] | None = None
    try:
        events = provider.stream(request)
        async for event in events:
            yield event
    except ProviderError:
        raise
    except Exception as exc:
        # Only the type: the message of a client library exception may echo a request.
        log.warning("Provider %s stream failed: %s", provider_id, type(exc).__name__)
        raise ProviderError("unknown", "The provider request failed") from None
    finally:
        # Stop the provider promptly on cancellation, client disconnect or error.
        aclose = getattr(events, "aclose", None)
        if aclose is not None:
            await aclose()
