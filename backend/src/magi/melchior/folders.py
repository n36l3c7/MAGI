"""Folders: a tree inside each collection.

A folder is only a place. It never decides who reads a document or which provider may have
it: the collection stays the boundary of the AT Field and of the permissions. The folders of
a collection are seen by everybody who sees the collection, so nothing here ever tells how
many documents a folder holds, except through the filter of the document list
(``access.visible_to``): what a user is not shown there, they are not told here either.

Whoever changes the tree of a collection holds ``lock_tree`` first, before any lock on a
folder, a document or a collection. Whoever only puts a document in a folder holds that
folder's row (``get_folder`` with ``hold``), after the document's: a folder being deleted is
waited for, and then not found.
"""

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from sqlalchemy import exists, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from magi.melchior.models import Document, Folder
from magi.melchior.service import MelchiorError

# A folder at the top of a collection is at level 1.
MAX_DEPTH = 8
NAME_MAX_CHARS = 100
# In one collection. The tree is always sent whole.
MAX_FOLDERS = 5000


def not_found() -> MelchiorError:
    return MelchiorError(404, "folder_not_found", "Folder not found")


def name_taken() -> MelchiorError:
    return MelchiorError(
        409, "folder_name_taken", "There is already a folder with this name in the same place"
    )


def _too_deep() -> MelchiorError:
    return MelchiorError(
        422, "folder_too_deep", f"Folders can be nested at most {MAX_DEPTH} levels deep"
    )


@dataclass(frozen=True)
class Tree:
    """The folders of one collection."""

    folders: Mapping[uuid.UUID, Folder]
    children: Mapping[uuid.UUID | None, Sequence[Folder]] = field(default_factory=dict)

    def depth(self, folder_id: uuid.UUID | None) -> int:
        """0 for the top of the collection."""
        depth = 0
        while folder_id is not None:
            depth += 1
            folder_id = self.folders[folder_id].parent_id
        return depth

    def height(self, folder_id: uuid.UUID) -> int:
        """Levels of the branch, the folder itself included."""
        return 1 + max((self.height(c.id) for c in self.children.get(folder_id, ())), default=0)

    def holds(self, folder_id: uuid.UUID, other: uuid.UUID | None) -> bool:
        """``other`` is the folder itself or below it."""
        while other is not None:
            if other == folder_id:
                return True
            other = self.folders[other].parent_id
        return False

    def ordered(self) -> list[Folder]:
        """Parents before their children, siblings by name."""
        found: list[Folder] = []

        def walk(parent_id: uuid.UUID | None) -> None:
            for folder in self.children.get(parent_id, ()):
                found.append(folder)
                walk(folder.id)

        walk(None)
        return found


async def lock_tree(db: AsyncSession, collection_id: uuid.UUID) -> None:
    """One change at a time to the folders of a collection, until the transaction ends: two
    moves, each allowed on its own, could close a loop together."""
    await db.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(f"folders:{collection_id}", 0)))
    )


async def load_tree(db: AsyncSession, collection_id: uuid.UUID) -> Tree:
    rows = (
        await db.execute(
            select(Folder)
            .where(Folder.collection_id == collection_id)
            .order_by(func.lower(Folder.name), Folder.id)
            .execution_options(populate_existing=True)
        )
    ).scalars()
    folders: dict[uuid.UUID, Folder] = {}
    children: dict[uuid.UUID | None, list[Folder]] = {}
    for folder in rows:
        folders[folder.id] = folder
        children.setdefault(folder.parent_id, []).append(folder)
    return Tree(folders, children)


async def get_folder(
    db: AsyncSession, folder_id: uuid.UUID, collection_id: uuid.UUID, *, hold: bool = False
) -> Folder:
    """The folder, if it is in the collection. ``hold``: it is there until the commit."""
    stmt = select(Folder).where(Folder.id == folder_id, Folder.collection_id == collection_id)
    if hold:
        stmt = stmt.with_for_update(read=True, key_share=True)
    folder = (await db.execute(stmt)).scalar_one_or_none()
    if folder is None:
        raise MelchiorError(422, "folder_not_found", "The folder is not in this collection")
    return folder


async def _taken(
    db: AsyncSession,
    collection_id: uuid.UUID,
    parent_id: uuid.UUID | None,
    name: str,
    but: uuid.UUID | None = None,
) -> bool:
    stmt = exists().where(
        Folder.collection_id == collection_id,
        Folder.parent_id.is_not_distinct_from(parent_id),
        func.lower(Folder.name) == func.lower(name),
    )
    if but is not None:
        stmt = stmt.where(Folder.id != but)
    return bool((await db.execute(select(stmt))).scalar_one())


async def create(
    db: AsyncSession,
    collection_id: uuid.UUID,
    parent_id: uuid.UUID | None,
    name: str,
    created_by: uuid.UUID,
) -> Folder:
    """The caller holds ``lock_tree``, as for every function below."""
    tree = await load_tree(db, collection_id)
    if parent_id is not None and parent_id not in tree.folders:
        raise not_found()
    if len(tree.folders) >= MAX_FOLDERS:
        raise MelchiorError(
            409, "too_many_folders", f"A collection can hold at most {MAX_FOLDERS} folders"
        )
    if tree.depth(parent_id) >= MAX_DEPTH:
        raise _too_deep()
    if await _taken(db, collection_id, parent_id, name):
        raise name_taken()
    folder = Folder(
        collection_id=collection_id, parent_id=parent_id, name=name, created_by=created_by
    )
    db.add(folder)
    await db.flush()
    return folder


async def change(
    db: AsyncSession, folder: Folder, *, name: str, parent_id: uuid.UUID | None
) -> None:
    """Rename and move in one step: only where it ends up has to be free."""
    if parent_id != folder.parent_id:
        tree = await load_tree(db, folder.collection_id)
        if parent_id is not None and parent_id not in tree.folders:
            # Also a folder of another collection: a folder never leaves its own.
            raise not_found()
        if tree.holds(folder.id, parent_id):
            raise MelchiorError(
                409, "folder_cycle", "A folder cannot be moved into itself or below itself"
            )
        if tree.depth(parent_id) + tree.height(folder.id) > MAX_DEPTH:
            raise _too_deep()
    if await _taken(db, folder.collection_id, parent_id, name, folder.id):
        raise name_taken()
    folder.name, folder.parent_id = name, parent_id
    await db.flush()


async def _free_name(
    db: AsyncSession, collection_id: uuid.UUID, parent_id: uuid.UUID | None, name: str
) -> str:
    """``name``, or ``name (2)`` and so on when it is taken."""
    candidate, number = name, 1
    while await _taken(db, collection_id, parent_id, candidate):
        number += 1
        suffix = f" ({number})"
        candidate = name[: NAME_MAX_CHARS - len(suffix)].rstrip() + suffix
    return candidate


async def delete(db: AsyncSession, folder: Folder) -> list[tuple[uuid.UUID, str, str]]:
    """Move what the folder holds to its parent, then delete it. A sub-folder whose name is
    taken there gets a number: returns those, as (id, old name, new name). How many documents
    moved is not returned: some may be personal to somebody else."""
    parent_id, collection_id = folder.parent_id, folder.collection_id
    # Nobody puts a document in it from here on, and whoever just did has committed.
    await db.refresh(folder, with_for_update=True)
    # Its name is free for a sub-folder that takes its place.
    folder.name = str(folder.id)
    await db.flush()
    renamed: list[tuple[uuid.UUID, str, str]] = []
    children = await db.execute(
        select(Folder).where(Folder.parent_id == folder.id).order_by(func.lower(Folder.name))
    )
    for child in children.scalars().all():
        name = await _free_name(db, collection_id, parent_id, child.name)
        if name != child.name:
            renamed.append((child.id, child.name, name))
        child.name, child.parent_id = name, parent_id
        await db.flush()
    # access: internal — only locks, in the order everybody locks documents
    await db.execute(
        select(Document.id)
        .where(Document.folder_id == folder.id)
        .order_by(Document.id)
        .with_for_update(key_share=True)
    )
    # access: internal — every document of the folder, whoever may read it, changes place;
    # none is returned nor counted
    await db.execute(
        update(Document)
        .where(Document.folder_id == folder.id)
        .values(folder_id=parent_id, updated_at=Document.updated_at)
        .execution_options(synchronize_session=False)
    )
    await db.delete(folder)
    await db.flush()
    return renamed
