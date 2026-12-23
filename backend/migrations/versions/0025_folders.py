"""Folders inside a collection.

- ``folders``: a tree per collection, names unique among siblings whatever their case.
- ``documents.folder_id``: NULL (every document that exists) is the top of the collection.

Both keys that point at a folder carry the collection, so nothing can be in a folder of
another collection.

Downgrade: the folders are lost, the documents stay in their collection.

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UUID = postgresql.UUID(as_uuid=True)


def _timestamp(name: str) -> sa.Column[sa.DateTime]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())


def upgrade() -> None:
    op.create_table(
        "folders",
        sa.Column("id", _UUID, primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column(
            "collection_id",
            _UUID,
            sa.ForeignKey("collections.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("parent_id", _UUID),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("created_by", _UUID, sa.ForeignKey("users.id", ondelete="SET NULL")),
        _timestamp("created_at"),
        _timestamp("updated_at"),
        sa.UniqueConstraint("id", "collection_id", name="uq_folders_id_collection"),
        sa.ForeignKeyConstraint(
            ["parent_id", "collection_id"],
            ["folders.id", "folders.collection_id"],
            name="fk_folders_parent",
        ),
        sa.CheckConstraint("parent_id <> id", name="ck_folders_not_own_parent"),
        sa.CheckConstraint("btrim(name) <> ''", name="ck_folders_name"),
    )
    op.create_index(
        "uq_folders_sibling_name",
        "folders",
        ["collection_id", "parent_id", sa.text("lower(name)")],
        unique=True,
        postgresql_nulls_not_distinct=True,
    )
    op.create_index("ix_folders_parent_id", "folders", ["parent_id"])
    op.add_column("documents", sa.Column("folder_id", _UUID))
    op.create_foreign_key(
        "fk_documents_folder",
        "documents",
        "folders",
        ["folder_id", "collection_id"],
        ["id", "collection_id"],
    )
    op.create_index("ix_documents_folder_id", "documents", ["folder_id"])


def downgrade() -> None:
    op.drop_index("ix_documents_folder_id", table_name="documents")
    op.drop_constraint("fk_documents_folder", "documents", type_="foreignkey")
    op.drop_column("documents", "folder_id")
    op.drop_table("folders")
