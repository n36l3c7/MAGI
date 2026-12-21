"""Origin of entity corrections: ``import`` or ``manual``, stored explicitly; a person's
correction on an import indicator never relabels it silently, and clearing it brings the
import's indicator back."""

import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.melchior import indexer, service
from magi.melchior.models import Document
from tests.conftest import ClientFor, MakeUser
from tests.test_search import make_doc

pytestmark = pytest.mark.integration

API = "/api/v1"
MAIL = "ops@evil.example.com"
IP = "203.0.113.99"


@pytest.fixture
async def editor(make_user: MakeUser, client_for: ClientFor, fake_embedder: Any) -> AsyncClient:
    return await client_for(await make_user("origin-editor", role="editor"))


async def import_indicators(db: AsyncSession, did: str, *items: tuple[str, str]) -> None:
    doc = (await db.execute(select(Document).where(Document.id == uuid.UUID(did)))).scalar_one()
    await service.add_import_entities(db, doc, list(items))
    await db.commit()


async def row(db: AsyncSession, did: str, value: str) -> tuple[Any, ...] | None:
    found = (
        await db.execute(
            text(
                "SELECT o.action, o.origin, o.imported, o.created_by IS NULL "
                "FROM document_entity_overrides o JOIN entities e ON e.id = o.entity_id "
                "WHERE o.document_id = :d AND e.value = :v"
            ),
            {"d": did, "v": value},
        )
    ).one_or_none()
    return None if found is None else tuple(found)


async def sources(c: AsyncClient, kind: str, value: str) -> list[str] | None:
    r = await c.get(f"{API}/entities/{kind}/detail", params={"value": value})
    if r.status_code == 404:
        return None
    return [i["source"] for i in r.json()["items"]]


async def origins(c: AsyncClient, did: str) -> dict[str, str]:
    items = (await c.get(f"{API}/documents/{did}/entities")).json()["items"]
    return {i["value"]: i["origin"] for i in items}


async def override(c: AsyncClient, did: str, action: str, kind: str, value: str) -> Any:
    return await c.post(
        f"{API}/documents/{did}/entities/overrides",
        json={"type": kind, "value": value, "action": action},
    )


async def clear(c: AsyncClient, did: str, kind: str, value: str) -> Any:
    return await c.delete(
        f"{API}/documents/{did}/entities/overrides", params={"type": kind, "value": value}
    )


async def test_import_rows_are_labelled_import(
    editor: AsyncClient, general_id: str, db_session: AsyncSession
) -> None:
    did = await make_doc(editor, general_id, "structured rendering")
    await import_indicators(db_session, did, ("email", MAIL))
    assert await row(db_session, did, MAIL) == ("add", "import", True, True)
    assert await sources(editor, "email", MAIL) == ["import"]
    assert (await origins(editor, did))[MAIL] == "import"
    # Repeating the import changes nothing.
    await import_indicators(db_session, did, ("email", MAIL))
    assert await row(db_session, did, MAIL) == ("add", "import", True, True)


async def test_manual_add_on_an_import_indicator_does_not_relabel_it(
    editor: AsyncClient, general_id: str, db_session: AsyncSession
) -> None:
    did = await make_doc(editor, general_id, "structured rendering")
    await import_indicators(db_session, did, ("email", MAIL))
    r = await override(editor, did, "add", "email", MAIL)
    assert r.status_code == 201 and r.json()["action"] == "add"
    assert await row(db_session, did, MAIL) == ("add", "import", True, True)
    assert await sources(editor, "email", MAIL) == ["import"]
    # Nothing manual to clear.
    assert (await clear(editor, did, "email", MAIL)).status_code == 404
    assert await row(db_session, did, MAIL) == ("add", "import", True, True)


async def test_removing_an_import_indicator_and_clearing_the_removal(
    editor: AsyncClient, general_id: str, db_session: AsyncSession
) -> None:
    did = await make_doc(editor, general_id, "structured rendering")
    await import_indicators(db_session, did, ("email", MAIL))

    r = await override(editor, did, "remove", "email", MAIL)
    assert r.status_code == 201
    assert await row(db_session, did, MAIL) == ("remove", "manual", True, False)
    assert await sources(editor, "email", MAIL) is None
    assert MAIL not in await origins(editor, did)
    # It survives re-indexing.
    assert (await editor.post(f"{API}/documents/{did}/reindex")).status_code == 202
    await indexer.index_document(uuid.UUID(did))
    assert await sources(editor, "email", MAIL) is None

    # Clearing the person's correction brings the import's indicator back.
    assert (await clear(editor, did, "email", MAIL)).status_code == 204
    assert await row(db_session, did, MAIL) == ("add", "import", True, True)
    assert await sources(editor, "email", MAIL) == ["import"]


async def test_import_after_a_manual_correction_keeps_the_correction(
    editor: AsyncClient, general_id: str, db_session: AsyncSession
) -> None:
    did = await make_doc(editor, general_id, "structured rendering")
    assert (await override(editor, did, "remove", "email", MAIL)).status_code == 201
    await import_indicators(db_session, did, ("email", MAIL))
    assert await row(db_session, did, MAIL) == ("remove", "manual", True, False)
    assert await sources(editor, "email", MAIL) is None
    assert (await clear(editor, did, "email", MAIL)).status_code == 204
    assert await sources(editor, "email", MAIL) == ["import"]


async def test_manual_rows_stay_manual(
    editor: AsyncClient, general_id: str, db_session: AsyncSession
) -> None:
    did = await make_doc(editor, general_id, "nothing detected")
    assert (await override(editor, did, "add", "ip", IP)).status_code == 201
    assert await row(db_session, did, IP) == ("add", "manual", False, False)
    assert await sources(editor, "ip", IP) == ["manual"]
    # The author's account going away (created_by set to NULL) changes no origin.
    await db_session.execute(
        text("UPDATE document_entity_overrides SET created_by = NULL WHERE document_id = :d"),
        {"d": did},
    )
    await db_session.commit()
    assert await sources(editor, "ip", IP) == ["manual"]
    assert (await origins(editor, did))[IP] == "manual"
    # Clearing a correction that never came from an import deletes it.
    assert (await clear(editor, did, "ip", IP)).status_code == 204
    assert await row(db_session, did, IP) is None
    assert await sources(editor, "ip", IP) is None
