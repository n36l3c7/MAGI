"""Markdown export of sessions and documents: the reader's view, nothing more.

Rule 1 (visibility): a withheld answer, an unreadable source or a personal document of
someone else never leaves in a file. Rule 3: titles are data. Rule 5: every export is
audited without content.
"""

import re
import uuid
from datetime import timedelta
from typing import Any
from urllib.parse import unquote

import pytest
import yaml
from httpx import AsyncClient, Response
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncSession

from magi import db as magi_db
from magi.casper.clock import FakeClock
from magi.orchestrator.export import untrusted_markdown
from tests.conftest import ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.helpers import audit_events
from tests.test_disclosure_rules import pin, share
from tests.test_orchestrator_api import KERBEROS, ask, new_session, shared_doc
from tests.test_search import make_doc

pytestmark = pytest.mark.integration

API = "/api/v1"


@pytest.fixture
async def alice(make_user: MakeUser, client_for: ClientFor, fake_embedder: Any) -> AsyncClient:
    return await client_for(await make_user("alice", role="editor"))


@pytest.fixture
async def bob(make_user: MakeUser, client_for: ClientFor) -> AsyncClient:
    return await client_for(await make_user("bob", role="editor"))


@pytest.fixture
async def carol(make_user: MakeUser, client_for: ClientFor, fake_embedder: Any) -> AsyncClient:
    return await client_for(await make_user("carol", role="editor"))


async def export(c: AsyncClient, sid: str, **params: Any) -> Response:
    return await c.get(f"{API}/sessions/{sid}/export", params={"format": "markdown", **params})


def front_matter(body: str) -> dict[str, Any]:
    lines = body.split("\n")
    assert lines[0] == "---"
    end = lines.index("---", 1)
    data = yaml.safe_load("\n".join(lines[1:end]))
    assert isinstance(data, dict)
    return data


# --- session export ------------------------------------------------------------------


async def test_owner_gets_the_whole_session_with_sources(
    alice: AsyncClient, general_id: str, fake_provider: FakeProvider
) -> None:
    did = await shared_doc(alice, general_id, KERBEROS, title="Kerberos runbook", tlp="green")
    sid = await new_session(alice)
    await pin(alice, sid, did)
    fake_provider.deltas = ["The answer [S1]."]
    await ask(alice, sid, "how to stop kerberoasting?")

    r = await export(alice, sid)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "text/markdown; charset=utf-8"
    assert r.headers["content-disposition"].startswith("attachment; filename=")
    body = r.text
    assert body.startswith("# Triage\n")
    for needle in (
        "- Owner: ",
        "- Model: llama3 (local)",
        "- Exported: ",
        "- TLP: GREEN",
        "## Domanda 1",
        "> how to stop kerberoasting?",
        "## Risposta 1",
        "The answer [S1].",
        "### Fonti",
        "Kerberos runbook",
        "v1",
        "General",
        "TLP:GREEN",
        "## Documenti usati",
    ):
        assert needle in body, needle

    plain = (await export(alice, sid, sources="false")).text
    assert "The answer [S1]." in plain
    assert "### Fonti" not in plain and "Kerberos runbook" not in plain
    assert "- TLP: GREEN" in plain and "## Documenti usati" not in plain


async def test_stranger_gets_the_same_404_as_for_an_unknown_session(
    alice: AsyncClient, bob: AsyncClient, fake_provider: FakeProvider
) -> None:
    sid = await new_session(alice)
    await ask(alice, sid, "secret question")
    missing = await export(bob, str(uuid.uuid4()))
    private = await export(bob, sid)
    assert private.status_code == missing.status_code == 404
    assert private.json() == missing.json()
    assert "secret question" not in private.text


async def test_unsupported_format_is_422(
    alice: AsyncClient, general_id: str, fake_provider: FakeProvider
) -> None:
    sid = await new_session(alice)
    r = await alice.get(f"{API}/sessions/{sid}/export", params={"format": "pdf"})
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "unsupported_format")
    did = await shared_doc(alice, general_id, "x", title="D")
    r = await alice.get(f"{API}/documents/{did}/export", params={"format": "html"})
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "unsupported_format")


async def test_withheld_answer_is_one_line_and_leaks_nothing(
    alice: AsyncClient,
    bob: AsyncClient,
    carol: AsyncClient,
    general_id: str,
    fake_provider: FakeProvider,
) -> None:
    team = await shared_doc(alice, general_id, KERBEROS + " TEAMDOC", title="TeamVisibleTitle")
    sid = await new_session(alice)
    await pin(alice, sid, team)
    fake_provider.deltas = ["FIRSTANSWER [S1]."]
    await ask(alice, sid, "first question kerberoasting")
    carols = await shared_doc(carol, general_id, KERBEROS + " CAROLDOC", title="CarolSecretTitle")
    await pin(alice, sid, team, "excluded")
    await pin(alice, sid, carols)
    fake_provider.deltas = ["SECONDANSWER [S1]."]
    await ask(alice, sid, "second question kerberoasting")
    await share(alice, sid)
    assert (
        await carol.patch(f"{API}/documents/{carols}", json={"visibility": "personal"})
    ).status_code == 200

    r = await export(bob, sid)
    assert r.status_code == 200, r.text
    body = r.text
    assert "FIRSTANSWER" in body and "TeamVisibleTitle" in body
    assert "_Answer withheld: it used material you cannot read._" in body
    assert "SECONDANSWER" not in body and "CarolSecretTitle" not in body
    assert carols not in body and "CAROLDOC" not in body
    # The withheld answer carries no model, tokens or time: only the fixed line.
    tail = body.split("## Risposta 2\n")[-1].split("## Documenti usati")[0]
    assert tail.strip() == "_Answer withheld: it used material you cannot read._"
    # The owner reads her session in full.
    assert "SECONDANSWER" in (await export(alice, sid)).text


async def test_a_source_made_personal_after_the_answer_disappears_for_others(
    alice: AsyncClient, bob: AsyncClient, general_id: str, fake_provider: FakeProvider
) -> None:
    did = await shared_doc(alice, general_id, KERBEROS, title="LaterPersonalTitle")
    sid = await new_session(alice)
    await pin(alice, sid, did)
    fake_provider.deltas = ["ANSWER [S1]."]
    await ask(alice, sid, "question kerberoasting")
    await share(alice, sid)
    before = (await export(bob, sid)).text
    assert "LaterPersonalTitle" in before
    assert (
        await alice.patch(f"{API}/documents/{did}", json={"visibility": "personal"})
    ).status_code == 200
    after = (await export(bob, sid)).text
    # Her own personal documents were acknowledged on sharing: the answer stays, the
    # source of someone else's view does not.
    assert "ANSWER [S1]." in after
    assert "LaterPersonalTitle" not in after and did not in after
    assert "### Fonti" not in after and "## Documenti usati" not in after
    assert "LaterPersonalTitle" in (await export(alice, sid)).text


async def test_tlp_is_the_strictest_of_the_readable_cited_documents(
    alice: AsyncClient, bob: AsyncClient, general_id: str, fake_provider: FakeProvider
) -> None:
    green = await shared_doc(alice, general_id, KERBEROS + " GREENDOC", title="G", tlp="green")
    red = await make_doc(
        alice, general_id, KERBEROS + " REDDOC", title="R", visibility="personal", tlp="red"
    )
    sid = await new_session(alice)
    await pin(alice, sid, green)
    await pin(alice, sid, red)
    fake_provider.deltas = ["Both [S1] [S2]."]
    await ask(alice, sid, "question kerberoasting")
    await share(alice, sid)
    assert "- TLP: RED" in (await export(alice, sid)).text
    seen = (await export(bob, sid)).text
    assert "- TLP: GREEN" in seen and "RED" not in seen


async def test_no_cited_document_means_no_tlp(
    alice: AsyncClient, fake_provider: FakeProvider
) -> None:
    sid = await new_session(alice)
    await ask(alice, sid, "hello")
    assert "- TLP: none" in (await export(alice, sid)).text


async def test_failed_and_stopped_answers_are_flagged(
    alice: AsyncClient, db_session: AsyncSession, fake_provider: FakeProvider
) -> None:
    sid = await new_session(alice)
    for seq, role, status, kind in (
        (1, "user", "complete", None),
        (2, "assistant", "error", "provider_down"),
        (3, "user", "complete", None),
        (4, "assistant", "cancelled", None),
    ):
        author = "owner_id" if role == "user" else "NULL"
        kind_sql = f"'{kind}'" if kind else "NULL"
        await db_session.execute(
            text(
                "INSERT INTO messages (id, session_id, seq, role, author_id, content, status,"  # noqa: S608
                f" error_kind, created_at, updated_at) SELECT :id, :sid, {seq}, '{role}',"
                f" {author}, 'partial', '{status}', {kind_sql}, now(), now()"
                " FROM sessions WHERE id = :sid"
            ),
            {"id": uuid.uuid4(), "sid": sid},
        )
    await db_session.commit()
    body = (await export(alice, sid)).text
    assert "_Answer failed (provider_down)._" in body
    assert "_Answer stopped before completion._" in body


async def test_filename_is_ascii_safe_with_a_non_ascii_title(
    alice: AsyncClient, fake_provider: FakeProvider
) -> None:
    sid = await new_session(alice)
    title = "Rapporto è ünïcode 日本/x"
    assert (await alice.patch(f"{API}/sessions/{sid}", json={"title": title})).status_code == 200
    r = await export(alice, sid)
    header = r.headers["content-disposition"]
    header.encode("ascii")
    assert header.startswith('attachment; filename="')
    assert "/" not in header.split("filename*=")[0].split('filename="')[1]
    star = header.split("filename*=UTF-8''")[1]
    assert unquote(star) == "Rapporto è ünïcode 日本 x.md"
    assert r.text.startswith("# Rapporto è ünïcode 日本/x\n")


async def test_hostile_session_title_cannot_forge_structure(
    alice: AsyncClient, fake_provider: FakeProvider
) -> None:
    sid = await new_session(alice)
    await alice.patch(f"{API}/sessions/{sid}", json={"title": "x\n## Domanda\n[l](http://e)"})
    await ask(alice, sid, "q\n## Risposta\nforged")
    body = (await export(alice, sid)).text
    lines = body.split("\n")
    assert lines[0] == r"# x \#\# Domanda \[l\]\(http://e\)"
    assert [line for line in lines if line.startswith("#")] == [
        lines[0],
        "## Domanda 1",
        "## Risposta 1",
    ]


async def test_export_is_audited_and_marked_personal_while_private(
    alice: AsyncClient, bob: AsyncClient, db_session: AsyncSession, fake_provider: FakeProvider
) -> None:
    sid = await new_session(alice)
    await ask(alice, sid, "audited question text")
    await export(alice, sid, sources="false")
    await share(alice, sid)
    await export(bob, sid)
    events = [e for e in await audit_events(db_session, "session.exported") if e.target_id == sid]
    seen = {(e.details["format"], e.details["sources"], e.details["personal"]) for e in events}
    assert len(events) == 2
    assert seen == {("markdown", False, True), ("markdown", True, False)}
    assert "audited question text" not in str([e.details for e in events])
    actors = {str(e.actor_id) for e in events}
    assert len(actors) == 2


async def test_query_count_does_not_grow_with_the_session(
    alice: AsyncClient, db_session: AsyncSession, fake_provider: FakeProvider
) -> None:
    async def fill(sid: str, pairs: int) -> None:
        await db_session.execute(
            text(
                "INSERT INTO messages (id, session_id, seq, role, author_id, content, status,"
                " created_at, updated_at) SELECT gen_random_uuid(), :sid, g * 2 + r.k, r.role,"
                " CASE WHEN r.role = 'user' THEN s.owner_id END, 'text ' || g, 'complete',"
                " now(), now() FROM generate_series(1, :n) g, sessions s,"
                " (VALUES ('user', -1), ('assistant', 0)) AS r(role, k) WHERE s.id = :sid"
            ),
            {"sid": sid, "n": pairs},
        )
        await db_session.commit()

    async def counted(sid: str) -> tuple[int, Response]:
        statements: list[str] = []

        def hook(*args: Any) -> None:
            statements.append(str(args[2]))

        engine = magi_db.get_engine().sync_engine
        event.listen(engine, "before_cursor_execute", hook)
        try:
            r = await export(alice, sid)
        finally:
            event.remove(engine, "before_cursor_execute", hook)
        return len(statements), r

    small, big = await new_session(alice), await new_session(alice)
    await fill(small, 5)
    await fill(big, 1000)
    few, r1 = await counted(small)
    many, r2 = await counted(big)
    assert r1.status_code == r2.status_code == 200
    assert r2.text.count("\n## Domanda ") == 1000 and "\n## Domanda 1000\n" in r2.text
    assert many == few


# --- document export -----------------------------------------------------------------


async def test_document_export_front_matter_and_content(
    alice: AsyncClient, general_id: str
) -> None:
    did = await make_doc(
        alice, general_id, "# Heading\nbody 10.0.0.1", title="Runbook", tags=["a", "b"], tlp="red"
    )
    r = await alice.get(f"{API}/documents/{did}/export", params={"format": "markdown"})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "text/markdown; charset=utf-8"
    assert r.headers["content-disposition"].startswith('attachment; filename="Runbook.md"')
    meta = front_matter(r.text)
    assert meta["title"] == "Runbook" and meta["collection"] == "General"
    assert meta["tags"] == ["a", "b"] and meta["tlp"] == "TLP:RED"
    assert meta["version"] == 1 and meta["source"] == "native"
    assert meta["visibility"] == "personal" and meta["text_source"] == "native"
    assert set(meta) >= {"type", "updated_at"}
    assert r.text.endswith("---\n\n# Heading\nbody 10.0.0.1\n")


async def test_document_export_of_a_past_version(alice: AsyncClient, general_id: str) -> None:
    did = await make_doc(alice, general_id, "first text", title="Versions")
    assert (
        await alice.put(f"{API}/documents/{did}/content", json={"content": "second text"})
    ).status_code == 200
    url = f"{API}/documents/{did}/export"
    current = await alice.get(url)
    assert front_matter(current.text)["version"] == 2 and "second text" in current.text
    past = await alice.get(url, params={"version": 1})
    assert front_matter(past.text)["version"] == 1
    assert "first text" in past.text and "second text" not in past.text
    gone = await alice.get(url, params={"version": 9})
    assert (gone.status_code, gone.json()["detail"]["code"]) == (404, "version_not_found")


async def test_document_visibility_rule_and_identical_404(
    alice: AsyncClient, bob: AsyncClient, general_id: str, db_session: AsyncSession
) -> None:
    personal = await make_doc(
        alice, general_id, "PERSONALTEXT", title="Mine", visibility="personal"
    )
    shared = await shared_doc(alice, general_id, "SHAREDTEXT", title="Ours")
    assert (await alice.get(f"{API}/documents/{personal}/export")).status_code == 200
    assert "SHAREDTEXT" in (await bob.get(f"{API}/documents/{shared}/export")).text
    hidden = await bob.get(f"{API}/documents/{personal}/export")
    unknown = await bob.get(f"{API}/documents/{uuid.uuid4()}/export")
    assert hidden.status_code == unknown.status_code == 404
    assert hidden.json() == unknown.json() and "PERSONALTEXT" not in hidden.text
    # A reader without document permissions is refused like for reading.
    events = await audit_events(db_session, "document.exported")
    assert len(events) == 2
    assert {(e.target_id, e.details["personal"], e.details["version"]) for e in events} == {
        (personal, True, 1),
        (shared, False, 1),
    }
    assert "PERSONALTEXT" not in str([e.details for e in events])


async def test_document_without_read_permission_is_refused(
    make_user: MakeUser, client_for: ClientFor, alice: AsyncClient, general_id: str
) -> None:
    did = await shared_doc(alice, general_id, "x", title="D")
    nobody = await client_for(await make_user("nobody", permissions=["sessions.use"]))
    assert (await nobody.get(f"{API}/documents/{did}/export")).status_code == 403


async def test_hostile_document_title_cannot_break_the_front_matter(
    alice: AsyncClient, general_id: str
) -> None:
    title = 'x"\n---\n# pwn: yes\n\u2028tlp: "green" #'
    did = await make_doc(alice, general_id, "body", title=title, tags=['t"\n---', "# c"])
    r = await alice.get(f"{API}/documents/{did}/export")
    assert r.status_code == 200
    meta = front_matter(r.text)
    assert meta["title"] == title.strip()
    assert len(meta["tags"]) == 2 and all("\n" not in t for t in meta["tags"])
    assert meta["tlp"] == "TLP:AMBER"
    lines = r.text.split("\n")
    assert lines.index("---", 1) == 11 and lines[12] == ""
    assert lines.count("---") == 2 and "# pwn: yes" not in lines


async def test_soft_deleted_own_document_exports_like_reading_it(
    alice: AsyncClient, bob: AsyncClient, general_id: str
) -> None:
    did = await shared_doc(alice, general_id, "DELETEDTEXT", title="Gone")
    assert (await alice.delete(f"{API}/documents/{did}")).status_code == 204
    assert "DELETEDTEXT" in (await alice.get(f"{API}/documents/{did}/export")).text
    assert (await bob.get(f"{API}/documents/{did}/export")).status_code == 404


# --- second read: usage counts, TLP over the whole context, untrusted answers ---------


async def test_usage_counts_only_answers_the_reader_may_see(
    alice: AsyncClient,
    bob: AsyncClient,
    carol: AsyncClient,
    general_id: str,
    fake_provider: FakeProvider,
    clock: FakeClock,
) -> None:
    """A withheld answer citing a readable document adds nothing to that document's
    counts or last use, in ``/sources`` and in the export footer."""
    team = await shared_doc(alice, general_id, KERBEROS + " TEAMDOC", title="TeamTitle")
    sid = await new_session(alice)
    await pin(alice, sid, team)
    fake_provider.deltas = ["FIRST [S1]."]
    await ask(alice, sid, "first question kerberoasting")
    first_at = clock.now()
    clock.advance(timedelta(hours=1))
    carols = await shared_doc(carol, general_id, KERBEROS + " CAROLDOC", title="CarolTitle")
    await pin(alice, sid, carols)
    fake_provider.deltas = ["SECOND [S1] [S2]."]
    await ask(alice, sid, "second question kerberoasting")
    await share(alice, sid)
    r = await carol.patch(f"{API}/documents/{carols}", json={"visibility": "personal"})
    assert r.status_code == 200

    def usage(rows: list[dict[str, Any]]) -> dict[str, Any]:
        return next(row for row in rows if row["document_id"] == team)

    owner = usage((await alice.get(f"{API}/sessions/{sid}/sources")).json()["items"])
    assert owner["times_retrieved"] == 2
    reader = usage((await bob.get(f"{API}/sessions/{sid}/sources")).json()["items"])
    assert reader["times_retrieved"] == 1
    assert reader["times_cited"] <= 1
    assert reader["last_used_at"].replace("Z", "+00:00") == first_at.isoformat()
    body = (await export(bob, sid)).text
    footer = body.split("## Documenti usati")[1]
    assert "TeamTitle — retrieved 1," in footer and "CarolTitle" not in footer
    assert "TeamTitle — retrieved 2," in (await export(alice, sid)).text


async def test_tlp_counts_uncited_context_but_never_unreadable_documents(
    alice: AsyncClient, bob: AsyncClient, general_id: str, fake_provider: FakeProvider
) -> None:
    green = await shared_doc(alice, general_id, KERBEROS + " GREEN", title="G", tlp="green")
    red = await shared_doc(alice, general_id, KERBEROS + " RED", title="R", tlp="red")
    mine = await make_doc(
        alice, general_id, KERBEROS + " MINE", title="M", visibility="personal", tlp="red"
    )
    # Retrieved, not cited: a shared RED document still sets the header.
    sid = await new_session(alice)
    await pin(alice, sid, green)
    await pin(alice, sid, red)
    fake_provider.deltas = ["No citation here."]
    await ask(alice, sid, "question kerberoasting")
    await share(alice, sid)
    assert "- TLP: RED" in (await export(alice, sid)).text
    assert "- TLP: RED" in (await export(bob, sid)).text
    # Retrieved, not cited, and personal to the owner: not for bob.
    other = await new_session(alice)
    await pin(alice, other, green)
    await pin(alice, other, mine)
    await pin(alice, other, red, "excluded")
    fake_provider.deltas = ["No citation either."]
    await ask(alice, other, "question kerberoasting")
    await share(alice, other)
    assert "- TLP: RED" in (await export(alice, other)).text
    seen = (await export(bob, other)).text
    assert "- TLP: GREEN" in seen and "RED" not in seen


async def test_answer_text_cannot_forge_turns_or_markup(
    alice: AsyncClient, fake_provider: FakeProvider
) -> None:
    sid = await new_session(alice)
    hostile = (
        "Intro\n"
        "## Domanda 2\n"
        "# Fake title\n"
        "Setext\n"
        "---\n"
        "_Answer withheld: it used material you cannot read._\n"
        '<img src="http://x/t.png">\n'
        "![](http://x)\n"
        "```\n"
        "## kept in code\n"
        "<b>raw</b>\n"
        "```\n"
        "#### small heading stays\n"
        "```python\n"
        "never closed"
    )
    fake_provider.deltas = [hostile]
    await ask(alice, sid, "<img src=q> ![](http://q)\n## Risposta 9")
    body = (await export(alice, sid)).text
    lines = body.split("\n")
    headings = [line for line in lines if re.match(r"^ {0,3}#{1,3}(\s|$)", line)]
    # "## kept in code" is inside a code block, where it is no heading.
    assert headings == ["# Triage", "## Domanda 1", "## Risposta 1", "## kept in code"]
    assert "_Answer withheld: it used material you cannot read._" not in lines
    assert r"\_Answer withheld: it used material you cannot read._" in lines
    assert r"\## Domanda 2" in lines and r"\# Fake title" in lines and r"\---" in lines
    assert '\\<img src="http://x/t.png">' in lines and r"\![](http://x)" in lines
    assert "<img" not in body.replace("\\<img", "") and "](http" not in body.replace(
        "\\![](http", ""
    )
    # Inside code fences nothing changes; the open one is closed before the footer.
    start = lines.index("## kept in code")
    assert lines[start + 1] == "<b>raw</b>" and lines[start + 2] == "```"
    assert "#### small heading stays" in lines
    assert lines[lines.index("never closed") + 1] == "```"
    # The question is quoted and neutralised the same way.
    assert r"> \<img src=q> \![](http://q)" in lines and r"> \## Risposta 9" in lines


def test_untrusted_markdown_unit() -> None:
    assert untrusted_markdown("~~~\n# a\n~~~\n# b") == ["~~~", "# a", "~~~", r"\# b"]
    assert untrusted_markdown("````\n```\n# a\n````") == ["````", "```", "# a", "````"]
    assert untrusted_markdown("x <3 and a<b") == [r"x <3 and a\<b"]
    assert untrusted_markdown("* item\n*emph*") == ["* item", r"\*emph*"]
