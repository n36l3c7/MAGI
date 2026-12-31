"""What was under way when an archive was made does not go on by itself after a restore: it may
have been done since. Here the last step of the restore runs on a database whose processes are
gone, as a restored one is; no client program of PostgreSQL is needed.

Negative cases: no tool runs, no mail goes out and no link works until a person asks for it;
with ``--keep-pending`` all of it goes on as after a crash."""

import asyncio
import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import anyio
import pytest
from alembic import command
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from magi.backup import database
from magi.backup.errors import BackupError
from magi.casper import mail_outbox, recovery, user_deletion
from magi.casper.auth_service import AuthServiceError
from magi.casper.mail_models import MailOutbox, PasswordRecovery
from magi.casper.models import Message, User
from magi.config import get_settings
from magi.db import get_sessionmaker, make_engine
from magi.orchestrator import checkpoint
from tests import current_instance, old_instance
from tests.conftest import ClientFor, MakeUser, alembic_config
from tests.fake_provider import FakeProvider
from tests.mail_helpers import set_up_mail, smtp_server
from tests.old_instance import digest_of, filler, on_server
from tests.sse_driver import parse_sse
from tests.test_orchestrator_api import new_session
from tests.test_run_recovery import (
    READ,
    WRITE,
    Blocking,
    Server,
    _setup,  # noqa: F401  (a fixture)
    ann,  # noqa: F401  (a fixture)
    ann_user,  # noqa: F401  (a fixture)
    asking,
    last,
    server,  # noqa: F401  (a fixture)
)
from tests.test_runs import audited
from tests.test_user_deletion import delete
from tests.tool_helpers import (
    API,
    FakeTools,
    call,
    calls_of,
    decide,
    pending,
    registered,
    wait_pending,
)

pytestmark = pytest.mark.integration

REASON = "restored_from_backup"
# The first revision that can resume an answer.
RESUMABLE_SINCE = "0032"


async def finish_restore(*, keep_pending: bool = False) -> database.Finished:
    """The last step of ``restore``, in a thread: the command line has a loop of its own."""
    return await anyio.to_thread.run_sync(
        lambda: database.revoke_and_record("backup.restored", {}, keep_pending=keep_pending)
    )


async def closed_events(db: AsyncSession) -> dict[str, int]:
    """What the audit log says was closed, checked to be written by the system."""
    events = [e for e in await audited(db, "backup.restored") if "closed" in e.details]
    assert all((e.actor_username, e.details["reason"]) == ("system", REASON) for e in events)
    assert len({e.details["closed"] for e in events}) == len(events)
    return {e.details["closed"]: e.details["count"] for e in events}


async def go_on(c: AsyncClient, sid: str, message_id: str) -> None:
    r = await c.post(f"{API}/sessions/{sid}/messages/{message_id}/continue")
    assert r.status_code == 200 and parse_sse(r.content)[-1][0] == "done", r.text


# --- answers -------------------------------------------------------------------------


@pytest.mark.parametrize("keep", [False, True])
async def test_a_run_in_the_middle_of_a_call_is_not_resumed(
    ann: AsyncClient,  # noqa: F811
    ann_user: User,  # noqa: F811
    client_for: ClientFor,
    fake_provider: FakeProvider,
    server: Server,  # noqa: F811
    keep: bool,
) -> None:
    async with registered(FakeTools()) as tools:
        slow = Blocking()
        tools.change(READ, handler=slow)
        sid = await new_session(ann)
        fake_provider.turns = [[call(READ, host="a")], "End."]
        async with asking(ann, sid):
            await slow.wait()
            await server.crash()
        done = await finish_restore(keep_pending=keep)
        assert (await ann.get(f"{API}/sessions")).status_code == 401
        again = await client_for(ann_user)

        assert await server.up() == (1 if keep else 0)
        await server.ended()
        answer = await last(again, sid)
        if keep:
            assert done.closed == {} and await closed_events(server.db) == {}
            assert len(slow.ran) == 2 and answer["status"] == "complete"
            return
        assert done.closed["answers"] == 1 == (await closed_events(server.db))["answers"]
        assert len(slow.ran) == 1 and len(fake_provider.requests) == 1
        assert (answer["status"], answer["error_kind"]) == ("error", "interrupted")
        assert await audited(server.db, "answer.resumed") == []
        # Also later, and whatever the limit of automatic resumes is.
        assert await server.up() == 0 and len(slow.ran) == 1
        await go_on(again, sid, answer["id"])
        assert len(slow.ran) == 2 and (await last(again, sid))["content"] == "End."


async def test_a_write_that_was_running_is_not_known_to_have_ended(
    ann: AsyncClient,  # noqa: F811
    ann_user: User,  # noqa: F811
    client_for: ClientFor,
    fake_provider: FakeProvider,
    server: Server,  # noqa: F811
) -> None:
    async with registered(FakeTools()) as tools:
        slow = Blocking()
        tools.change(WRITE, handler=slow)
        sid = await new_session(ann)
        fake_provider.turns = [[call(WRITE, host="a")], "End."]
        async with asking(ann, sid):
            await decide(ann, await wait_pending(ann), "once")
            await slow.wait()
            await server.crash()
        await finish_restore()
        again = await client_for(ann_user)
        assert await server.up() == 0
        answer = await last(again, sid)
        (made,) = await calls_of(again, sid, answer["id"])
        assert (made["status"], made["error"]) == ("effect_unknown", "interrupted")
        # Not even who continues the answer makes it again without being asked.
        await go_on(again, sid, answer["id"])
        assert slow.ran == [{"host": "a"}]


@pytest.mark.parametrize("keep", [False, True])
async def test_an_approved_write_is_not_started(
    ann: AsyncClient,  # noqa: F811
    ann_user: User,  # noqa: F811
    client_for: ClientFor,
    fake_provider: FakeProvider,
    server: Server,  # noqa: F811
    keep: bool,
) -> None:
    async with registered(FakeTools()) as tools:
        sid = await new_session(ann)
        fake_provider.turns = [[call(WRITE, host="a")], "End."]
        async with asking(ann, sid):
            item = await wait_pending(ann)
            await server.stop()
        assert (await decide(ann, item, "once")).status_code == 200
        await finish_restore(keep_pending=keep)
        await client_for(ann_user)
        assert await server.up() == (1 if keep else 0)
        await server.ended()
        assert tools.ran == ([{"host": "a"}] if keep else [])


@pytest.mark.parametrize("decision", ["once", "session"])
async def test_an_approved_write_asks_again_when_its_answer_is_continued(
    ann: AsyncClient,  # noqa: F811
    ann_user: User,  # noqa: F811
    client_for: ClientFor,
    fake_provider: FakeProvider,
    server: Server,  # noqa: F811
    decision: str,
) -> None:
    allowed = "SELECT count(*) FROM session_tool_approvals"
    async with registered(FakeTools()) as tools:
        sid = await new_session(ann)
        # The second one would be covered by an approval for the session.
        fake_provider.turns = [[call(WRITE, "c1", host="a"), call(WRITE, "c2", host="b")], "End."]
        async with asking(ann, sid):
            item = await wait_pending(ann)
            await server.stop()
        assert (await decide(ann, item, decision)).status_code == 200
        assert await server.value(allowed) == (1 if decision == "session" else 0)
        done = await finish_restore()
        events = await closed_events(server.db)
        assert done.closed["approved_calls"] == 1 == events["approved_calls"]
        dropped = 1 if decision == "session" else 0
        assert done.closed["session_approvals"] == dropped == events["session_approvals"]
        assert await server.value(allowed) == 0
        again = await client_for(ann_user)
        assert await server.up() == 0

        async with anyio.create_task_group() as tg:
            tg.start_soon(go_on, again, sid, item["message_id"])
            first = await wait_pending(again)
            assert first["call"]["id"] == item["call"]["id"]
            await anyio.sleep(0.3)
            assert tools.ran == []
            assert (await decide(again, first, "once")).status_code == 200
            second = await wait_pending(again)
            assert second["call"]["id"] != first["call"]["id"]
            assert tools.ran == [{"host": "a"}]
            assert (await decide(again, second, "deny")).status_code == 200
        assert tools.ran == [{"host": "a"}]


async def test_what_the_administrator_marked_as_safe_still_does_not_ask(
    ann: AsyncClient,  # noqa: F811
    ann_user: User,  # noqa: F811
    client_for: ClientFor,
    fake_provider: FakeProvider,
    server: Server,  # noqa: F811
) -> None:
    async with registered(FakeTools()) as tools:
        sid = await new_session(ann)
        fake_provider.turns = [[call(WRITE, host="a")], "End."]
        async with asking(ann, sid):
            item = await wait_pending(ann)
            await server.stop()
        assert (await decide(ann, item, "once")).status_code == 200
        safe = next(t for t in await tools.tools(server.db, None) if t.name == WRITE)
        await server.sql(
            "UPDATE tool_settings SET safe_fingerprint = :f WHERE name = :n",
            f=replace(safe, source="fake").fingerprint,
            n=WRITE,
        )
        await server.sql("UPDATE tool_calls SET decision = 'safe', decided_by = NULL")
        done = await finish_restore()
        assert done.closed["approved_calls"] == 0
        again = await client_for(ann_user)
        assert await server.up() == 0 and tools.ran == []
        await go_on(again, sid, item["message_id"])
        assert tools.ran == [{"host": "a"}]


async def test_a_confirmation_waits_until_its_original_time(
    ann: AsyncClient,  # noqa: F811
    ann_user: User,  # noqa: F811
    client_for: ClientFor,
    fake_provider: FakeProvider,
    server: Server,  # noqa: F811
) -> None:
    async with registered(FakeTools()) as tools:
        sid = await new_session(ann)
        fake_provider.turns = [[call(WRITE, host="a")], "End."]
        async with asking(ann, sid):
            item = await wait_pending(ann)
            await server.stop()
        await finish_restore()
        again = await client_for(ann_user)
        # It can be given once the answer is continued: nobody waits for it now.
        assert await server.up() == 0 and await pending(again) == []
        assert (await decide(again, item, "once")).status_code == 409
        async with anyio.create_task_group() as tg:
            tg.start_soon(go_on, again, sid, item["message_id"])
            waiting = await wait_pending(again)
            assert waiting["call"]["id"] == item["call"]["id"]
            assert waiting["call"]["expires_at"] == item["call"]["expires_at"]
            assert tools.ran == []
            assert (await decide(again, waiting, "once")).status_code == 200
        assert tools.ran == [{"host": "a"}]


@pytest.mark.parametrize("why", ["stopped", "context erased"])
async def test_an_answer_that_cannot_be_continued_is_closed(
    ann: AsyncClient,  # noqa: F811
    ann_user: User,  # noqa: F811
    client_for: ClientFor,
    fake_provider: FakeProvider,
    server: Server,  # noqa: F811
    why: str,
) -> None:
    async with registered(FakeTools()) as tools:
        sid = await new_session(ann)
        fake_provider.turns = [[call(WRITE, host="a")], "End."]
        async with asking(ann, sid):
            await wait_pending(ann)
            await server.crash()
        if why == "stopped":
            await server.sql("UPDATE message_runs SET stop_requested_at = now()")
        else:
            async with get_sessionmaker()() as db:
                await checkpoint.forget(db, Message.session_id == uuid.UUID(sid))
                await db.commit()
        assert (await finish_restore()).closed["answers"] == 1
        again = await client_for(ann_user)
        answer = await last(again, sid)
        assert answer["status"] == ("cancelled" if why == "stopped" else "error")
        (made,) = await calls_of(again, sid, answer["id"])
        assert made["status"] == "cancelled" and tools.ran == []
        assert await server.value("SELECT count(*) FROM message_runs") == 0


# --- mails and links -----------------------------------------------------------------


@pytest.mark.parametrize("keep", [False, True])
async def test_mails_not_sent_yet_are_discarded(db_session: AsyncSession, keep: bool) -> None:
    now = datetime.now(UTC)
    for kind, claimed in ((mail_outbox.EMAIL_CHANGED, None), (mail_outbox.PASSWORD_CHANGED, now)):
        db_session.add(
            MailOutbox(
                kind=kind,
                to_address="ann@example.org",
                subject="A notice",
                body="Text",
                not_before=now,
                expires_at=now + timedelta(hours=1),
                claimed_at=claimed,
            )
        )
    sent = MailOutbox(kind="sent", to_address="x@example.org", expires_at=now, sent_at=now)
    db_session.add(sent)
    await db_session.commit()
    async with smtp_server() as inbox:
        await set_up_mail(db_session, inbox.port)
        done = await finish_restore(keep_pending=keep)
        assert await mail_outbox.deliver() == (1 if keep else 0)
        assert len(inbox.mails) == (1 if keep else 0)
    events = await closed_events(db_session)
    if keep:
        assert done.closed == {} == events
        return
    assert done.closed["mails"] == 2 == events["mails"]
    rows = await db_session.execute(select(MailOutbox).execution_options(populate_existing=True))
    for row in rows.scalars():
        if row.id == sent.id:
            assert row.failed_at is None and row.last_error is None
        else:
            assert row.failed_at and (row.last_error, row.body) == (REASON, "")


@pytest.mark.parametrize("keep", [False, True])
async def test_recovery_links_stop_working(
    db_session: AsyncSession, make_user: MakeUser, keep: bool
) -> None:
    now = datetime.now(UTC)
    user_id = (await make_user("ann")).id
    earlier = now - timedelta(minutes=5)
    for token, used in (("unused-link", None), ("used-link", earlier)):
        db_session.add(
            PasswordRecovery(
                user_id=user_id,
                token_hash=digest_of(token),
                created_at=earlier,
                expires_at=now + timedelta(minutes=25),
                used_at=used,
            )
        )
    await db_session.commit()
    assert (await recovery.lookup(db_session, "unused-link", None, now)).id == user_id
    done = await finish_restore(keep_pending=keep)
    events = await closed_events(db_session)
    if keep:
        assert done.closed == {} == events
        assert (await recovery.lookup(db_session, "unused-link", None, now)).id == user_id
        return
    assert done.closed["recovery_links"] == 1 == events["recovery_links"]
    with pytest.raises(AuthServiceError):
        await recovery.lookup(db_session, "unused-link", None, now)
    left = await db_session.execute(
        select(PasswordRecovery.used_at)
        .where(PasswordRecovery.token_hash == digest_of("used-link"))
        .execution_options(populate_existing=True)
    )
    assert left.scalar_one() == earlier


# --- deleted users -------------------------------------------------------------------


@pytest.mark.parametrize("keep", [False, True])
async def test_a_deleted_user_is_not_purged_at_the_first_start(
    ann: AsyncClient,  # noqa: F811
    ann_user: User,  # noqa: F811
    make_user: MakeUser,
    client_for: ClientFor,
    db_session: AsyncSession,
    keep: bool,
) -> None:
    now = datetime.now(UTC)
    boss = await client_for(await make_user("boss", role="admin"))
    due, later = ann_user, await make_user("bob", role="editor")
    await new_session(ann)
    for user in (due, later):
        await delete(boss, user)
    far = now + timedelta(days=20)
    for user, purge_at in ((due, now - timedelta(days=1)), (later, far)):
        await db_session.execute(
            text("UPDATE user_deletions SET purge_at = :p WHERE user_id = :u"),
            {"p": purge_at, "u": user.id},
        )
    await db_session.commit()

    done = await finish_restore(keep_pending=keep)
    await user_deletion.sweep()
    rows = await db_session.execute(text("SELECT user_id, purge_at FROM user_deletions"))
    left = {row.user_id: row.purge_at for row in rows}
    sessions = await db_session.execute(
        text("SELECT count(*) FROM sessions WHERE owner_id = :u"), {"u": due.id}
    )
    assert left[later.id] == far
    if keep:
        assert done.closed == {} and due.id not in left and sessions.scalar_one() == 0
        return
    assert sessions.scalar_one() == 1
    week = timedelta(days=7)
    assert now + week <= left[due.id] <= datetime.now(UTC) + week
    assert done.closed["purges_postponed"] == 1
    assert (await closed_events(db_session))["purges_postponed"] == 1
    # Then its time is over like any other.
    await user_deletion.sweep(now=now + timedelta(days=8))
    assert await db_session.scalar(text("SELECT count(*) FROM user_deletions")) == 1


# --- who else uses the database ------------------------------------------------------


@pytest.fixture
def own_database(test_database: URL, monkeypatch: pytest.MonkeyPatch) -> Iterator[URL]:
    """Nobody else is connected to it; empty."""
    url = test_database.set(database=f"{test_database.database}_own_{uuid.uuid4().hex[:8]}")
    on_server(test_database, f'CREATE DATABASE "{url.database}"')
    monkeypatch.setattr(get_settings(), "database_url", url.render_as_string(False))
    monkeypatch.setattr(database, "CLOSING_SECONDS", 1.0)
    try:
        yield url
    finally:
        on_server(test_database, f'DROP DATABASE IF EXISTS "{url.database}" WITH (FORCE)')


async def test_a_running_api_is_noticed(own_database: URL) -> None:
    # Its own connections, just closed, are not somebody else's.
    assert await anyio.to_thread.run_sync(database.is_empty)
    await anyio.to_thread.run_sync(database.refuse_other_clients)
    engine = make_engine(poolclass=NullPool)  # as the API makes its own
    other = create_async_engine(own_database, poolclass=NullPool)
    try:
        async with engine.connect() as api, other.connect() as somebody:
            for conn in (api, somebody):
                await conn.execute(text("SELECT 1"))
            with pytest.raises(BackupError) as refused:
                await anyio.to_thread.run_sync(database.refuse_other_clients)
        message = str(refused.value)
        assert "magi (1), unnamed (1)" in message and "'magi' is MAGI itself" in message
        assert "docker compose stop web api" in message
        await anyio.to_thread.run_sync(database.refuse_other_clients)
    finally:
        await engine.dispose()
        await other.dispose()


# --- the step as a whole -------------------------------------------------------------


async def test_each_part_has_its_event_and_all_or_nothing_is_done(
    db_session: AsyncSession,
    make_user: MakeUser,
    client_for: ClientFor,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    c = await client_for(await make_user("ann"))

    async def fails(*_args: Any) -> int:
        raise RuntimeError("no")

    with monkeypatch.context() as patch:
        patch.setattr(recovery, "invalidate_all", fails)
        with pytest.raises(BackupError):
            await finish_restore()
    assert await audited(db_session, "backup.restored") == []
    assert (await c.get(f"{API}/sessions")).status_code == 200

    parts = ("answers", "approved_calls", "session_approvals", "mails", "recovery_links")
    nothing = dict.fromkeys((*parts, "purges_postponed"), 0)
    done = await finish_restore()
    assert done.closed == nothing == await closed_events(db_session)
    assert done.revoked["login_sessions"] == 1
    (whole,) = [
        e for e in await audited(db_session, "backup.restored") if "closed" not in e.details
    ]
    assert (whole.actor_username, whole.details["keep_pending"]) == ("cli", False)
    assert (await c.get(f"{API}/sessions")).status_code == 401


def test_archives_of_every_schema(test_database: URL, monkeypatch: pytest.MonkeyPatch) -> None:
    """The database is at the revision of the archive when this runs, before the migrations. A
    column added to a table it writes fails here: its functions must do without it."""
    url = test_database.set(database=f"{test_database.database}_old_{uuid.uuid4().hex[:8]}")
    ids: dict[str, uuid.UUID] = {}
    known = database.migrations()
    order = sorted(known.ancestors[known.head], key=lambda r: len(known.ancestors[r]))

    async def answer_under_way() -> None:
        now = datetime.now(UTC)
        async with filler(url, ids) as f:
            await current_instance._running_answer(f, now)
            message = {"m": ids["running"]}
            # A step being written, and a write being made.
            await f.conn.execute(
                text(
                    "INSERT INTO message_steps (message_id, step, status, started_at) "
                    "VALUES (:m, 2, 'running', now())"
                ),
                message,
            )
            await f.conn.execute(
                text(
                    "INSERT INTO tool_calls (message_id, step, ordinal, tool, kind, status, "
                    "requested_at) VALUES (:m, 1, 3, 'nik.block', 'write', 'running', now())"
                ),
                message,
            )
            await f.conn.execute(
                text("UPDATE message_runs SET checkpoint = :c"),
                {"c": '{"system": "s", "user_turn": "u", "history": []}'},
            )

    async def closed_here() -> tuple[dict[str, int], list[str]]:
        """What is closed at this revision; nothing is kept."""
        engine = create_async_engine(url, poolclass=NullPool)
        try:
            async with engine.connect() as conn:
                closed = await database.close_pending(conn, "backup.restored")
                if not closed:
                    return closed, []
                states = await conn.execute(
                    text(
                        "SELECT status FROM messages WHERE status = 'streaming' "
                        "UNION ALL SELECT status FROM tool_calls WHERE status = 'running'"
                    )
                )
                found = list(states.scalars())
                await conn.rollback()
                return closed, found
        finally:
            await engine.dispose()

    on_server(test_database, f'CREATE DATABASE "{url.database}"')
    try:
        monkeypatch.setattr(get_settings(), "database_url", url.render_as_string(False))
        command.upgrade(alembic_config(), old_instance.HEAD_OF_0_20)
        asyncio.run(old_instance.fill(url, ids))
        # There were no tools, and nothing resumes an answer of then: nothing to close.
        assert asyncio.run(closed_here())[0] == {}
        command.upgrade(alembic_config(), RESUMABLE_SINCE)
        asyncio.run(answer_under_way())
        for revision in order[order.index(RESUMABLE_SINCE) :]:
            command.upgrade(alembic_config(), revision)
            closed, left = asyncio.run(closed_here())
            assert closed.pop("answers") >= 1 and left == [], revision
            assert closed.pop("approved_calls") == closed.pop("session_approvals") == 0
            assert closed.pop("purges_postponed") == 0
            assert set(closed) in (set(), {"mails", "recovery_links"}), revision
        assert closed, "the current schema has the mails and the links"
    finally:
        on_server(test_database, f'DROP DATABASE IF EXISTS "{url.database}" WITH (FORCE)')
