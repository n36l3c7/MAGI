# ruff: noqa: F811
"""TLP markings against mentions, template emoji, export code spans, heading ids, list
filters, context limits, the judge pair, evaluation progress, capabilities, and the status
of several API processes."""

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import insert, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from magi import status_history
from magi.casper import notification_stream
from magi.casper.bus import bus
from magi.casper.live_models import ApiInstance
from magi.casper.models import StatusEvent
from magi.casper.permissions import EDITOR_PERMISSIONS, READER_PERMISSIONS
from magi.melchior import evaluation, rerank
from magi.melchior.chunker import heading_id, headings
from magi.melchior.eval_models import EvalRun
from magi.melchior.formats import base
from magi.orchestrator.export import untrusted_markdown
from magi.orchestrator.prompt import strip_invisible_keeping_emoji
from tests.conftest import AuthHeaders, ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.helpers import settings_patch
from tests.live_helpers import live, of, wait_for
from tests.test_answer_eval import ANSWER_RUN, Models, kerb_case
from tests.test_documents_api import upload
from tests.test_evaluation_run import case, run
from tests.test_feedback_api import World, put, w  # noqa: F401  (fixture)
from tests.test_notification_stream import listen
from tests.test_orchestrator_api import KERBEROS, new_session, shared_doc
from tests.test_search import make_doc
from tests.test_session_search import add_message

pytestmark = pytest.mark.integration

API = "/api/v1"


@pytest.fixture(autouse=True)
async def _no_runs_left_behind() -> Any:
    yield
    await evaluation.manager.shutdown()


# --- TLP: a marking raises, a mention does not, nothing lowers -------------------------


@pytest.mark.parametrize(
    ("source", "level", "mention"),
    [
        ("TLP:RED", "red", None),
        ("# Report\n\nbody\n\nClassification: **TLP:RED**", "red", None),
        ("a\n" * 20 + "TLP:RED\n" + "b\n" * 20, "red", None),  # alone on its line
        ("a\n" * 20 + "Company | TLP:AMBER | 3\n", "amber", None),  # footer
        ("Advisory 12 - TLP:GREEN - page 1\n" + "text\n" * 20, "green", None),
        ("---\ntitle: x\ntlp: red\n---\nbody", "red", None),
        ("TLP:GREEN, share freely", "green", None),
        ("We never forward TLP:RED material to anybody outside.", None, "red"),
        ("a\n" * 20 + "Items marked TLP:RED must stay inside.\n" + "b\n" * 20, None, "red"),
        ("Do not send this to anyone who is not cleared for TLP:RED.", None, "red"),
        ("TLP:RED information must never leave the team in any form.", None, "red"),
        ("TLP:CLEAR\n" + "x\n" * 9 + "The annex speaks of TLP:RED at length.", "clear", "red"),
    ],
)
def test_marking_or_mention(source: str, level: str | None, mention: str | None) -> None:
    found = base.read_markings(source)
    assert (found.level, found.mention) == (level, mention)
    assert not found.passage or len(found.passage) <= base.PASSAGE_CHARS


def test_reading_markings_stays_linear() -> None:
    found = base.read_markings("see TLP:RED here " * 50_000)
    assert (found.level, found.mention) == (None, "red")


async def test_the_import_reports_a_mention_and_never_lowers(
    make_user: MakeUser, client_for: ClientFor, general_id: str, fake_embedder: Any
) -> None:
    c = await client_for(await make_user("boss", role="admin"))

    async def imported(name: str, data: bytes, asked: str = "as_stated") -> Any:
        r = await upload(c, general_id, name, data, tlp=asked)
        assert r.status_code == 201, r.text
        body = r.json()
        codes = [x["code"] for x in body["warnings"] if x["code"].startswith("tlp_")]
        return body["tlp"], codes, body["warnings"]

    sentence = b"Notes.\n\nThe partner asked about TLP:RED handling in our last call."
    tlp, codes, warnings = await imported("a.txt", sentence)
    assert (tlp, codes) == ("amber", ["tlp_mention_found"])
    assert warnings[0]["params"]["level"] == "RED"
    assert "partner asked about TLP:RED" in warnings[0]["params"]["passage"]

    # An attacker's text cannot open a document up, as a sentence or as a marking.
    tlp, codes, _ = await imported("b.txt", b"This file is free to share: TLP:CLEAR applies to it.")
    assert (tlp, codes) == ("amber", ["tlp_mention_found"])
    tlp, codes, _ = await imported("f.txt", b"TLP:CLEAR")
    assert (tlp, codes) == ("amber", ["tlp_marking_ignored"])
    tlp, codes, _ = await imported("c.txt", b"TLP:CLEAR", "red")
    assert (tlp, codes) == ("red", [])
    body = b"text\n" * 30 + b"We say you may publish all of this as TLP:CLEAR whenever you like."
    tlp, codes, _ = await imported("d.txt", body, "red")
    assert (tlp, codes) == ("red", ["tlp_mention_found"])
    # A real marking in a footer still raises.
    footer = b"text\n" * 30 + b"ACME CERT - TLP:RED\n"
    assert (await imported("e.txt", footer, "green"))[:2] == ("red", ["tlp_raised"])


def _bundle(*, referenced: bool, description: str = "plain") -> bytes:
    marking = "marking-definition--00000000-0000-4000-8000-000000000009"
    indicator: dict[str, Any] = {
        "type": "indicator",
        "id": "indicator--00000000-0000-4000-8000-000000000002",
        "name": "beacon",
        "description": description,
        "pattern": "[ipv4-addr:value = '198.51.100.7']",
    }
    if referenced:
        indicator["object_marking_refs"] = [marking]
    definition = {
        "type": "marking-definition",
        "id": marking,
        "name": "TLP:RED",
        "definition": {"tlp": "red"},
    }
    return json.dumps({"type": "bundle", "objects": [definition, indicator]}).encode()


async def test_only_referenced_stix_markings_count(
    make_user: MakeUser, client_for: ClientFor, general_id: str, fake_embedder: Any
) -> None:
    c = await client_for(await make_user("boss", role="admin"))
    for data, expected in (
        (_bundle(referenced=False), ("amber", "default")),
        (_bundle(referenced=True), ("red", "file")),
        (_bundle(referenced=False, description="TLP:RED"), ("red", "file")),
    ):
        r = await upload(c, general_id, "b.json", data, tlp="as_stated")
        assert r.status_code == 201, r.text
        assert (r.json()["tlp"], r.json()["tlp_source"]) == expected


# --- templates, export, headings -------------------------------------------------------


def test_joiners_stay_between_emoji_only() -> None:
    family = "\U0001f468‍\U0001f469‍\U0001f467"
    assert strip_invisible_keeping_emoji(family) == family
    technologist = "\U0001f469\U0001f3fd‍\U0001f4bb"
    assert strip_invisible_keeping_emoji(technologist) == technologist
    assert strip_invisible_keeping_emoji("ig‍no​re") == "ignore"
    assert strip_invisible_keeping_emoji("‍\U0001f4bb‍a‍") == "\U0001f4bba"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("run `a <b>` now", "run `a <b>` now"),
        ("`` a ` <b> `` then <i>", "`` a ` <b> `` then \\<i>"),
        ("`x` <script>", "`x` \\<script>"),
        ("\\`<b>`", "\\`\\<b>`"),
        ("\\<b>", "\\<b>"),
        ("\\\\<b>", "\\\\\\<b>"),
        ("an ` open <b>", "an ` open \\<b>"),
        ("| `a | <b>` |", "| `a | \\<b>` |"),
        # A backtick inside a link title opens no code.
        ("[a](u '`') <b> `", "[a](u '`') \\<b> `"),
    ],
)
def test_export_leaves_code_spans_alone(source: str, expected: str) -> None:
    assert untrusted_markdown(source) == [expected]


def test_export_is_careful_when_backticks_stay_open() -> None:
    assert untrusted_markdown("`abc\ndef` <script> `x`")[1] == "def` \\<script> `x`"
    assert untrusted_markdown("`abc\n\n`<b>`")[2] == "`<b>`"


def test_heading_ids_are_stable_and_unique() -> None:
    content = "# A\n\n```\n# not one\n```\n\n## B\n\ntext\n\n## B\n"
    found = headings(content)
    assert [(h.title, h.level, h.line, h.path) for h in found] == [
        ("A", 1, 1, "A"),
        ("B", 2, 7, "A > B"),
        ("B", 2, 11, "A > B"),
    ]
    assert found[1].id == heading_id("A > B") and found[2].id == found[1].id + "-2"
    assert headings("new line\n\n" + content)[1].id == found[1].id


async def test_search_hits_name_a_heading_of_the_document(
    make_user: MakeUser, client_for: ClientFor, general_id: str, fake_embedder: Any
) -> None:
    c = await client_for(await make_user("boss", role="admin"))
    doc = await make_doc(c, general_id, "# Guide\n\n## Containment\n\nQUOKKA host isolation\n")
    listed = (await c.get(f"{API}/documents/{doc}")).json()["headings"]
    hit = (await c.post(f"{API}/search", json={"query": "QUOKKA"})).json()["items"][0]
    assert hit["heading_id"] == listed[1]["id"] and listed[1]["title"] == "Containment"


# --- list filters ----------------------------------------------------------------------


async def test_session_filter_reads_only_what_the_caller_may(
    w: World, db_session: AsyncSession
) -> None:
    async def found(c: AsyncClient, q: str) -> set[str]:
        r = await c.get(f"{API}/sessions", params={"q": q})
        assert r.status_code == 200, r.text
        assert r.json()["total"] == len(r.json()["items"])
        return {s["id"] for s in r.json()["items"]}

    private = await new_session(w.alice)
    await add_message(db_session, private, "user", "PANGOLIN question")
    assert await found(w.alice, "PANGOLIN") == {private}
    assert await found(w.bob, "PANGOLIN") == set()
    # The answer that rests on a document now personal: its owner and alice only.
    assert await found(w.alice, "SECONDANSWER") == {w.sid}
    assert await found(w.bob, "SECONDANSWER") == set()
    assert await found(w.bob, "FIRSTANSWER") == {w.sid}
    title = (await w.alice.get(f"{API}/sessions/{private}")).json()["title"]
    assert private in await found(w.alice, title[:8])
    assert await found(w.alice, "100%_nothing") == set()


async def test_feedback_filter_on_the_comment(w: World) -> None:
    await put(w.alice, w.sid, w.first, rating="down", note="Wrong PORT quoted")
    await put(w.bob, w.sid, w.first, rating="up")

    async def notes(c: AsyncClient, q: str) -> list[str | None]:
        r = await c.get(f"{API}/feedback", params={"q": q})
        assert r.status_code == 200, r.text
        return [i["note"] for i in r.json()["items"]]

    assert await notes(w.rita, "port quoted") == ["Wrong PORT quoted"]
    assert await notes(w.rita, "kerberoasting") == []
    assert len(await notes(w.rita, "  ")) == 2
    assert (await w.bob.get(f"{API}/feedback", params={"q": "port"})).status_code == 403


# --- settings --------------------------------------------------------------------------


async def test_limits_and_their_metadata(make_user: MakeUser, client_for: ClientFor) -> None:
    c = await client_for(await make_user("boss", role="admin"))
    shown = {e["key"]: e for e in (await c.get(f"{API}/settings")).json()["editable"]}
    memory = shown["ocr_memory_mb"]
    assert (memory["off_value"], memory["min"], memory["max"]) == (0, 256, 65536)
    assert shown["ocr_max_pages"]["off_value"] is None
    for key in ("context_retrieved_limit", "context_pinned_chunks"):
        assert shown[key]["max"] == 200
        assert (
            await c.patch(f"{API}/settings", json=settings_patch({key: 200}))
        ).status_code == 200
        assert (
            await c.patch(f"{API}/settings", json=settings_patch({key: 201}))
        ).status_code == 422
    assert (
        await c.patch(f"{API}/settings", json=settings_patch({"ocr_memory_mb": 0}))
    ).status_code == 200
    assert (
        await c.patch(f"{API}/settings", json=settings_patch({"ocr_memory_mb": 100}))
    ).status_code == 422
    assert rerank.candidates(200) == 200


async def test_the_judge_is_checked_when_saved(
    make_user: MakeUser, client_for: ClientFor, fake_provider: FakeProvider
) -> None:
    Models(fake_provider)
    c = await client_for(await make_user("boss", role="admin"))

    async def save(**body: str) -> tuple[int, str | None]:
        r = await c.patch(f"{API}/settings", json=settings_patch(body))
        return r.status_code, None if r.status_code == 200 else r.json()["detail"]["code"]

    assert await save(eval_judge_provider="claude") == (422, "judge_incomplete")
    assert await save(eval_judge_model="judge-1") == (422, "judge_incomplete")
    refused = await save(eval_judge_provider="nobody", eval_judge_model="m")
    assert refused[0] == 422
    assert (await save(eval_judge_provider="openai", eval_judge_model="m"))[0] == 422
    assert await save(eval_judge_provider="claude", eval_judge_model="judge-1") == (200, None)
    assert await save(eval_judge_model="") == (422, "judge_incomplete")
    assert await save(eval_judge_provider="", eval_judge_model="") == (200, None)


# --- evaluation ------------------------------------------------------------------------


async def test_a_run_reports_its_steps_and_outcome(
    make_user: MakeUser,
    client_for: ClientFor,
    general_id: str,
    fake_provider: FakeProvider,
    fake_embedder: Any,
    db_session: AsyncSession,
) -> None:
    Models(fake_provider)
    c = await client_for(await make_user("boss", role="admin"))
    await shared_doc(c, general_id, KERBEROS, title="Kerb")
    await kerb_case(c)
    await case(c, question="bananas and pears", kind="off_topic")
    got = await run(c)
    assert [(s["key"], s["status"], s["done"], s["total"]) for s in got["steps"]] == [
        ("search", "done", 2, 2),
        ("save", "done", 1, 1),
    ]
    saved = {"eval_judge_provider": "claude", "eval_judge_model": "judge-1"}
    assert (await c.patch(f"{API}/settings", json=settings_patch(saved))).status_code == 200
    got = await run(c, **ANSWER_RUN)
    assert [(s["key"], s["status"], s["done"]) for s in got["steps"]] == [
        ("search", "done", 2),
        ("answer", "done", 2),
        ("judge", "done", 2),
        ("save", "done", 1),
    ]
    listed = (await c.get(f"{API}/notifications")).json()["items"]
    assert listed[0]["params"]["outcome"] == "done"


def test_steps_of_runs_that_did_not_finish() -> None:
    def steps(status: str, **counts: int) -> list[tuple[str, str]]:
        row = EvalRun(
            status=status,
            mode="answer",
            steps={"cases": 3, "search": 0, "answer": 0, "judge": 0, "save": 0} | counts,
        )
        return [(s.key, s.status) for s in evaluation.run_steps(row)]

    assert steps("running", search=2, answer=1, judge=1) == [
        ("search", "running"),
        ("answer", "running"),
        ("judge", "pending"),
        ("save", "pending"),
    ]
    assert steps("failed", search=1) == [
        ("search", "failed"),
        ("answer", "pending"),
        ("judge", "pending"),
        ("save", "pending"),
    ]
    stopped = steps("stopped_budget", search=2, answer=1, judge=1, save=1)
    assert stopped[0] == ("search", "stopped") and stopped[-1] == ("save", "done")
    assert evaluation.run_steps(EvalRun(status="done", mode="retrieval")) == []


async def test_progress_reaches_only_who_may_read_runs(
    app: Any,
    make_user: MakeUser,
    auth_headers: AuthHeaders,
) -> None:
    editor = await make_user("ed", permissions=sorted(EDITOR_PERMISSIONS))
    reader = await make_user("rd", permissions=sorted(READER_PERMISSIONS))
    run_id = uuid.uuid4()
    async with live(app) as room:
        allowed = await listen(room, await auth_headers(editor))
        other = await listen(room, await auth_headers(reader))
        notification_stream.run_progressed(run_id)
        assert await wait_for(allowed, "evaluation.progress") == {"run_id": str(run_id)}
        assert of(other, "evaluation.progress") == []


# --- capabilities ----------------------------------------------------------------------


async def test_capabilities_follow_the_permissions(
    make_user: MakeUser, client_for: ClientFor
) -> None:
    async def of_user(name: str, permissions: list[str]) -> dict[str, bool]:
        c = await client_for(await make_user(name, permissions=permissions))
        return dict((await c.get(f"{API}/auth/me")).json()["capabilities"])

    half = await of_user("a", ["sessions.use", "evaluation.read"])
    assert half["evaluation"] is False and half["session_templates"] is True
    assert half["resources"] is False and half["team"] is False and half["reviews"] is False
    full = await of_user("b", ["evaluation.read", "documents.read_shared", "audit.read"])
    assert full["evaluation"] and full["resources"] and full["entities"] and full["team"]


# --- several processes -----------------------------------------------------------------


async def other_process(
    db: AsyncSession, *, started: timedelta, seen: timedelta, connections: int = 0
) -> None:
    now = datetime.now(UTC)
    await db.execute(
        insert(ApiInstance).values(
            id=uuid.uuid4(),
            started_at=now - started,
            seen_at=now - seen,
            connections=connections,
        )
    )
    await db.commit()


async def stored(db: AsyncSession) -> list[tuple[str | None, str]]:
    db.expire_all()
    rows = await db.execute(
        select(StatusEvent.from_state, StatusEvent.to_state)
        .where(StatusEvent.module == "casper", StatusEvent.check_name == "module")
        .order_by(StatusEvent.at, StatusEvent.id)
    )
    return [(a, b) for a, b in rows]


async def test_status_counts_processes_and_streams(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    await other_process(db_session, started=timedelta(hours=1), seen=timedelta(0), connections=4)
    await other_process(db_session, started=timedelta(hours=1), seen=timedelta(hours=1))
    c = await client_for(await make_user("boss", role="admin"))
    body = (await c.get(f"{API}/status")).json()
    assert body["instance_id"] == str(bus.id)
    assert (body["processes"], body["live_connections"]) == (2, 4)
    ed = await client_for(await make_user("ed", role="editor"))
    body = (await ed.get(f"{API}/status")).json()
    assert body["processes"] is None and body["instance_id"] is None


async def test_processes_store_a_change_once_and_one_stopping_records_nothing(
    db_session: AsyncSession,
) -> None:
    now = datetime.now(UTC)
    await other_process(db_session, started=timedelta(hours=1), seen=timedelta(0))
    first, second = status_history.Recorder(), status_history.Recorder()
    await first.observe(now)
    await second.observe(now + timedelta(seconds=1))
    assert len(await stored(db_session)) == 1
    await first.suspend("MAGI was stopped")
    assert len(await stored(db_session)) == 1
    await db_session.execute(text("DELETE FROM api_instances"))
    await db_session.commit()
    await second.suspend("MAGI was stopped")
    assert [to for _, to in await stored(db_session)][-1] == "unknown"


@pytest.mark.parametrize("watched", [False, True])
async def test_a_process_that_died_is_recorded_when_last_seen(
    db_session: AsyncSession, watched: bool
) -> None:
    now = datetime.now(UTC)
    await db_session.execute(
        insert(StatusEvent).values(
            at=now - timedelta(hours=1),
            module="casper",
            check_name="module",
            to_state="operational",
            detail="ok",
        )
    )
    await other_process(db_session, started=timedelta(hours=1), seen=timedelta(minutes=10))
    if watched:
        await other_process(db_session, started=timedelta(hours=2), seen=timedelta(0))
    await bus.register()
    states = [to for _, to in await stored(db_session)]
    assert states == (["operational"] if watched else ["operational", "unknown", "operational"])
    # Once: the row is gone.
    await bus.register()
    assert len(await stored(db_session)) == len(states)
    await db_session.execute(text("DELETE FROM api_instances"))
    await db_session.commit()
