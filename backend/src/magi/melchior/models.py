"""ORM models for collections, documents, versions, chunks and entities."""

import enum
import uuid
from datetime import datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, TSVECTOR, UUID
from sqlalchemy.orm import Mapped, mapped_column

from magi.db import Base

EMBEDDING_DIMENSIONS = 768


class DocumentKind(enum.StrEnum):
    NATIVE = "native"
    IMPORTED = "imported"


class DocType(enum.StrEnum):
    MANUAL = "manual"
    RUNBOOK = "runbook"
    TECHNOLOGY = "technology"
    INCIDENT_REPORT = "incident_report"
    RESEARCH = "research"
    OTHER = "other"


class Tlp(enum.StrEnum):
    CLEAR = "clear"
    GREEN = "green"
    AMBER = "amber"
    AMBER_STRICT = "amber_strict"
    RED = "red"


class DocumentVisibility(enum.StrEnum):
    PERSONAL = "personal"
    SHARED = "shared"


class IndexStatus(enum.StrEnum):
    PENDING = "pending"
    INDEXING = "indexing"
    READY = "ready"
    ERROR = "error"


class EntityType(enum.StrEnum):
    IP = "ip"
    DOMAIN = "domain"
    HASH = "hash"
    CVE = "cve"
    ASN = "asn"
    MITRE = "mitre"


class OverrideAction(enum.StrEnum):
    ADD = "add"
    REMOVE = "remove"


def _in(column: str, enum_type: type[enum.StrEnum]) -> str:
    return f"{column} IN ({', '.join(repr(m.value) for m in enum_type)})"


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )


def _created_at() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


def _updated_at() -> Mapped[datetime]:
    return mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class Collection(Base):
    """A group of documents. ``allowed_providers`` is the AT Field list."""

    __tablename__ = "collections"

    id: Mapped[uuid.UUID] = _uuid_pk()
    name: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    description: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    allowed_providers: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=text("'{}'::text[]")
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    # Archived: receives no new documents, cannot be chosen for a session and is left
    # out of search and retrieval. Its documents stay readable (lists, citations).
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (
        CheckConstraint(_in("kind", DocumentKind), name="ck_documents_kind"),
        CheckConstraint(_in("doc_type", DocType), name="ck_documents_doc_type"),
        CheckConstraint(_in("tlp", Tlp), name="ck_documents_tlp"),
        CheckConstraint(_in("visibility", DocumentVisibility), name="ck_documents_visibility"),
        CheckConstraint(_in("index_status", IndexStatus), name="ck_documents_index_status"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    collection_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("collections.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    author_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    doc_type: Mapped[str] = mapped_column(
        String(24), nullable=False, server_default=DocType.OTHER.value
    )
    tags: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=text("'{}'::text[]")
    )
    tlp: Mapped[str] = mapped_column(String(16), nullable=False, server_default=Tlp.AMBER.value)
    visibility: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=DocumentVisibility.PERSONAL.value
    )
    # NULL inherits the collection's list; otherwise it can only narrow it.
    allowed_providers: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    current_version_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("document_versions.id", ondelete="SET NULL", use_alter=True, name="fk_current"),
    )
    index_status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=IndexStatus.PENDING.value
    )
    index_error: Mapped[str | None] = mapped_column(Text)
    # Set when the indexer claims the document; doubles as its fencing token.
    index_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Refreshed while indexing runs, so a live job is never taken for a stuck one.
    index_heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    original_path: Mapped[str | None] = mapped_column(Text)
    original_mime: Mapped[str | None] = mapped_column(String(100))
    original_sha256: Mapped[str | None] = mapped_column(String(64))
    original_size: Mapped[int | None] = mapped_column(Integer)
    text_modified: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


class DocumentVersion(Base):
    __tablename__ = "document_versions"
    __table_args__ = (
        UniqueConstraint("document_id", "number", name="uq_document_versions_number"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("documents.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = _created_at()
    note: Mapped[str | None] = mapped_column(Text)


class Chunk(Base):
    """A slice of a document. Kept as long as any version references it."""

    __tablename__ = "chunks"
    __table_args__ = (
        UniqueConstraint("document_id", "content_hash", name="uq_chunks_document_hash"),
        Index(
            "ix_chunks_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
        Index("ix_chunks_tsv", "tsv", postgresql_using="gin"),
        Index(
            "ix_chunks_content_trgm",
            "content",
            postgresql_using="gin",
            postgresql_ops={"content": "gin_trgm_ops"},
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("documents.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    heading_path: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    token_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIMENSIONS))
    # More entities than the per-chunk or per-document cap: some were not stored.
    entities_truncated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false"
    )
    # The ``simple`` configuration keeps IPs, hashes and identifiers intact.
    tsv: Mapped[str] = mapped_column(
        TSVECTOR, Computed("to_tsvector('simple', content)", persisted=True)
    )


class VersionChunk(Base):
    __tablename__ = "version_chunks"

    version_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("document_versions.id", ondelete="CASCADE"),
        primary_key=True,
    )
    ordinal: Mapped[int] = mapped_column(Integer, primary_key=True)
    chunk_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("chunks.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )


class Entity(Base):
    __tablename__ = "entities"
    __table_args__ = (
        UniqueConstraint("type", "value", name="uq_entities_type_value"),
        CheckConstraint(_in("type", EntityType), name="ck_entities_type"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    type: Mapped[str] = mapped_column(String(16), nullable=False)
    value: Mapped[str] = mapped_column(Text, nullable=False)


class ChunkEntity(Base):
    """Regex results for a chunk; rebuilt together with the chunk."""

    __tablename__ = "chunk_entities"

    chunk_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("chunks.id", ondelete="CASCADE"), primary_key=True
    )
    entity_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("entities.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )
    # Occurrences outside the overlap the chunk repeats from its predecessor, so the
    # sum over a version's chunks is the document's count.
    occurrences: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")


class DocumentEntityOverride(Base):
    """Manual correction of a document's entities; survives re-indexing."""

    __tablename__ = "document_entity_overrides"
    __table_args__ = (CheckConstraint(_in("action", OverrideAction), name="ck_overrides_action"),)

    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True
    )
    entity_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("entities.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )
    action: Mapped[str] = mapped_column(String(8), nullable=False)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = _created_at()
