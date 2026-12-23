"""Unsent attachments expire, a moving GIF is refused where the provider would, an answer
on attachments alone says so, finished evaluation runs can be deleted, and the web server
streams every route that answers with events."""

import dataclasses
import io
import re
import struct
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.balthasar import images
from magi.casper import attachments, image_header
from magi.melchior import evaluation, storage
from tests.conftest import ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.helpers import audit_events
from tests.test_attachments import attach, code, send, send_ok, upload
from tests.test_orchestrator_api import new_session

pytestmark = pytest.mark.integration

API = "/api/v1"


@pytest.fixture(autouse=True)
def _providers(fake_provider: FakeProvider, fake_embedder: Any) -> FakeProvider:
    return fake_provider


@pytest.fixture
async def c(make_user: MakeUser, client_for: ClientFor) -> AsyncClient:
    return await client_for(await make_user("boss", role="admin"))


def gif(pictures: int) -> bytes:
    screen = b"GIF89a" + struct.pack("<HHBBB", 4, 4, 0x80, 0, 0) + bytes(6)
    # A comment extension, then each picture: descriptor, code size, one sub-block.
    comment = b"\x21\xfe\x03abc\x00"
    picture = b"\x2c" + struct.pack("<HHHHB", 0, 0, 4, 4, 0) + b"\x02\x02\x4c\x01\x00"
    return screen + comment + picture * pictures + b";"


def test_moving_gifs_are_told_apart() -> None:
    for pictures, moving in ((1, False), (2, True), (5, True)):
        assert image_header.animated_gif(io.BytesIO(gif(pictures))) is moving
    for broken in (b"GIF89a", gif(1)[:20], gif(2)[:-8] + b"\xff"):
        image_header.animated_gif(io.BytesIO(broken))


async def test_a_moving_gif_is_refused_where_the_provider_takes_still_ones(
    c: AsyncClient, fake_provider: FakeProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert images.limits_of("openai").animated_gif is False
    still_only = dataclasses.replace(images.limits_of("openai_compatible"), animated_gif=False)
    monkeypatch.setitem(images.LIMITS, "openai_compatible", still_only)
    sid = await new_session(c)
    moving = await attach(c, sid, gif(2), "a.gif")
    r = await send(c, sid, "what is this?", [moving])
    assert (r.status_code, code(r)) == (422, "image_type_unsupported")
    assert r.json()["detail"]["attachment_ids"] == [moving]
    assert fake_provider.requests == []
    still = await attach(c, sid, gif(1), "b.gif")
    await send_ok(c, sid, "and this?", [still])


async def test_an_answer_on_attachments_alone_is_not_called_ungrounded(c: AsyncClient) -> None:
    sid = await new_session(c)
    note = await attach(c, sid, b"beacon to srv-dc01")
    assert (await send_ok(c, sid, "what happened?", [note]))["grounding"] == "attachments"
    items = (await c.get(f"{API}/sessions/{sid}/messages")).json()["items"]
    assert items[-1]["grounding"] == "attachments"
    assert "Based on the attached files" in (await c.get(f"{API}/sessions/{sid}/export")).text
    other = await new_session(c)
    assert (await send_ok(c, other, "what happened?", []))["grounding"] == "none"


async def test_unsent_attachments_expire(c: AsyncClient, db_session: AsyncSession) -> None:
    sid = await new_session(c)
    sent = await attach(c, sid, b"sent with a question")
    await send_ok(c, sid, "q", [sent])
    old = await attach(c, sid, b"never sent")
    fresh = await attach(c, sid, b"not yet sent")
    paths = dict(
        (str(i), p)
        for i, p in (await db_session.execute(text("SELECT id, stored_path FROM attachments")))
    )
    await db_session.execute(
        text(
            f"UPDATE attachments SET created_at = now() - interval '400 days' "  # noqa: S608
            f"WHERE id IN ('{old}', '{sent}')"
        )
    )
    await db_session.commit()

    assert await attachments.expire_unsent() == 1
    # One event for all of them, naming neither a file nor the private session.
    (event,) = await audit_events(db_session, "attachment.unsent_removed")
    assert (event.action, event.actor_id) == ("attachment.unsent_removed", None)
    assert (event.actor_username, event.target_id) == ("system", None)
    assert event.details == {"count": 1, "reason": "expired", "personal": False}
    assert await attachments.expire_unsent() == 0
    assert len(await audit_events(db_session, "attachment.unsent_removed")) == 1
    left = await db_session.execute(text("SELECT id::text FROM attachments"))
    assert set(left.scalars()) == {sent, fresh}
    removed = storage.resolve(paths[old])
    assert removed is None or not removed.exists()
    kept = storage.resolve(paths[sent])
    assert kept is not None and kept.exists()
    assert (await upload(c, sid, b"never sent")).status_code == 201


async def test_a_finished_run_is_deleted_and_a_running_one_is_not(
    c: AsyncClient,
    general_id: str,
    db_session: AsyncSession,
    make_user: MakeUser,
    client_for: ClientFor,
) -> None:
    r = await c.post(
        f"{API}/evaluation/cases",
        json={"question": "q", "kind": "off_topic", "expected_document_ids": []},
    )
    assert r.status_code == 201, r.text
    run = (await c.post(f"{API}/evaluation/runs", json={})).json()
    await evaluation.manager.join()
    url = f"{API}/evaluation/runs/{run['id']}"

    await db_session.execute(text("UPDATE eval_runs SET status = 'running'"))
    await db_session.commit()
    r = await c.delete(url)
    assert (r.status_code, code(r)) == (409, "run_in_progress")
    await db_session.execute(text("UPDATE eval_runs SET status = 'done'"))
    await db_session.commit()

    reader = await client_for(await make_user("ed", role="editor"))
    assert (await reader.delete(url)).status_code == 403
    assert (await c.delete(url)).status_code == 204
    r = await c.delete(url)
    assert (r.status_code, code(r)) == (404, "eval_run_not_found")
    count = await db_session.execute(text("SELECT count(*) FROM eval_results"))
    assert count.scalar_one() == 0
    assert [e.target_id for e in await audit_events(db_session, "evaluation.run_deleted")] == [
        run["id"]
    ]


def test_nginx_streams_the_routes_that_answer_with_events() -> None:
    template = Path(__file__).parents[2] / "frontend" / "nginx" / "default.conf.template"
    found = re.search(r"location ~ (\S+notifications/stream\S*) \{", template.read_text("utf-8"))
    assert found is not None
    streaming = re.compile(found.group(1))
    base = "/api/v1/sessions/abc"
    for path in (
        f"{base}/messages",
        f"{base}/events",
        f"{base}/messages/m1/regenerate",
        f"{base}/messages/m1/edit",
        f"{base}/messages/m1/compare",
        "/api/v1/notifications/stream",
    ):
        assert streaming.search(path), path
    for path in (f"{base}/messages/m1/export", f"{base}/messages/m1/activate"):
        assert not streaming.search(path), path
