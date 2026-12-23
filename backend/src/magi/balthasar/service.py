"""Checks on the provider and model chosen for a session."""

import logging

import anyio

from magi.balthasar import catalog, model_ids
from magi.balthasar.provider_config import ResolvedProvider
from magi.balthasar.registry import ProviderUnavailable, registry

log = logging.getLogger(__name__)

MODEL_CHECK_TIMEOUT_SECONDS = 5.0


async def check_model(config: ResolvedProvider, model: str) -> None:
    """Raise ``ProviderUnavailable`` unless ``model`` is acceptable for the provider.

    The id must match the kind's pattern (``invalid_model``). If the provider lists its
    models, the id must be among them (``unknown_model``). When the list cannot be
    obtained the check is skipped, except for kinds whose model id is part of the
    request URL: those fail closed (``provider_unavailable``).
    """
    if not model_ids.is_valid(config.kind, model):
        raise ProviderUnavailable("invalid_model", "The model id is not acceptable")
    if await catalog.is_manual(config.id, model):
        return
    try:
        with anyio.fail_after(MODEL_CHECK_TIMEOUT_SECONDS):
            models = await registry.list_models(config)
    except Exception as exc:
        log.info("Model list of %s unavailable (%s)", config.id, type(exc).__name__)
        if config.kind in model_ids.FAIL_CLOSED_KINDS:
            raise ProviderUnavailable(
                "provider_unavailable", "The provider's models cannot be listed right now"
            ) from None
        return
    if model not in {m.id for m in models}:
        raise ProviderUnavailable("unknown_model", "The provider does not offer this model")
