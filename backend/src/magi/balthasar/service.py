"""Checks on the provider and model chosen for a session."""

import logging

import anyio

from magi.balthasar.provider_config import ResolvedProvider
from magi.balthasar.registry import ProviderUnavailable, registry

log = logging.getLogger(__name__)

MODEL_CHECK_TIMEOUT_SECONDS = 5.0


async def check_model(config: ResolvedProvider, model: str) -> None:
    """Raise ``ProviderUnavailable("unknown_model")`` if the provider lists its models
    and ``model`` is not among them. Skipped when the list cannot be obtained."""
    try:
        with anyio.fail_after(MODEL_CHECK_TIMEOUT_SECONDS):
            models = await registry.list_models(config)
    except Exception as exc:
        log.info("Model list of %s unavailable (%s); not checked", config.id, type(exc).__name__)
        return
    if model not in {m.id for m in models}:
        raise ProviderUnavailable("unknown_model", "The provider does not offer this model")
