"""Provider adapters. ``register_all`` makes the registry able to build each kind.

Only code in this package and in ``magi.balthasar.dispatch`` may call
``Provider.stream``.
"""

from magi.balthasar.adapters import claude, openai_compatible
from magi.balthasar.registry import ProviderRegistry


def register_all(target: ProviderRegistry) -> None:
    """Register the built-in adapters. Idempotent: a kind that already has a factory
    keeps it, so creating several applications in one process is harmless."""
    for kind, factory, requires_key, requires_base_url, custom_url in (
        (claude.KIND, claude.factory(), True, False, False),
        (openai_compatible.KIND, openai_compatible.factory(), False, True, True),
    ):
        spec = target.kind_spec(kind)
        if spec is None or spec.factory is None:
            target.register_kind(
                kind,
                factory,
                requires_key=requires_key,
                requires_base_url=requires_base_url,
                allows_custom_base_url=custom_url,
            )
