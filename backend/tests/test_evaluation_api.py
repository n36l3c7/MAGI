"""Evaluation cases: CRUD, the references they may hold, and the YAML exchange."""

import uuid
from typing import Any

import anyio
import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper.permissions import EDITOR_PERMISSIONS
from tests.conftest import ClientFor, MakeUser
from tests.helpers import audit_events
from tests.test_search import make_doc

pytestmark = pytest.mark.integration

API = "/api/v1"
CASES = f"{API}/evaluation/cases"
YAML = {"Content-Type": "application/yaml"}


def code(r: Any) -> str:
    return str(r.json()["detail"]["code"])


@pytest.fixture
async def mgr(make_user: MakeUser, client_for: ClientFor, fake_embedder: Any) -> AsyncClient:
    return await client_for(
        await make_user("mgr", permissions=sorted(EDITOR_PERMISSIONS | {"evaluation.manage"}))
    )


@pytest.fixture
async def viewer(make_user: MakeUser, client_for: ClientFor) -> AsyncClient:
    return await client_for(await make_user("viewer", role="editor"))  # evaluation.read only


async def shared(c: AsyncClient, cid: str, content: str = "kerberoasting 4769", **kw: Any) -> str:
    return await make_doc(c, cid, content, visibility="shared", **kw)


def body(**extra: Any) -> dict[str, Any]:
    return {"question": "How to detect kerberoasting?", "kind": "semantic", **extra}


# --- CRUD ----------------------------------------------------------------------------


async def test_create_list_read_update_delete(
    mgr: AsyncClient, viewer: AsyncClient, general_id: str, db_session: AsyncSession
) -> None:
    doc = await shared(mgr, general_id, title="Runbook")
    r = await mgr.post(
        CASES,
        json=body(
            expected_document_ids=[doc], collection_ids=[general_id], notes="n", enabled=False
        ),
    )
    assert r.status_code == 201, r.text
    case = r.json()
    assert set(case) == {
        "id", "question", "kind", "collection_ids", "expected_document_ids", "expected_phrases",
        "notes", "enabled", "expected_facts", "expected_answer_notes", "facts_withheld",
    }  # fmt: skip
    assert case["expected_document_ids"] == [doc] and case["enabled"] is False
    assert case["expected_phrases"] == [] and case["notes"] == "n"

    # Defaults: enabled, no notes; duplicates in lists are dropped.
    other = (
        await mgr.post(
            CASES, json=body(expected_phrases=["a", "a", " b "], expected_document_ids=[doc, doc])
        )
    ).json()
    assert other["enabled"] is True and other["notes"] == ""
    assert other["expected_phrases"] == ["a", "b"] and other["expected_document_ids"] == [doc]

    for who in (mgr, viewer):  # evaluation.read is enough to read
        listed = (await who.get(CASES)).json()
        assert [c["id"] for c in listed["items"]] == [case["id"], other["id"]]
        assert listed["total"] == 2
        assert (await who.get(f"{CASES}/{case['id']}")).json() == case

    r = await mgr.patch(f"{CASES}/{case['id']}", json={"notes": "changed", "enabled": True})
    assert r.status_code == 200 and r.json()["notes"] == "changed" and r.json()["enabled"] is True
    assert r.json()["question"] == case["question"]
    # Turning it into an off-topic case needs the expectations removed in the same call.
    r = await mgr.patch(f"{CASES}/{case['id']}", json={"kind": "off_topic"})
    assert r.status_code == 422
    r = await mgr.patch(
        f"{CASES}/{case['id']}", json={"kind": "off_topic", "expected_document_ids": []}
    )
    assert r.status_code == 200 and r.json()["kind"] == "off_topic"

    assert (await mgr.delete(f"{CASES}/{case['id']}")).status_code == 204
    missing = await mgr.get(f"{CASES}/{case['id']}")
    assert missing.status_code == 404 and code(missing) == "eval_case_not_found"
    for call in (mgr.delete, viewer.get):
        assert (await call(f"{CASES}/{uuid.uuid4()}")).status_code == 404
    assert (await mgr.patch(f"{CASES}/{uuid.uuid4()}", json={"notes": "x"})).status_code == 404

    events = await audit_events(db_session)
    actions = sorted(e.action for e in events if e.action.startswith("evaluation."))
    assert actions == [
        "evaluation.case_created",
        "evaluation.case_created",
        "evaluation.case_deleted",
        "evaluation.case_updated",
        "evaluation.case_updated",
    ]
    assert all(e.actor_id for e in events if e.action.startswith("evaluation."))


async def test_validation(mgr: AsyncClient, general_id: str) -> None:
    doc = await shared(mgr, general_id)
    bad: list[dict[str, Any]] = [
        {"question": "q", "kind": "semantic"},  # expects nothing
        {"question": "q", "kind": "off_topic", "expected_phrases": ["x"]},
        {"question": "q", "kind": "off_topic", "expected_document_ids": [doc]},
        {"question": "q", "kind": "other", "expected_phrases": ["x"]},
        {"question": "  ", "kind": "exact", "expected_phrases": ["x"]},
        {"question": "q" * 2001, "kind": "exact", "expected_phrases": ["x"]},
        {"question": "q", "kind": "exact", "expected_phrases": [""]},
        {"question": "q", "kind": "exact", "expected_phrases": ["x" * 301]},
        {"question": "q", "kind": "exact", "expected_phrases": ["x"], "extra": 1},
        {"question": "q", "kind": "exact", "expected_document_ids": ["not-a-uuid"]},
        {"kind": "exact", "expected_phrases": ["x"]},
    ]
    for payload in bad:
        r = await mgr.post(CASES, json=payload)
        assert r.status_code == 422, payload
    ok = await mgr.post(CASES, json={"question": "q", "kind": "off_topic"})
    assert ok.status_code == 201
    r = await mgr.patch(f"{CASES}/{ok.json()['id']}", json={"notes": None})
    assert r.status_code == 422
    assert (await mgr.get(CASES)).json()["total"] == 1


async def test_references_a_case_may_hold(
    mgr: AsyncClient, viewer: AsyncClient, general_id: str
) -> None:
    mine = await make_doc(mgr, general_id, "personal text", visibility="personal")
    live = await shared(mgr, general_id)
    gone = await shared(mgr, general_id, "to be deleted")
    assert (await mgr.delete(f"{API}/documents/{gone}")).status_code == 204
    # Someone else's personal document, an unknown id and a deleted one: the same answer,
    # the owner's own personal document included.
    refusals = []
    for doc in (mine, str(uuid.uuid4()), gone):
        r = await mgr.post(CASES, json=body(expected_document_ids=[doc]))
        assert r.status_code == 422 and code(r) == "expected_document_not_shared"
        refusals.append(r.json())
    assert refusals[0] == refusals[1] == refusals[2]
    # One bad id among good ones refuses the whole case.
    r = await mgr.post(CASES, json=body(expected_document_ids=[live, mine]))
    assert r.status_code == 422 and code(r) == "expected_document_not_shared"
    r = await mgr.post(CASES, json=body(collection_ids=[str(uuid.uuid4())], expected_phrases=["x"]))
    assert r.status_code == 422 and code(r) == "collection_not_found"
    assert (await mgr.get(CASES)).json()["total"] == 0

    # On update too, and only for what is being changed.
    case = (await mgr.post(CASES, json=body(expected_document_ids=[live]))).json()
    r = await mgr.patch(f"{CASES}/{case['id']}", json={"expected_document_ids": [mine]})
    assert r.status_code == 422 and code(r) == "expected_document_not_shared"

    # A document made personal afterwards: the case keeps working for edits, but nobody
    # reading it sees the id any more.
    assert (
        await mgr.patch(f"{API}/documents/{live}", json={"visibility": "personal"})
    ).status_code == 200
    seen = (await viewer.get(f"{CASES}/{case['id']}")).json()
    assert seen["expected_document_ids"] == [] and live not in str(await viewer.get(CASES))
    # A change about something else leaves the expectations alone, and still hidden...
    for change in ({"notes": "x"}, {"enabled": False}, {"kind": "exact"}, {"question": "q2"}):
        r = await mgr.patch(f"{CASES}/{case['id']}", json=change)
        assert r.status_code == 200, r.text
        assert r.json()["expected_document_ids"] == [] and live not in r.text
    # ...one about them is judged on what the caller can see...
    for field in ("expected_phrases", "expected_document_ids"):
        r = await mgr.patch(f"{CASES}/{case['id']}", json={field: []})
        assert r.status_code == 422 and code(r) == "invalid_case"
    # ...the document counts again once it is shared again...
    for visibility, expected in (("shared", [live]), ("personal", [])):
        r = await mgr.patch(f"{API}/documents/{live}", json={"visibility": visibility})
        assert r.status_code == 200
        seen = (await viewer.get(f"{CASES}/{case['id']}")).json()
        assert seen["expected_document_ids"] == expected and seen["enabled"] is False
    # ...and turning it off-topic neither fails because of, nor reveals, the hidden id.
    r = await mgr.patch(f"{CASES}/{case['id']}", json={"kind": "off_topic"})
    assert r.status_code == 200 and r.json()["expected_document_ids"] == []
    assert live not in r.text
    export = await viewer.get(f"{CASES}/export")
    assert live not in export.text


async def test_permissions_of_the_case_routes(
    mgr: AsyncClient, viewer: AsyncClient, make_user: MakeUser, client_for: ClientFor
) -> None:
    case = (await mgr.post(CASES, json={"question": "q", "kind": "off_topic"})).json()
    for r in (
        await viewer.post(CASES, json={"question": "q", "kind": "off_topic"}),
        await viewer.patch(f"{CASES}/{case['id']}", json={"notes": "x"}),
        await viewer.delete(f"{CASES}/{case['id']}"),
        await viewer.post(f"{CASES}/import", content=b"cases: []", headers=YAML),
        await viewer.post(f"{CASES}/from-feedback", json={"feedback_id": str(uuid.uuid4())}),
        await viewer.post(f"{API}/evaluation/runs", json={}),
    ):
        assert r.status_code == 403 and code(r) == "permission_denied"
    writer = await client_for(await make_user(permissions=["evaluation.manage"]))
    for r in (await writer.get(CASES), await writer.get(f"{CASES}/export")):
        assert r.status_code == 403 and code(r) == "permission_denied"
    assert (await viewer.get(CASES)).json()["total"] == 1


# --- YAML ----------------------------------------------------------------------------


async def test_export_and_import_round_trip(
    mgr: AsyncClient, viewer: AsyncClient, general_id: str, db_session: AsyncSession
) -> None:
    doc = await shared(mgr, general_id)
    await mgr.post(
        CASES,
        json=body(question="Löwe é ü?", expected_document_ids=[doc], expected_phrases=["4769"]),
    )
    await mgr.post(CASES, json={"question": "Nothing here", "kind": "off_topic", "notes": "n"})
    r = await viewer.get(f"{CASES}/export")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/yaml")
    assert "attachment" in r.headers["content-disposition"]
    exported = r.text
    assert "Löwe é ü?" in exported and doc in exported

    r = await mgr.post(f"{CASES}/import", content=exported.encode(), headers=YAML)
    assert r.status_code == 200 and r.json() == {"imported": 2}
    items = (await mgr.get(CASES)).json()["items"]
    assert len(items) == 4
    # Equal timestamps: pair the originals and their copies by question.
    by_question = sorted(items, key=lambda i: (i["question"], i["id"]))
    for first, copy in ((by_question[0], by_question[1]), (by_question[2], by_question[3])):
        assert {k: v for k, v in first.items() if k != "id"} == {
            k: v for k, v in copy.items() if k != "id"
        }
        assert first["id"] != copy["id"]
    events = [e for e in await audit_events(db_session) if e.action == "evaluation.cases_imported"]
    assert len(events) == 1 and events[0].details["imported"] == 2 and events[0].actor_id

    # An empty file is fine; the charset parameter of the content type too.
    r = await mgr.post(
        f"{CASES}/import",
        content=b"version: 1\ncases: []\n",
        headers={"Content-Type": "application/yaml; charset=utf-8"},
    )
    assert r.json() == {"imported": 0}


async def test_import_refuses_unsafe_or_invalid_files_and_changes_nothing(
    mgr: AsyncClient, general_id: str, db_session: AsyncSession
) -> None:
    personal = await make_doc(mgr, general_id, "mine only", visibility="personal")
    valid = "  - question: fine\n    kind: off_topic\n"
    wrap = "version: 1\ncases:\n"
    evil = (
        wrap + valid + "  - question: !!python/object/apply:os.system ['echo pwned']\n"
        "    kind: off_topic\n"
    )
    cases: dict[str, bytes] = {
        "unsafe tag": evil.encode(),
        "unsafe tag, top level": b"!!python/object/apply:os.getcwd []\n",
        "anchors and aliases": (wrap + "  - &a {question: x, kind: off_topic}\n  - *a\n").encode(),
        "second entry invalid": (wrap + valid + "  - question: bad\n    kind: exact\n").encode(),
        "unknown key": (
            wrap + valid + "  - question: x\n    kind: off_topic\n    id: 1\n"
        ).encode(),
        "wrong kind": (wrap + valid + "  - question: x\n    kind: nope\n").encode(),
        "personal document": (
            wrap
            + valid
            + f"  - question: x\n    kind: exact\n    expected_document_ids: ['{personal}']\n"
        ).encode(),
        "unknown collection": (
            wrap + valid + f"  - question: x\n    kind: exact\n    expected_phrases: [y]\n"
            f"    collection_ids: ['{uuid.uuid4()}']\n"
        ).encode(),
        "not a mapping": b"- just\n- a list\n",
        "cases not a list": b"cases: 3\n",
        "entry not a mapping": (wrap + "  - just text\n").encode(),
        "unknown top-level key": b"cases: []\nextra: 1\n",
        "wrong version": b"version: 9\ncases: []\n",
        "not yaml": b"cases: [unclosed\n",
        "two documents": b"cases: []\n---\ncases: []\n",
        "not utf-8": b"cases: []\n# \xff\xfe\n",
        "deep nesting": b"cases: " + b"[" * 100_000,
        "deep nesting of mappings": b"cases: " + b"{a: " * 100_000,
        "deep nesting in blocks": b"cases:\n" + b"- " * 100_000,
    }
    for label, content in cases.items():
        # Reading all of the nesting would take minutes.
        with anyio.fail_after(10):
            r = await mgr.post(f"{CASES}/import", content=content, headers=YAML)
        assert r.status_code == 422, (label, r.status_code, r.text[:200])
        assert (await mgr.get(CASES)).json()["total"] == 0, label
    # Codes: the YAML itself, an entry, a reference.
    assert (
        code(await mgr.post(f"{CASES}/import", content=cases["unsafe tag"], headers=YAML))
        == "invalid_yaml"
    )
    assert (
        code(await mgr.post(f"{CASES}/import", content=cases["wrong kind"], headers=YAML))
        == "invalid_case"
    )
    r = await mgr.post(f"{CASES}/import", content=cases["personal document"], headers=YAML)
    assert code(r) == "expected_document_not_shared"
    assert "pwned" not in str(await audit_events(db_session))

    # Too large: refused whatever it holds, and so is a body of the wrong type.
    big = b"version: 1\ncases: []\n# " + b"x" * (1024 * 1024)
    r = await mgr.post(f"{CASES}/import", content=big, headers=YAML)
    assert r.status_code == 413
    huge = b"x" * (3 * 1024 * 1024)
    assert (await mgr.post(f"{CASES}/import", content=huge, headers=YAML)).status_code == 413
    for headers in ({"Content-Type": "application/json"}, {"Content-Type": "text/plain"}, {}):
        r = await mgr.post(f"{CASES}/import", content=b"cases: []", headers=headers)
        assert r.status_code == 415 and code(r) == "unsupported_media_type", headers
    # Too many cases.
    many = "version: 1\ncases:\n" + "- {question: q, kind: off_topic}\n" * 1001
    r = await mgr.post(f"{CASES}/import", content=many.encode(), headers=YAML)
    assert r.status_code == 422 and (await mgr.get(CASES)).json()["total"] == 0
    await db_session.execute(text("SELECT 1"))


async def test_the_yaml_of_a_hundred_aliases_is_not_expanded(mgr: AsyncClient) -> None:
    bomb = "a: &a [x, x, x, x, x, x, x, x, x]\n" + "".join(
        f"{chr(98 + i)}: &{chr(98 + i)} [*{chr(97 + i)}, *{chr(97 + i)}, *{chr(97 + i)}]\n"
        for i in range(8)
    )
    r = await mgr.post(f"{CASES}/import", content=bomb.encode(), headers=YAML)
    assert r.status_code == 422 and code(r) == "invalid_yaml"
