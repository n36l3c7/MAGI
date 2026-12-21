"""Melchior: collections, documents, versions, chunks, entities.

Seeds the ``General`` collection, allowing every provider that exists now. The
``pg_trgm`` extension backs the trigram index on chunk content.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-20
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UUID = postgresql.UUID(as_uuid=True)
_NEW_ID = sa.text("gen_random_uuid()")
_EMPTY_ARRAY = sa.text("'{}'::text[]")


def _pk() -> sa.Column[object]:
    return sa.Column("id", _UUID, primary_key=True, server_default=_NEW_ID)


def _ts(name: str, nullable: bool = False, default_now: bool = True) -> sa.Column[object]:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=nullable,
        server_default=sa.func.now() if default_now else None,
    )


def _fk(target: str, ondelete: str, **kwargs: object) -> sa.ForeignKey:
    return sa.ForeignKey(target, ondelete=ondelete, **kwargs)  # type: ignore[arg-type]


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")

    op.create_table(
        "collections",
        _pk(),
        sa.Column("name", sa.String(100), nullable=False, unique=True),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "allowed_providers",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=_EMPTY_ARRAY,
        ),
        sa.Column("created_by", _UUID, _fk("users.id", "SET NULL")),
        _ts("created_at"),
        _ts("updated_at"),
    )
    op.execute(
        "INSERT INTO collections (name, description, allowed_providers) "
        "SELECT 'General', 'Default collection', "
        "COALESCE(array_agg(id ORDER BY id), '{}'::text[]) FROM providers"
    )

    op.create_table(
        "documents",
        _pk(),
        sa.Column("collection_id", _UUID, _fk("collections.id", "RESTRICT"), nullable=False),
        sa.Column("author_id", _UUID, _fk("users.id", "RESTRICT"), nullable=False),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("doc_type", sa.String(24), nullable=False, server_default="other"),
        sa.Column("tags", postgresql.ARRAY(sa.Text()), nullable=False, server_default=_EMPTY_ARRAY),
        sa.Column("tlp", sa.String(16), nullable=False, server_default="amber"),
        sa.Column("visibility", sa.String(16), nullable=False, server_default="personal"),
        sa.Column("allowed_providers", postgresql.ARRAY(sa.Text())),
        sa.Column("current_version_id", _UUID),
        sa.Column("index_status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("index_error", sa.Text()),
        # Set when the indexer claims the document; also its fencing token.
        _ts("index_started_at", nullable=True, default_now=False),
        # Refreshed while indexing runs, so a live job is never taken for a stuck one.
        _ts("index_heartbeat_at", nullable=True, default_now=False),
        sa.Column("original_path", sa.Text()),
        sa.Column("original_mime", sa.String(100)),
        sa.Column("original_sha256", sa.String(64)),
        sa.Column("original_size", sa.Integer()),
        sa.Column("text_modified", sa.Boolean(), nullable=False, server_default=sa.false()),
        _ts("deleted_at", nullable=True, default_now=False),
        sa.Column("deleted_by", _UUID, _fk("users.id", "SET NULL")),
        _ts("created_at"),
        _ts("updated_at"),
        sa.CheckConstraint(_in("kind", ["native", "imported"]), name="ck_documents_kind"),
        sa.CheckConstraint(
            _in(
                "doc_type",
                ["manual", "runbook", "technology", "incident_report", "research", "other"],
            ),
            name="ck_documents_doc_type",
        ),
        sa.CheckConstraint(
            _in("tlp", ["clear", "green", "amber", "amber_strict", "red"]), name="ck_documents_tlp"
        ),
        sa.CheckConstraint(
            _in("visibility", ["personal", "shared"]), name="ck_documents_visibility"
        ),
        sa.CheckConstraint(
            _in("index_status", ["pending", "indexing", "ready", "error"]),
            name="ck_documents_index_status",
        ),
    )
    op.create_index("ix_documents_collection_id", "documents", ["collection_id"])
    op.create_index("ix_documents_author_id", "documents", ["author_id"])

    op.create_table(
        "document_versions",
        _pk(),
        sa.Column("document_id", _UUID, _fk("documents.id", "CASCADE"), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("created_by", _UUID, _fk("users.id", "SET NULL")),
        _ts("created_at"),
        sa.Column("note", sa.Text()),
        sa.UniqueConstraint("document_id", "number", name="uq_document_versions_number"),
    )
    op.create_index("ix_document_versions_document_id", "document_versions", ["document_id"])
    op.create_foreign_key(
        "fk_current",
        "documents",
        "document_versions",
        ["current_version_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.create_table(
        "chunks",
        _pk(),
        sa.Column("document_id", _UUID, _fk("documents.id", "CASCADE"), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("heading_path", sa.Text(), nullable=False, server_default=""),
        sa.Column("token_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("embedding", Vector(768)),
        sa.Column("entities_truncated", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column(
            "tsv",
            postgresql.TSVECTOR(),
            sa.Computed("to_tsvector('simple', content)", persisted=True),
            nullable=False,
        ),
        sa.UniqueConstraint("document_id", "content_hash", name="uq_chunks_document_hash"),
    )
    op.create_index("ix_chunks_document_id", "chunks", ["document_id"])
    op.create_index(
        "ix_chunks_embedding_hnsw",
        "chunks",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )
    op.create_index("ix_chunks_tsv", "chunks", ["tsv"], postgresql_using="gin")
    op.create_index(
        "ix_chunks_content_trgm",
        "chunks",
        ["content"],
        postgresql_using="gin",
        postgresql_ops={"content": "gin_trgm_ops"},
    )

    op.create_table(
        "version_chunks",
        sa.Column("version_id", _UUID, _fk("document_versions.id", "CASCADE"), primary_key=True),
        sa.Column("ordinal", sa.Integer(), primary_key=True),
        sa.Column("chunk_id", _UUID, _fk("chunks.id", "RESTRICT"), nullable=False),
    )
    op.create_index("ix_version_chunks_chunk_id", "version_chunks", ["chunk_id"])

    op.create_table(
        "entities",
        _pk(),
        sa.Column("type", sa.String(16), nullable=False),
        sa.Column("value", sa.Text(), nullable=False),
        sa.UniqueConstraint("type", "value", name="uq_entities_type_value"),
        sa.CheckConstraint(
            _in("type", ["ip", "domain", "hash", "cve", "asn", "mitre"]), name="ck_entities_type"
        ),
    )

    op.create_table(
        "chunk_entities",
        sa.Column("chunk_id", _UUID, _fk("chunks.id", "CASCADE"), primary_key=True),
        sa.Column("entity_id", _UUID, _fk("entities.id", "CASCADE"), primary_key=True),
        sa.Column("occurrences", sa.Integer(), nullable=False, server_default="1"),
    )
    op.create_index("ix_chunk_entities_entity_id", "chunk_entities", ["entity_id"])

    op.create_table(
        "document_entity_overrides",
        sa.Column("document_id", _UUID, _fk("documents.id", "CASCADE"), primary_key=True),
        sa.Column("entity_id", _UUID, _fk("entities.id", "CASCADE"), primary_key=True),
        sa.Column("action", sa.String(8), nullable=False),
        sa.Column("created_by", _UUID, _fk("users.id", "SET NULL")),
        _ts("created_at"),
        sa.CheckConstraint(_in("action", ["add", "remove"]), name="ck_overrides_action"),
    )
    op.create_index(
        "ix_document_entity_overrides_entity_id", "document_entity_overrides", ["entity_id"]
    )


def downgrade() -> None:
    op.drop_table("document_entity_overrides")
    op.drop_table("chunk_entities")
    op.drop_table("entities")
    op.drop_table("version_chunks")
    op.drop_table("chunks")
    op.drop_constraint("fk_current", "documents", type_="foreignkey")
    op.drop_table("document_versions")
    op.drop_table("documents")
    op.drop_table("collections")
    op.execute("DROP EXTENSION IF EXISTS pg_trgm")
