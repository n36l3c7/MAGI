"""Entities and import formats: new entity types, text source, import format, OCR.

- ``entities.type`` accepts ``url``, ``email`` and ``filename``.
- ``documents.text_source`` (``native`` / ``extracted`` / ``ocr`` / ``mixed`` /
  ``structured``): backfilled ``extracted`` for imported documents, ``native`` for the
  others.
- ``documents.import_format`` (``stix`` / ``misp`` / ``ioc_list``), NULL otherwise.
- ``document_versions.ocr``: per-version OCR summary (JSONB), NULL when unused.
- ``document_entity_overrides.origin`` (``manual`` / ``import``: who decided the
  action) and ``imported`` (the import supplied the entity). Import corrections did not
  exist before: every existing row is ``manual``.
- Indexes for the entity pages: ``documents.current_version_id`` (from a version's
  chunks back to the documents whose current version it is) and a trigram index on
  ``entities.value`` (substring search).

Downgrade: refused while corrections would be lost (corrections on entities of the new
types, or corrections that came from an import), unless ``MAGI_ALLOW_LOSSY_DOWNGRADE=1``
is set. Then entities of the new types are deleted (with their chunk links and
corrections, by cascade) and the columns, constraints and indexes are dropped.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-21
"""

import os
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copies: later changes to the models must not change this revision.
_OLD_TYPES = ("ip", "domain", "hash", "cve", "asn", "mitre")
_NEW_TYPES = ("url", "email", "filename")
_TEXT_SOURCES = ("native", "extracted", "ocr", "mixed", "structured")
_IMPORT_FORMATS = ("stix", "misp", "ioc_list")
_ORIGINS = ("manual", "import")
LOSSY_DOWNGRADE_ENV = "MAGI_ALLOW_LOSSY_DOWNGRADE"


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def upgrade() -> None:
    op.drop_constraint("ck_entities_type", "entities", type_="check")
    op.create_check_constraint("ck_entities_type", "entities", _in("type", _OLD_TYPES + _NEW_TYPES))

    op.add_column(
        "documents",
        sa.Column("text_source", sa.String(16), nullable=False, server_default="native"),
    )
    op.execute("UPDATE documents SET text_source = 'extracted' WHERE kind = 'imported'")
    op.create_check_constraint(
        "ck_documents_text_source", "documents", _in("text_source", _TEXT_SOURCES)
    )
    op.add_column("documents", sa.Column("import_format", sa.String(16)))
    op.create_check_constraint(
        "ck_documents_import_format", "documents", _in("import_format", _IMPORT_FORMATS)
    )
    op.add_column("document_versions", sa.Column("ocr", postgresql.JSONB()))

    op.add_column(
        "document_entity_overrides",
        sa.Column("origin", sa.String(8), nullable=False, server_default="manual"),
    )
    op.create_check_constraint(
        "ck_overrides_origin", "document_entity_overrides", _in("origin", _ORIGINS)
    )
    op.add_column(
        "document_entity_overrides",
        sa.Column("imported", sa.Boolean(), nullable=False, server_default=sa.false()),
    )

    op.create_index("ix_documents_current_version_id", "documents", ["current_version_id"])
    op.create_index(
        "ix_entities_value_trgm",
        "entities",
        ["value"],
        postgresql_using="gin",
        postgresql_ops={"value": "gin_trgm_ops"},
    )


def _lossy_rows() -> int:
    found = op.get_bind().execute(
        sa.text(
            "SELECT count(*) FROM document_entity_overrides o "
            "JOIN entities e ON e.id = o.entity_id "
            "WHERE e.type IN ('url', 'email', 'filename') OR o.origin = 'import' OR o.imported"
        )
    )
    return int(found.scalar_one())


def downgrade() -> None:
    lossy = _lossy_rows()
    if lossy and os.environ.get(LOSSY_DOWNGRADE_ENV) != "1":
        raise RuntimeError(
            f"Refusing to downgrade: {lossy} entity correction(s) would be lost or relabelled "
            "(URL, email or file name entities, or indicators from structured imports). "
            f"Set {LOSSY_DOWNGRADE_ENV}=1 to downgrade anyway."
        )
    op.drop_constraint("ck_overrides_origin", "document_entity_overrides", type_="check")
    op.drop_column("document_entity_overrides", "imported")
    op.drop_column("document_entity_overrides", "origin")
    op.drop_index("ix_entities_value_trgm", table_name="entities")
    op.drop_index("ix_documents_current_version_id", table_name="documents")
    op.drop_column("document_versions", "ocr")
    op.drop_constraint("ck_documents_import_format", "documents", type_="check")
    op.drop_column("documents", "import_format")
    op.drop_constraint("ck_documents_text_source", "documents", type_="check")
    op.drop_column("documents", "text_source")

    op.execute(sa.text("DELETE FROM entities WHERE type IN ('url', 'email', 'filename')"))
    op.drop_constraint("ck_entities_type", "entities", type_="check")
    op.create_check_constraint("ck_entities_type", "entities", _in("type", _OLD_TYPES))
