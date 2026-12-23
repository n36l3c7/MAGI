"""Model knowledge switch, the prompt it selects, and the grounding stored on answers.

Negative cases: a non-owner cannot change the switch, a reader an answer is withheld
from learns nothing of its grounding (list and live channel), and the prompt never
names a collection the asker cannot see."""

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper.models import User
from magi.config import get_settings
from magi.orchestrator import prompt
from tests.conftest import AuthHeaders, ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.helpers import audit_events
from tests.live_helpers import API, live, of, wait_for
from tests.sse_driver import parse_sse
from tests.test_orchestrator_api import KERBEROS, collection
from tests.test_search import make_doc

pytestmark = pytest.mark.integration

LONG = (
    "Kerberoasting requests service tickets encrypted with RC4 for accounts that have a "
    "service principal name, then cracks them offline to recover the password. "
)
LONG_2 = (
    "Investigate the host that issued the burst of requests, check which accounts it "
    "asked for and whether any of them changed their password in the last days. "
)


@pytest.fixture(autouse=True)
def _setup(
    fake_provider: FakeProvider, fake_embedder: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "chat_heartbeat_seconds", 0.05)


async def named(make_user: MakeUser, db: AsyncSession, username: str, **kw: Any) -> User:
    user = await make_user(username, **kw)
    user.display_name = username.capitalize()
    await db.commit()
    return user


async def new_session(c: AsyncClient, **extra: Any) -> dict[str, Any]:
    r = await c.post(
        f"{API}/sessions", json={"title": "Room", "provider": "local", "model": "m", **extra}
    )
    assert r.status_code == 201, r.text
    body: dict[str, Any] = r.json()
    return body


async def invite(owner: AsyncClient, sid: str, user: User, level: str) -> None:
    r = await owner.put(
        f"{API}/sessions/{sid}/members/{user.id}",
        json={"level": level, "acknowledge_personal_sources": True},
    )
    assert r.status_code == 200, r.text


async def ask(c: AsyncClient, sid: str, content: str) -> list[tuple[str, Any]]:
    r = await c.post(f"{API}/sessions/{sid}/messages", json={"content": content})
    assert r.status_code == 200, r.text
    return parse_sse(r.content)


async def listing(c: AsyncClient, sid: str) -> list[dict[str, Any]]:
    r = await c.get(f"{API}/sessions/{sid}/messages")
    assert r.status_code == 200, r.text
    return list(r.json()["items"])


async def stored(db: AsyncSession, sid: str) -> tuple[str | None, bool | None]:
    row = (
        await db.execute(
            text(
                "SELECT grounding, model_knowledge FROM messages WHERE session_id = :s "
                "AND role = 'assistant' ORDER BY seq DESC LIMIT 1"
            ),
            {"s": sid},
        )
    ).one()
    await db.commit()
    return row[0], row[1]


@pytest.fixture
async def editor(make_user: MakeUser, db_session: AsyncSession) -> User:
    return await named(make_user, db_session, "olivia", role="editor")


@pytest.fixture
async def oc(editor: User, client_for: ClientFor) -> AsyncClient:
    return await client_for(editor)


# --- the switch ----------------------------------------------------------------------


async def test_session_default_follows_the_setting(
    oc: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert (await new_session(oc))["model_knowledge"] is True
    monkeypatch.setattr(get_settings(), "model_knowledge_default", False)
    created = await new_session(oc)
    assert created["model_knowledge"] is False
    assert (await new_session(oc, model_knowledge=True))["model_knowledge"] is True
    got = await oc.get(f"{API}/sessions/{created['id']}")
    assert got.json()["model_knowledge"] is False
    listed = (await oc.get(f"{API}/sessions")).json()["items"]
    assert {s["id"]: s["model_knowledge"] for s in listed}[created["id"]] is False


async def test_owner_changes_the_switch_and_it_is_audited(
    oc: AsyncClient, db_session: AsyncSession
) -> None:
    sid = (await new_session(oc))["id"]
    r = await oc.patch(f"{API}/sessions/{sid}", json={"model_knowledge": False})
    assert r.status_code == 200 and r.json()["model_knowledge"] is False
    (event,) = [e for e in await audit_events(db_session, "session.updated")]
    assert event.details["changed"] == ["model_knowledge"]
    assert event.details["model_knowledge"] is False
    # No change, no event.
    r = await oc.patch(f"{API}/sessions/{sid}", json={"model_knowledge": False})
    assert r.status_code == 200
    assert len(await audit_events(db_session, "session.updated")) == 1
    r = await oc.patch(f"{API}/sessions/{sid}", json={"model_knowledge": None})
    assert r.status_code == 422


async def test_a_participant_cannot_change_the_switch(
    oc: AsyncClient,
    make_user: MakeUser,
    client_for: ClientFor,
    db_session: AsyncSession,
) -> None:
    sid = (await new_session(oc))["id"]
    writer = await named(make_user, db_session, "walter")
    await invite(oc, sid, writer, "write")
    wc = await client_for(writer)
    r = await wc.patch(f"{API}/sessions/{sid}", json={"model_knowledge": False})
    assert r.status_code == 403
    assert (await oc.get(f"{API}/sessions/{sid}")).json()["model_knowledge"] is True
    # An outsider does not even see the session.
    outsider = await client_for(await named(make_user, db_session, "otto"))
    r = await outsider.patch(f"{API}/sessions/{sid}", json={"model_knowledge": False})
    assert r.status_code == 404


# --- prompt and grounding ------------------------------------------------------------


@pytest.mark.parametrize(
    ("deltas", "expected"),
    [
        ([LONG, "[S1]\n\n", LONG_2, "[S1]"], "sourced"),
        ([LONG, "\n\n", LONG_2], "none"),
        ([LONG, "[S1]\n\n", LONG_2], "partial"),
        ([LONG, "[S9]"], "none"),  # a label that was never sent
    ],
)
async def test_grounding_is_stored_and_streamed(
    oc: AsyncClient,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    general_id: str,
    deltas: list[str],
    expected: str,
) -> None:
    await make_doc(oc, general_id, KERBEROS, title="Runbook", visibility="shared")
    sid = (await new_session(oc))["id"]
    fake_provider.deltas = list(deltas)
    events = await ask(oc, sid, "kerberoasting detection")
    assert events[-1][0] == "done"
    assert events[-1][1]["grounding"] == expected
    assert await stored(db_session, sid) == (expected, True)
    question, answer = await listing(oc, sid)
    assert answer["grounding"] == expected and answer["model_knowledge"] is True
    assert answer["my_feedback"] is None and answer["feedback_summary"] == {"up": 0, "down": 0}
    assert question["grounding"] is None and question["model_knowledge"] is None


@pytest.mark.parametrize("knowledge", [True, False])
@pytest.mark.parametrize("material", [True, False])
async def test_the_switch_selects_the_prompt(
    oc: AsyncClient,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    general_id: str,
    knowledge: bool,
    material: bool,
) -> None:
    if material:
        await make_doc(oc, general_id, KERBEROS, title="Runbook", visibility="shared")
    sid = (await new_session(oc, model_knowledge=knowledge))["id"]
    fake_provider.deltas = ["Nothing to cite here."]
    question = "kerberoasting detection" if material else "quantum lasagna recipes"
    events = await ask(oc, sid, question)
    sent = fake_provider.requests[-1]
    assert sent.system == prompt.system_prompt(material, knowledge, tools=True)
    assert ("<reference_material>" in sent.messages[-1].content) is material
    assert events[-1][1]["grounding"] == "none"
    assert await stored(db_session, sid) == ("none", knowledge)


async def test_the_flag_of_each_turn_is_kept(
    oc: AsyncClient, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    sid = (await new_session(oc))["id"]
    await ask(oc, sid, "first")
    await oc.patch(f"{API}/sessions/{sid}", json={"model_knowledge": False})
    await ask(oc, sid, "second")
    answers = [m for m in await listing(oc, sid) if m["role"] == "assistant"]
    assert [a["model_knowledge"] for a in answers] == [True, False]
    assert fake_provider.requests[-1].system == prompt.system_prompt(False, False, tools=True)


async def test_a_failed_answer_gets_the_grounding_of_its_saved_text(
    oc: AsyncClient, fake_provider: FakeProvider, db_session: AsyncSession, general_id: str
) -> None:
    await make_doc(oc, general_id, KERBEROS, title="Runbook", visibility="shared")
    sid = (await new_session(oc))["id"]
    fake_provider.deltas = [LONG, "[S1]", "never sent"]
    fake_provider.error_after = 2
    events = await ask(oc, sid, "kerberoasting detection")
    assert events[-1][0] == "error"
    assert await stored(db_session, sid) == ("sourced", True)

    # Failed before any text: no grounding.
    fake_provider.error_after = 0
    await ask(oc, sid, "kerberoasting detection again")
    assert await stored(db_session, sid) == (None, True)


# --- withheld answers ----------------------------------------------------------------


async def test_a_withheld_reader_learns_nothing_of_the_grounding(
    app: Any,
    oc: AsyncClient,
    editor: User,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    general_id: str,
) -> None:
    await make_doc(oc, general_id, KERBEROS, title="Runbook", visibility="shared")
    sid = (await new_session(oc))["id"]
    blind = await named(make_user, db_session, "blind", permissions=["sessions.use"])
    seeing = await named(make_user, db_session, "seeing")
    await invite(oc, sid, blind, "read")
    await invite(oc, sid, seeing, "read")
    fake_provider.deltas = [LONG, "[S1]"]

    async with live(app) as room:
        b = await room.open(sid, await auth_headers(blind))
        s = await room.open(sid, await auth_headers(seeing))
        o = await room.open(sid, await auth_headers(editor))
        events = await ask(oc, sid, "kerberoasting detection")
        assert events[-1][1]["grounding"] == "sourced"
        for call in (b, s, o):
            await wait_for(call, "answer.done")
    assert of(b, "answer.done")[-1]["grounding"] is None
    assert of(s, "answer.done")[-1]["grounding"] == "sourced"
    assert of(o, "answer.done")[-1]["grounding"] == "sourced"

    theirs = (await listing(await client_for(blind), sid))[1]
    assert theirs["redacted"] is True
    assert theirs["grounding"] is None and theirs["model_knowledge"] is None
    assert theirs["my_feedback"] is None and theirs["feedback_summary"] is None
    mine = (await listing(oc, sid))[1]
    assert mine["grounding"] == "sourced" and mine["model_knowledge"] is True


# --- AT Field exclusions in the prompt -----------------------------------------------


async def test_the_prompt_names_only_excluded_collections_the_asker_can_see(
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    general_id: str,
) -> None:
    admin = await named(make_user, db_session, "boss", role="admin")
    ac = await client_for(admin)
    secret = await collection(ac, "SECRETCOLL", ["claude"])
    # Only the owner's personal document: nobody else can see this collection.
    await make_doc(ac, secret, KERBEROS, title="Secret runbook", visibility="personal")
    open_ = await collection(ac, "OPENCOLL", ["claude"])
    await make_doc(ac, open_, KERBEROS, title="Open runbook", visibility="shared")
    sid = (await new_session(ac))["id"]
    r = await ac.put(
        f"{API}/sessions/{sid}/collections",
        json={"collection_ids": [secret, open_, general_id]},
    )
    assert r.status_code == 200, r.text

    # Only a collection holding a shared document is named, even to its owner: a name
    # known only through personal documents would leak into a shared session.
    await ask(ac, sid, "kerberoasting detection")
    system = fake_provider.requests[-1].system or ""
    assert '"OPENCOLL"' in system and "SECRETCOLL" not in system
    assert "left out because they may not be sent" in system

    # A writer who reads shared documents gets the same names.
    writer = await named(
        make_user,
        db_session,
        "walter",
        permissions=["sessions.use", "sessions.collaborate", "documents.read_shared"],
    )
    r = await ac.put(
        f"{API}/sessions/{sid}/members/{writer.id}",
        json={"level": "write", "acknowledge_personal_sources": True},
    )
    assert r.status_code == 200, r.text
    await ask(await client_for(writer), sid, "kerberoasting detection")
    system = fake_provider.requests[-1].system or ""
    assert "SECRETCOLL" not in system and '"OPENCOLL"' in system
    assert system == prompt.system_prompt(False, True, ["OPENCOLL"], tools=True)
    assert "SECRETCOLL" not in str(fake_provider.requests[-1].messages)

    # A writer who sees neither: no AT Field instruction at all.
    blind = await named(
        make_user, db_session, "bea", permissions=["sessions.use", "sessions.collaborate"]
    )
    r = await ac.put(
        f"{API}/sessions/{sid}/members/{blind.id}",
        json={"level": "write", "acknowledge_personal_sources": True},
    )
    assert r.status_code == 200, r.text
    await ask(await client_for(blind), sid, "kerberoasting detection")
    system = fake_provider.requests[-1].system or ""
    assert "SECRETCOLL" not in system and "OPENCOLL" not in system
    assert system == prompt.system_prompt(False, True, tools=True)
