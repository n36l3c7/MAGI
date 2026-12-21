"""``magi reindex-entities``: entities extracted again from stored chunks, without
re-embedding; idempotent, in batches, with progress."""

import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from magi import cli
from magi.db import get_sessionmaker
from magi.melchior import indexer
from tests.conftest import ClientFor, MakeUser
from tests.test_search import make_doc

pytestmark = pytest.mark.integration

API = "/api/v1"
URL = "https://stage.evil.example.com/dl"


@pytest.fixture
async def editor(make_user: MakeUser, client_for: ClientFor, fake_embedder: Any) -> AsyncClient:
    return await client_for(await make_user("reextract", role="editor"))


async def forget_new_types(db: AsyncSession) -> None:
    """The state of a document indexed before the new entity types existed."""
    await db.execute(
        text(
            "DELETE FROM chunk_entities WHERE entity_id IN "
            "(SELECT id FROM entities WHERE type IN ('url', 'email', 'filename'))"
        )
    )
    await db.commit()


async def links(db: AsyncSession) -> list[tuple[Any, ...]]:
    rows = await db.execute(
        text(
            "SELECT c.id, c.embedding::text, e.type, e.value, ce.occurrences "
            "FROM chunks c LEFT JOIN chunk_entities ce ON ce.chunk_id = c.id "
            "LEFT JOIN entities e ON e.id = ce.entity_id ORDER BY 1, 3, 4"
        )
    )
    return [tuple(r) for r in rows.all()]


async def test_reindex_entities_restores_new_types_without_embedding(
    editor: AsyncClient, general_id: str, db_session: AsyncSession, fake_embedder: Any
) -> None:
    docs = [
        await make_doc(editor, general_id, f"Stage {n} from {URL}/{n} and drop{n}.exe")
        for n in range(3)
    ]
    pending = await make_doc(editor, general_id, f"later {URL}", index=False)
    expected = await links(db_session)
    await forget_new_types(db_session)
    r = await editor.get(f"{API}/entities/url/detail", params={"value": f"{URL}/0"})
    assert r.status_code == 404
    embedded_before = len(fake_embedder.embedded_passages)

    lines: list[str] = []
    report = await cli.reindex_entities(get_sessionmaker(), None, batch=2, progress=lines.append)
    # Indexed documents only: the pending one gets every type from the indexer anyway.
    assert (report.documents, report.updated, report.skipped, report.mismatched) == (3, 3, 0, 0)
    assert len(lines) == 2 and lines[-1].startswith("3 document(s) processed: 3 updated")
    assert fake_embedder.embedded_passages[embedded_before:] == []  # nothing embedded
    assert await links(db_session) == expected
    r = await editor.get(f"{API}/entities/url/detail", params={"value": f"{URL}/0"})
    assert [i["document_id"] for i in r.json()["items"]] == [docs[0]]
    assert pending not in str(r.json())

    # Idempotent.
    again = await cli.reindex_entities(get_sessionmaker(), None, progress=lines.append)
    assert again.updated == 3 and await links(db_session) == expected

    # One document.
    await forget_new_types(db_session)
    one = await cli.reindex_entities(get_sessionmaker(), uuid.UUID(docs[1]), progress=lines.append)
    assert (one.documents, one.updated) == (1, 1)
    found = await editor.get(f"{API}/entities/search", params={"type": "url"})
    assert [i["value"] for i in found.json()["items"]] == [f"{URL}/1"]
    skipped = await cli.reindex_entities(
        get_sessionmaker(), uuid.UUID(pending), progress=lines.append
    )
    assert (skipped.documents, skipped.skipped) == (1, 1)


async def test_reindex_entities_reports_mismatch_and_unknown_documents(
    editor: AsyncClient, general_id: str, db_session: AsyncSession
) -> None:
    did = await make_doc(editor, general_id, f"see {URL}")
    await db_session.execute(
        text("UPDATE chunks SET content_hash = 'stale' WHERE document_id = :d"), {"d": did}
    )
    await db_session.commit()
    outcome = await indexer.reextract_entities(uuid.UUID(did))
    assert outcome is indexer.ReextractOutcome.MISMATCH
    with pytest.raises(cli.CliError, match="does not exist"):
        await cli.reindex_entities(get_sessionmaker(), uuid.uuid4(), progress=lambda _: None)
    deleted = await make_doc(editor, general_id, "gone")
    assert (await editor.delete(f"{API}/documents/{deleted}")).status_code == 204
    with pytest.raises(cli.CliError):
        await cli.reindex_entities(get_sessionmaker(), uuid.UUID(deleted), progress=print)


def test_command_line_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[uuid.UUID | None] = []

    async def fake(document_id: uuid.UUID | None) -> None:
        seen.append(document_id)

    monkeypatch.setattr(cli, "_reindex_entities", fake)
    assert cli.main(["reindex-entities", "--all"]) == 0
    target = uuid.uuid4()
    assert cli.main(["reindex-entities", "--document", str(target)]) == 0
    assert seen == [None, target]
    with pytest.raises(SystemExit):
        cli.main(["reindex-entities"])
