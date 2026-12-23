"""AT Field: collections choose which providers may read their documents.

Retrieval already leaves out material a session's provider may not see. ``check``
is the second barrier, run by ``dispatch`` immediately before a request leaves.
"""

from collections.abc import Sequence

from magi.balthasar.types import ContextItem


class ATFieldViolation(Exception):
    """Context material is not allowed to reach the provider. Never sent."""

    def __init__(
        self,
        provider_id: str,
        collection_ids: Sequence[str],
        attachment_ids: Sequence[str] = (),
    ) -> None:
        super().__init__(f"Provider {provider_id!r} is not allowed for some material")
        self.provider_id = provider_id
        self.collection_ids = tuple(collection_ids)
        self.attachment_ids = tuple(attachment_ids)


def check(provider_id: str, items: Sequence[ContextItem]) -> None:
    """Raise ``ATFieldViolation`` if any item's effective list does not allow
    ``provider_id``. The exception names the collections of the documents and the ids of
    the attachments, never their content."""
    refused = [item for item in items if provider_id not in item.allowed_providers]
    if refused:
        raise ATFieldViolation(
            provider_id,
            sorted({i.collection_id for i in refused if i.attachment_id is None}),
            sorted({i.attachment_id for i in refused if i.attachment_id is not None}),
        )
