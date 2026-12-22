"""Hybrid search over the knowledge base.

The caller sees shared documents only with ``documents.read_shared``; their own
documents always. Visibility, collection and provider filters run inside the search
queries (``magi.melchior.search``).
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, Field, StringConstraints, computed_field
from sqlalchemy import select

from magi.casper import permissions
from magi.casper.deps import AuthContext, DbSession, api_error, require_any
from magi.casper.schemas import StrictModel
from magi.melchior import chunker, rerank, service
from magi.melchior import search as melchior_search
from magi.melchior.embedding import EmbeddingModelMismatch
from magi.melchior.models import Collection

router = APIRouter(tags=["search"])

Reader = Annotated[
    AuthContext,
    Depends(require_any(permissions.DOCUMENTS_READ_SHARED, permissions.DOCUMENTS_WRITE_OWN)),
]

Query = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class SearchIn(StrictModel):
    query: Query
    collection_ids: Annotated[list[uuid.UUID] | None, Field(max_length=100)] = None
    provider_id: Annotated[str | None, Field(max_length=100)] = None
    exclude_document_ids: Annotated[list[uuid.UUID], Field(max_length=500)] = []
    limit: Annotated[int, Field(ge=1, le=melchior_search.MAX_LIMIT)] = 10
    group_by_document: bool = False


class SearchHitOut(BaseModel):
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    version_id: uuid.UUID
    title: str
    collection_id: uuid.UUID
    collection_name: str
    heading_path: str
    snippet: str
    # Every branch that found the chunk: "exact", "semantic", "entity".
    reasons: list[str]
    scores: dict[str, float]
    score: float
    # Score of the second stage in 0..1, when it ordered the results (``rerank_enabled``);
    # ``score`` keeps the hybrid value.
    rerank_score: float | None
    tlp: str
    doc_type: str
    tags: list[str]
    visibility: str
    matched_chunks: int

    @computed_field  # type: ignore[prop-decorator]
    @property
    def heading_id(self) -> str:
        """The section of the passage, as ``headings`` of the document names it; empty
        above the first heading."""
        return chunker.heading_id(self.heading_path)


class SearchOut(BaseModel):
    items: list[SearchHitOut]


@router.post("/search")
async def search(body: SearchIn, ctx: Reader, db: DbSession) -> SearchOut:
    if body.collection_ids:
        wanted = set(body.collection_ids)
        known = set(
            (await db.execute(select(Collection.id).where(Collection.id.in_(wanted)))).scalars()
        )
        if wanted - known:
            raise api_error(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "collection_not_found",
                "A collection does not exist",
            )
    if body.provider_id is not None:
        try:
            await service.validate_provider_ids(db, [body.provider_id])
        except service.MelchiorError as exc:
            raise api_error(exc.status_code, exc.code, exc.message) from None
    request = melchior_search.SearchRequest(
        query=body.query,
        collection_ids=body.collection_ids,
        provider_id=body.provider_id,
        exclude_document_ids=body.exclude_document_ids,
        limit=rerank.candidates(body.limit),
        group_by_document=body.group_by_document,
    )
    try:
        hits = await melchior_search.search(
            db,
            request,
            user_id=ctx.user.id,
            include_shared=ctx.has(permissions.DOCUMENTS_READ_SHARED),
        )
    except EmbeddingModelMismatch:
        raise api_error(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "embedding_model_mismatch",
            "Search is unavailable: the configured embedding model differs from the "
            "one the index was built with",
        ) from None
    # No connection is held while the second stage works.
    await db.close()
    ranked = await rerank.rerank(body.query, hits, body.limit)
    return SearchOut(
        items=[SearchHitOut.model_validate(h, from_attributes=True) for h in ranked.hits]
    )
