"""ORM models for collections, documents, versions, chunks and entities."""

import enum
import uuid
from datetime import date, datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR, UUID
from sqlalchemy.engine.default import DefaultExecutionContext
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


class TextSource(enum.StrEnum):
    """Where the searchable text of a document comes from."""

    NATIVE = "native"  # written in MAGI
    EXTRACTED = "extracted"  # the text layer of an imported file
    OCR = "ocr"  # every page read by OCR
    MIXED = "mixed"  # some pages from the text layer, some by OCR
    STRUCTURED = "structured"  # rendered from a structured file (STIX, MISP, IOC list)


class ImportFormat(enum.StrEnum):
    STIX = "stix"
    MISP = "misp"
    IOC_LIST = "ioc_list"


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
    URL = "url"
    EMAIL = "email"
    FILENAME = "filename"


class OverrideAction(enum.StrEnum):
    ADD = "add"
    REMOVE = "remove"


class OverrideOrigin(enum.StrEnum):
    """Who decided the current action of a correction."""

    MANUAL = "manual"  # a person, through the API
    IMPORT = "import"  # the structured fields of an imported file


class FileRemoval(Base):
    """An original file to remove, unless a document still uses it: written in the
    transaction that deletes its document, so the removal is never forgotten
    (``magi.melchior.storage.run_removals``)."""

    __tablename__ = "file_removals"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    path: Mapped[str] = mapped_column(String(200), nullable=False)
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ShareRequestStatus(enum.StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    WITHDRAWN = "withdrawn"


def _in(column: str, enum_type: type[enum.StrEnum]) -> str:
    return f"{column} IN ({', '.join(repr(m.value) for m in enum_type)})"


def _default_text_source(context: DefaultExecutionContext) -> str:
    params: dict[str, Any] = context.get_current_parameters()  # type: ignore[no-untyped-call]
    kind = params.get("kind")
    return (
        TextSource.EXTRACTED.value
        if kind == DocumentKind.IMPORTED.value
        else TextSource.NATIVE.value
    )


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
    # How often its documents are to be reviewed. NULL: no schedule.
    review_interval_days: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


class Folder(Base):
    """A place in the tree of a collection (``magi.melchior.folders``). It gives no right and
    takes none: who reads a document, and which provider, is up to the document and its
    collection. The keys carry the collection too, so neither a folder nor a document can end
    up inside another collection's tree."""

    __tablename__ = "folders"
    __table_args__ = (
        UniqueConstraint("id", "collection_id", name="uq_folders_id_collection"),
        ForeignKeyConstraint(
            ["parent_id", "collection_id"],
            ["folders.id", "folders.collection_id"],
            name="fk_folders_parent",
        ),
        CheckConstraint("parent_id <> id", name="ck_folders_not_own_parent"),
        CheckConstraint("btrim(name) <> ''", name="ck_folders_name"),
        # Two top folders (no parent) with the same name clash like any other siblings.
        Index(
            "uq_folders_sibling_name",
            "collection_id",
            "parent_id",
            func.lower(text("name")),
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
        Index("ix_folders_parent_id", "parent_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    collection_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("collections.id", ondelete="CASCADE"), nullable=False
    )
    # NULL: at the top of the collection.
    parent_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (
        # No ``ON DELETE``: deleting a folder first moves what it holds to its parent.
        ForeignKeyConstraint(
            ["folder_id", "collection_id"],
            ["folders.id", "folders.collection_id"],
            name="fk_documents_folder",
        ),
        Index("ix_documents_folder_id", "folder_id"),
        CheckConstraint(_in("kind", DocumentKind), name="ck_documents_kind"),
        CheckConstraint(_in("doc_type", DocType), name="ck_documents_doc_type"),
        CheckConstraint(_in("tlp", Tlp), name="ck_documents_tlp"),
        CheckConstraint(_in("visibility", DocumentVisibility), name="ck_documents_visibility"),
        CheckConstraint(_in("index_status", IndexStatus), name="ck_documents_index_status"),
        CheckConstraint(_in("text_source", TextSource), name="ck_documents_text_source"),
        CheckConstraint(_in("import_format", ImportFormat), name="ck_documents_import_format"),
        Index(
            "ix_documents_review_by", "review_by", postgresql_where=text("review_by IS NOT NULL")
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    collection_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("collections.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    # Always one of ``collection_id``; NULL: at the top. Kept while the document is in the
    # trash.
    folder_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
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
        index=True,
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
    # ``native`` for native documents, ``extracted`` for imported ones unless the import
    # used OCR or a structured format.
    text_source: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=_default_text_source,
        server_default=TextSource.NATIVE.value,
    )
    # Structured imports only: the detected format.
    import_format: Mapped[str | None] = mapped_column(String(16))
    # Review schedule: metadata only, never a new version or a new index.
    review_by: Mapped[date | None] = mapped_column(Date)
    # Who is told about it; NULL: the author.
    review_owner_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    last_reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_reviewed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    # The ``review_by`` each notice was sent for: another date sends them again.
    review_soon_notified_for: Mapped[date | None] = mapped_column(Date)
    review_due_notified_for: Mapped[date | None] = mapped_column(Date)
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
    # OCR summary of an imported PDF: ``{"pages", "ocr_pages", "mean_confidence",
    # "page_confidence": {page: confidence}}``. NULL when no page went through OCR.
    ocr: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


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
        # Entity search by substring.
        Index(
            "ix_entities_value_trgm",
            "value",
            postgresql_using="gin",
            postgresql_ops={"value": "gin_trgm_ops"},
        ),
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
    """Correction of a document's entities; survives re-indexing.

    ``origin`` says who decided the current ``action`` (a person or the import) and never
    depends on ``created_by`` (which a removed user leaves NULL). ``imported`` records
    that the import supplied the entity: when a person's correction on it is cleared,
    the import's ``add`` comes back instead of the row disappearing."""

    __tablename__ = "document_entity_overrides"
    __table_args__ = (
        CheckConstraint(_in("action", OverrideAction), name="ck_overrides_action"),
        CheckConstraint(_in("origin", OverrideOrigin), name="ck_overrides_origin"),
    )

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
    origin: Mapped[str] = mapped_column(
        String(8), nullable=False, server_default=OverrideOrigin.MANUAL.value
    )
    imported: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = _created_at()


class DocumentComment(Base):
    """A comment on a document, or a reply to one (one level). It is read by whoever may
    read the document now, and by nobody else (its author included), except that a private
    one is only ever read by the author of the document: every query joins ``Document``
    with ``access.comment_open_to``. Untrusted text, never sent to a model, never
    indexed."""

    __tablename__ = "document_comments"

    id: Mapped[uuid.UUID] = _uuid_pk()
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("documents.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # The version the comment was written on.
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("document_comments.id", ondelete="CASCADE"), index=True
    )
    author_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    body: Mapped[str] = mapped_column(Text, nullable=False)
    # ``{"quote", "prefix", "suffix"}``: the passage it is about.
    anchor: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # A private note: written while the document was personal, or in the thread of such a
    # one. Never changes, whatever becomes of the document. No default: a writer that
    # forgets it fails.
    written_while_personal: Mapped[bool] = mapped_column(Boolean, nullable=False)
    # Users chosen by the author who could read the comment when it was saved.
    mentions: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID(as_uuid=True)), nullable=False, server_default=text("'{}'::uuid[]")
    )
    created_at: Mapped[datetime] = _created_at()
    edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ShareRequest(Base):
    """An author's request to make a personal document shared, at one version. Who may read
    it: ``access.share_request_open_to``. At most one pending per document.

    The metadata is a copy taken when it was asked: a reviewer sees that, never what the
    document became later, and approves only while the two are equal."""

    __tablename__ = "share_requests"
    __table_args__ = (
        CheckConstraint(_in("status", ShareRequestStatus), name="ck_share_requests_status"),
        Index(
            "uq_share_requests_one_pending",
            "document_id",
            unique=True,
            postgresql_where=text("status = 'pending'"),
        ),
        Index("ix_share_requests_status_created", "status", "created_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("documents.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    doc_type: Mapped[str] = mapped_column(String(24), nullable=False)
    tags: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    tlp: Mapped[str] = mapped_column(String(16), nullable=False)
    # A copy, not a reference: it does not keep the collection from being deleted.
    collection_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    collection_name: Mapped[str] = mapped_column(String(100), nullable=False)
    allowed_providers: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    requested_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    note: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=ShareRequestStatus.PENDING.value
    )
    decided_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decision_note: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    created_at: Mapped[datetime] = _created_at()
