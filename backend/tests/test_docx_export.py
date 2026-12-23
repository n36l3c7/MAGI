"""Word export of a session and of one answer: the same reader-filtered data as the
Markdown export. Rule 1: nothing of a withheld answer or an unreadable source is in the
file. Rule 3: untrusted text is only ever the text of a run."""

import io
import time
import uuid
import zipfile
from typing import Any
from xml.etree import ElementTree

import pytest
from httpx import AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncSession

from magi.orchestrator import docx
from magi.orchestrator.export import untrusted_markdown
from tests.conftest import ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.helpers import audit_events
from tests.test_disclosure_rules import pin, share
from tests.test_orchestrator_api import KERBEROS, ask, new_session, shared_doc

pytestmark = pytest.mark.integration

API = "/api/v1"
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


@pytest.fixture
async def alice(make_user: MakeUser, client_for: ClientFor, fake_embedder: Any) -> AsyncClient:
    return await client_for(await make_user("alice", role="editor"))


@pytest.fixture
async def bob(make_user: MakeUser, client_for: ClientFor) -> AsyncClient:
    return await client_for(await make_user("bob", role="editor"))


@pytest.fixture
async def carol(make_user: MakeUser, client_for: ClientFor) -> AsyncClient:
    return await client_for(await make_user("carol", role="editor"))


def parts(r: Response) -> dict[str, bytes]:
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == docx.MEDIA_TYPE
    with zipfile.ZipFile(io.BytesIO(r.content)) as archive:
        assert archive.testzip() is None
        found = {name: archive.read(name) for name in archive.namelist()}
    for name, data in found.items():
        ElementTree.fromstring(data)  # noqa: S314 - our own output: it must be well formed
        assert name.endswith((".xml", ".rels"))
    return found


def paragraphs(r: Response) -> list[str]:
    body = ElementTree.fromstring(parts(r)["word/document.xml"])  # noqa: S314
    return ["".join(t.text or "" for t in p.iter(f"{W}t")) for p in body.iter(f"{W}p")]


async def export(c: AsyncClient, sid: str, **params: Any) -> Response:
    return await c.get(f"{API}/sessions/{sid}/export", params={"format": "docx", **params})


async def answers(c: AsyncClient, sid: str) -> list[dict[str, Any]]:
    items = (await c.get(f"{API}/sessions/{sid}/messages")).json()["items"]
    return [m for m in items if m["role"] == "assistant"]


async def test_session_as_docx(
    alice: AsyncClient, general_id: str, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    did = await shared_doc(alice, general_id, KERBEROS, title="Kerberos runbook", tlp="green")
    sid = await new_session(alice)
    await pin(alice, sid, did)
    fake_provider.deltas = [
        "## Steps\n\n1. **Block** the `krbtgt` abuse [S1]\n2. Rotate\n\n"
        "| Host | State |\n| --- | --- |\n| srv-dc01 | [seen](http://x.test/a) |\n\n"
        "```\nGet-Process <x>\n```\n"
    ]
    await ask(alice, sid, "how to stop <w:p> & kerberoasting?\x07")

    r = await export(alice, sid)
    assert r.headers["content-disposition"].startswith('attachment; filename="Triage.docx"')
    found = parts(r)
    text = paragraphs(r)
    for needle in (
        "Triage",
        "Domanda 1",
        "how to stop <w:p> & kerberoasting?",
        "Risposta 1",
        "Steps",
        "Block the krbtgt abuse [S1]",
        "srv-dc01",
        "seen (http://x.test/a)",
        "Get-Process <x>",
        "Fonti",
        "Kerberos runbook",
        "TLP:GREEN",
        "Documenti usati",
    ):
        assert needle in text, needle
    document = found["word/document.xml"]
    assert b"<w:tbl>" in document and b"hyperlink" not in document
    assert b'TargetMode="External"' not in b"".join(found.values())

    plain = paragraphs(await export(alice, sid, sources="false"))
    assert "Fonti" not in plain and "Kerberos runbook" not in plain

    events = await audit_events(db_session, "session.exported")
    assert {(e.details["format"], e.details["sources"]) for e in events} == {
        ("docx", True),
        ("docx", False),
    }
    assert all("krbtgt" not in str(e.details) for e in events)


async def test_withheld_answers_and_unreadable_sources_leave_no_trace(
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
    r = await carol.patch(f"{API}/documents/{carols}", json={"visibility": "personal"})
    assert r.status_code == 200, r.text
    hidden = (await answers(alice, sid))[1]["id"]

    for params in ({"format": "docx"}, {"format": "markdown"}):
        for url in (
            f"{API}/sessions/{sid}/export",
            f"{API}/sessions/{sid}/messages/{hidden}/export",
        ):
            got = await bob.get(url, params=params)
            body = "\n".join(paragraphs(got)) if params["format"] == "docx" else got.text
            assert "Answer withheld: it used material you cannot read." in body
            for secret in ("SECONDANSWER", "CarolSecretTitle", "CAROLDOC", carols):
                assert secret not in body, (url, secret)


async def test_one_answer_in_either_format(
    alice: AsyncClient,
    bob: AsyncClient,
    general_id: str,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    sid = await new_session(alice)
    fake_provider.deltas = ["OLDANSWER"]
    await ask(alice, sid, "the question")
    old = (await answers(alice, sid))[0]["id"]
    fake_provider.deltas = ["NEWANSWER"]
    r = await alice.post(f"{API}/sessions/{sid}/messages/{old}/regenerate")
    assert r.status_code == 200, r.text
    url = f"{API}/sessions/{sid}/messages/{old}/export"

    # The variant no longer active can still be taken by itself.
    text = paragraphs(await alice.get(url, params={"format": "docx"}))
    assert "OLDANSWER" in text and "the question" in text and "NEWANSWER" not in text
    markdown = await alice.get(url)
    assert markdown.status_code == 200
    assert "OLDANSWER" in markdown.text and "NEWANSWER" not in markdown.text
    assert "## Documenti usati" not in markdown.text

    stranger = await bob.get(url)
    assert (stranger.status_code, stranger.json()["detail"]["code"]) == (404, "session_not_found")
    question = (await alice.get(f"{API}/sessions/{sid}/messages")).json()["items"][0]["id"]
    other = await new_session(alice)
    for wrong in (
        f"{API}/sessions/{sid}/messages/{question}/export",
        f"{API}/sessions/{sid}/messages/{uuid.uuid4()}/export",
        f"{API}/sessions/{other}/messages/{old}/export",
    ):
        got = await alice.get(wrong)
        assert (got.status_code, got.json()["detail"]["code"]) == (404, "message_not_found")
    got = await alice.get(url, params={"format": "pdf"})
    assert (got.status_code, got.json()["detail"]["code"]) == (422, "unsupported_format")

    events = await audit_events(db_session, "session.exported")
    assert [e.details["message_id"] for e in events] == [old, old]


@pytest.mark.parametrize("n", [100_000])
def test_hostile_lines_take_no_time(n: int) -> None:
    lines = [
        " " * n + "-" * n + "x",
        "-" * n + "x",
        "| " * n + "-" * n + "x",
        " \t" * n + "-x",
        "#" * n,
        "# " + " " * n,
        "-" + " \t" * n,
        "1." + " " * n,
        "\\" * n,
        "*a" * n,
        "**a" * n,
        "[" * n,
        "[](" * n,
        "![a](" * n,
        "`" * n + "a",
        "`a" * n,
    ]
    for line in lines:
        for text in (line, f"| a | b |\n{line}\n| c | d |"):
            start = time.monotonic()
            body = docx._Body()
            body.markdown(text)
            untrusted_markdown(text)
            assert time.monotonic() - start < 5, line[:20]


def test_the_line_under_a_table_header() -> None:
    for rule in ("|---|---|", "| :-- | --: |", "---|---", " \t|-|", "-"):
        assert docx._is_table_rule(rule), rule
    for other in ("", "| |", "|---|x|", "|===|", "|--\u2014|"):
        assert not docx._is_table_rule(other), other


def test_markdown_layout_survives_hostile_text() -> None:
    body = docx._Body()  # noqa: SLF001
    body.markdown("[" * 20000 + "*" * 20000 + "`" * 20000)
    body.markdown("|" + "a|" * 100 + "\n|" + "-|" * 100)
    body.markdown("```\nnever closed \ud800\x00")
    for part in body.parts:
        assert "<w:tbl>" not in part
        ElementTree.fromstring(f'<r xmlns:w="{W[1:-1]}">{part}</r>')  # noqa: S314
