"""Evaluation runs: retrieval as a reader of shared documents only, the AT Field, the
metrics, failures, and the command line."""

import asyncio
import os
import subprocess
import sys
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper.permissions import EDITOR_PERMISSIONS
from magi.melchior import evaluation
from magi.melchior.eval_models import EvalRunStatus
from magi.melchior.evaluation import Outcome, compute_metrics
from tests.conftest import ClientFor, MakeUser
from tests.helpers import audit_events
from tests.test_orchestrator_api import KERBEROS
from tests.test_search import make_doc

pytestmark = pytest.mark.integration

API = "/api/v1"
CASES = f"{API}/evaluation/cases"
RUNS = f"{API}/evaluation/runs"
SECRET = "PERSONALSECRET"  # noqa: S105
CVE = "CVE-2099-1111"
IP = "10.20.30.40"


@pytest.fixture(autouse=True)
async def _no_runs_left_behind() -> Any:
    yield
    await evaluation.manager.shutdown()


@pytest.fixture
async def mgr(make_user: MakeUser, client_for: ClientFor, fake_embedder: Any) -> AsyncClient:
    return await client_for(
        await make_user("mgr", permissions=sorted(EDITOR_PERMISSIONS | {"evaluation.manage"}))
    )


@pytest.fixture
async def viewer(make_user: MakeUser, client_for: ClientFor) -> AsyncClient:
    return await client_for(await make_user("viewer", role="editor"))


async def shared(c: AsyncClient, cid: str, content: str, title: str, **kw: Any) -> str:
    return await make_doc(c, cid, content, title=title, visibility="shared", **kw)


async def case(c: AsyncClient, **payload: Any) -> dict[str, Any]:
    r = await c.post(CASES, json=payload)
    assert r.status_code == 201, r.text
    return dict(r.json())


async def run(c: AsyncClient, **payload: Any) -> dict[str, Any]:
    r = await c.post(RUNS, json=payload)
    assert r.status_code == 202, r.text
    await evaluation.manager.join()
    got = await c.get(f"{RUNS}/{r.json()['id']}")
    assert got.status_code == 200, got.text
    return dict(got.json())


class Corpus:
    def __init__(self, ids: dict[str, str]) -> None:
        self.__dict__.update(ids)

    cve: str
    ip: str
    kerb: str
    phish: str
    personal: str


@pytest.fixture
async def corpus(mgr: AsyncClient, general_id: str) -> Corpus:
    return Corpus(
        {
            "cve": await shared(mgr, general_id, f"Patch advisory {CVE} for the gateway", "CVE"),
            "ip": await shared(mgr, general_id, f"Narwhal playbook {IP} contact", "Narwhal"),
            "kerb": await shared(mgr, general_id, KERBEROS, "Kerberoasting"),
            "phish": await shared(mgr, general_id, "Phishing triage: check the headers", "Phish"),
            # The best match for the IP, and nobody's business but the author's.
            "personal": await make_doc(
                mgr,
                general_id,
                f"Narwhal playbook {IP} contact {SECRET}",
                title=f"Hidden {SECRET}",
                visibility="personal",
            ),
        }
    )


async def standard_cases(mgr: AsyncClient, k: Corpus) -> list[dict[str, Any]]:
    return [
        await case(mgr, question=CVE, kind="exact", expected_document_ids=[k.cve]),
        await case(mgr, question=IP, kind="exact", expected_document_ids=[k.ip]),
        await case(
            mgr,
            question="kerberoasting detection RC4",
            kind="semantic",
            expected_phrases=["4769", "rc4"],
        ),
        await case(mgr, question="zzqx plugh xyzzy", kind="off_topic"),
        # Expects a document the question has nothing to do with: a miss.
        await case(mgr, question="kerberoasting", kind="entity", expected_document_ids=[k.phish]),
    ]


# --- a run on a corpus with known answers --------------------------------------------


async def test_run_on_a_fixed_corpus(
    mgr: AsyncClient, viewer: AsyncClient, corpus: Corpus, db_session: AsyncSession
) -> None:
    cases = await standard_cases(mgr, corpus)
    started = await mgr.post(RUNS, json={"label": "baseline"})
    assert started.status_code == 202
    assert started.json()["status"] in {"pending", "running", "done"}
    assert started.json()["results"] is None and started.json()["started_by"] == "Test User"
    await evaluation.manager.join()

    got = (await viewer.get(f"{RUNS}/{started.json()['id']}")).json()
    assert got["status"] == "done" and got["label"] == "baseline" and got["error"] is None
    assert got["finished_at"] and got["provider_id"] is None
    assert got["settings"]["reader"] == "shared" and got["settings"]["results_per_case"] == 10
    assert {"rrf_k", "semantic_min_similarity", "branch_limit"} <= set(got["settings"])

    by_question = {r["question"]: r for r in got["results"]}
    assert [r["case_id"] for r in got["results"]] == [c["id"] for c in cases]
    cve, ip, phrases, off, miss = got["results"]
    assert (cve["hit_rank"], cve["passed"]) == (1, True)
    assert [d["document_id"] for d in cve["retrieved"]][:1] == [corpus.cve]
    assert (ip["hit_rank"], ip["passed"]) == (1, True)
    assert (phrases["hit_rank"], phrases["passed"]) == (1, True)
    assert phrases["retrieved"][0]["document_id"] == corpus.kerb
    assert (off["hit_rank"], off["passed"], off["retrieved"]) == (None, True, [])
    assert (miss["hit_rank"], miss["passed"]) == (None, False)
    assert corpus.phish not in [d["document_id"] for d in miss["retrieved"]]
    assert set(cve["retrieved"][0]) == {"document_id", "title", "score", "reason"}
    assert cve["retrieved"][0]["reason"] in {"exact", "semantic", "entity"}
    assert cve["retrieved"][0]["title"] == "CVE" and by_question[CVE] is cve

    overall = got["metrics"]["overall"]
    assert overall == {
        "recall_at_5": 0.75,
        "recall_at_10": 0.75,
        "mrr": 0.75,
        "off_topic_rejection": 1.0,
        "cases": 5,
    }
    kinds = got["metrics"]["by_kind"]
    assert set(kinds) == {"exact", "semantic", "entity", "off_topic"}
    assert kinds["exact"] == {**kinds["exact"], "cases": 2, "recall_at_5": 1.0, "mrr": 1.0}
    assert kinds["entity"]["recall_at_10"] == 0.0 and kinds["entity"]["mrr"] == 0.0
    assert kinds["off_topic"]["off_topic_rejection"] == 1.0
    assert (
        kinds["off_topic"]["recall_at_5"] is None and kinds["exact"]["off_topic_rejection"] is None
    )

    # The list holds the run without its results; the reader permission is enough.
    listed = (await viewer.get(RUNS)).json()
    assert listed["total"] == 1 and listed["items"][0]["id"] == got["id"]
    assert listed["items"][0]["results"] is None and listed["items"][0]["metrics"] == got["metrics"]
    assert (await viewer.get(f"{RUNS}/{uuid.uuid4()}")).status_code == 404

    events = [e for e in await audit_events(db_session) if e.action == "evaluation.run_started"]
    assert len(events) == 1 and events[0].actor_id and events[0].details["cases"] == 5


async def test_a_run_never_retrieves_a_personal_document(
    mgr: AsyncClient, viewer: AsyncClient, corpus: Corpus
) -> None:
    # Retrieval by an editor finds the personal document first (it is the author's).
    r = await mgr.post(f"{API}/search", json={"query": SECRET})
    assert corpus.personal in [h["document_id"] for h in r.json()["items"]]

    await case(mgr, question=f"{IP} {SECRET}", kind="exact", expected_document_ids=[corpus.ip])
    await case(mgr, question=SECRET, kind="exact", expected_phrases=[SECRET.lower()])
    got = await run(mgr)
    seen = str([r["retrieved"] for r in got["results"]])
    assert corpus.personal not in str(got) and SECRET not in seen and "Hidden" not in str(got)
    first, second = got["results"]
    assert [d["document_id"] for d in first["retrieved"]] == [corpus.ip]
    assert (first["hit_rank"], first["passed"]) == (1, True)
    # The personal text matches the phrase, but it is not in the corpus the run reads.
    assert (second["hit_rank"], second["passed"], second["retrieved"]) == (None, False, [])
    # Not even through another reader of the run.
    assert corpus.personal not in str((await viewer.get(f"{RUNS}/{got['id']}")).json())


async def test_the_at_field_of_the_chosen_provider_applies(
    mgr: AsyncClient, make_user: MakeUser, client_for: ClientFor, corpus: Corpus
) -> None:
    admin = await client_for(await make_user(role="admin"))
    r = await admin.post(
        f"{API}/collections", json={"name": "Local only", "allowed_providers": ["local"]}
    )
    cid = r.json()["id"]
    walrus = await shared(mgr, cid, "Walrus protocol 10.99.99.99", "Walrus")
    c = await case(mgr, question="10.99.99.99", kind="exact", expected_document_ids=[walrus])
    on_local = await run(mgr, provider_id="local")
    on_claude = await run(mgr, provider_id="claude")
    without = await run(mgr)
    assert on_local["provider_id"] == "local" and on_local["settings"]["provider_id"] == "local"
    assert on_local["results"][0]["hit_rank"] == 1
    assert on_claude["results"][0] == {
        "case_id": c["id"],
        "question": "10.99.99.99",
        "kind": "exact",
        "hit_rank": None,
        "retrieved": [],
        "passed": False,
        # A retrieval run writes no answer.
        "answer": None,
        "answer_error": None,
        "answer_withheld": False,
        "judge_status": None,
        "faithfulness": None,
        "faithfulness_reason": None,
        "coverage": None,
        "coverage_reason": None,
    }
    assert on_claude["mode"] == "retrieval" and "answer" not in on_claude["metrics"]
    assert on_claude["metrics"]["overall"]["recall_at_10"] == 0.0
    assert without["results"][0]["hit_rank"] == 1


async def test_collections_of_a_case_limit_its_search(
    mgr: AsyncClient,
    general_id: str,
    corpus: Corpus,
    make_user: MakeUser,
    client_for: ClientFor,
) -> None:
    admin = await client_for(await make_user(role="admin"))
    other = (
        await admin.post(f"{API}/collections", json={"name": "Elsewhere", "allowed_providers": []})
    ).json()["id"]
    await case(
        mgr, question=CVE, kind="exact", expected_document_ids=[corpus.cve], collection_ids=[other]
    )
    await case(
        mgr,
        question=CVE,
        kind="exact",
        expected_document_ids=[corpus.cve],
        collection_ids=[general_id],
    )
    got = await run(mgr)
    assert [r["passed"] for r in got["results"]] == [False, True]


async def test_titles_disappear_once_a_document_is_no_longer_shared(
    mgr: AsyncClient, viewer: AsyncClient, corpus: Corpus
) -> None:
    await case(mgr, question=CVE, kind="exact", expected_document_ids=[corpus.cve])
    await case(mgr, question=IP, kind="exact", expected_document_ids=[corpus.ip])
    await case(
        mgr, question="kerberoasting detection RC4", kind="semantic", expected_phrases=["4769"]
    )
    got = await run(mgr)
    titles = {d["document_id"]: d["title"] for r in got["results"] for d in r["retrieved"]}
    assert titles[corpus.cve] == "CVE" and titles[corpus.ip] == "Narwhal"

    assert (await mgr.delete(f"{API}/documents/{corpus.cve}")).status_code == 204
    assert (
        await mgr.patch(f"{API}/documents/{corpus.ip}", json={"visibility": "personal"})
    ).status_code == 200
    again = (await viewer.get(f"{RUNS}/{got['id']}")).json()
    seen = {d["document_id"]: d["title"] for r in again["results"] for d in r["retrieved"]}
    # Entries of documents no longer live and shared are gone (no id, no score); the
    # stored rank and verdict stay.
    assert corpus.cve not in seen and corpus.ip not in seen
    assert seen[corpus.kerb] == "Kerberoasting"
    assert corpus.cve not in str(again) and corpus.ip not in str(again)
    assert [(r["hit_rank"], r["passed"]) for r in again["results"]] == [
        (r["hit_rank"], r["passed"]) for r in got["results"]
    ]
    assert again["results"][0]["retrieved"] == []


# --- starting runs -------------------------------------------------------------------


async def test_what_a_run_evaluates(mgr: AsyncClient, corpus: Corpus) -> None:
    a = await case(mgr, question=CVE, kind="exact", expected_document_ids=[corpus.cve])
    b = await case(mgr, question=IP, kind="exact", expected_document_ids=[corpus.ip])
    off = await case(mgr, question="zzqx plugh", kind="off_topic", enabled=False)

    r = await mgr.post(RUNS, json={"case_ids": [str(uuid.uuid4())]})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "eval_case_not_found"
    r = await mgr.post(RUNS, json={"provider_id": "nope"})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "unknown_provider"
    r = await mgr.post(RUNS, json={"label": "x" * 201})
    assert r.status_code == 422
    r = await mgr.post(RUNS, json={"surprise": 1})
    assert r.status_code == 422

    # Without a list: the enabled cases. With one: exactly those (a disabled one too).
    every = await run(mgr)
    assert [x["case_id"] for x in every["results"]] == [a["id"], b["id"]]
    chosen = await run(mgr, case_ids=[off["id"], b["id"]])
    assert sorted(x["case_id"] for x in chosen["results"]) == sorted([off["id"], b["id"]])
    assert chosen["metrics"]["overall"]["cases"] == 2

    # A deleted case leaves its results behind, readable, without the link.
    assert (await mgr.delete(f"{CASES}/{a['id']}")).status_code == 204
    kept = (await mgr.get(f"{RUNS}/{every['id']}")).json()
    assert [x["case_id"] for x in kept["results"]] == [None, b["id"]]
    assert kept["results"][0]["question"] == CVE

    runs = (await mgr.get(RUNS)).json()
    assert runs["total"] == 2 and {r["id"] for r in runs["items"]} == {chosen["id"], every["id"]}


async def test_no_cases_and_one_run_at_a_time(
    mgr: AsyncClient, corpus: Corpus, db_session: AsyncSession
) -> None:
    r = await mgr.post(RUNS, json={})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "no_cases"
    await case(mgr, question="zzqx plugh", kind="off_topic")
    await db_session.execute(
        text("INSERT INTO eval_runs (status, started_at) VALUES ('running', now())")
    )
    await db_session.commit()
    r = await mgr.post(RUNS, json={})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "run_in_progress"


# --- failing, stopping, restarting ---------------------------------------------------


async def test_a_run_that_crashes_ends_failed_with_no_details(
    mgr: AsyncClient, corpus: Corpus, monkeypatch: pytest.MonkeyPatch
) -> None:
    await case(mgr, question=CVE, kind="exact", expected_document_ids=[corpus.cve])

    async def boom(*_: Any, **__: Any) -> Outcome:
        raise RuntimeError(f"database said {SECRET}")

    monkeypatch.setattr(evaluation, "_evaluate_case", boom)
    got = await run(mgr)
    assert got["status"] == "failed" and got["error"] == "RuntimeError"
    assert got["finished_at"] and got["metrics"] is None and got["results"] == []
    assert SECRET not in str(got)
    # The next run is not blocked by it.
    monkeypatch.undo()
    assert (await run(mgr))["status"] == "done"


async def test_a_run_stopped_at_shutdown_ends_failed(
    mgr: AsyncClient, corpus: Corpus, monkeypatch: pytest.MonkeyPatch
) -> None:
    await case(mgr, question=CVE, kind="exact", expected_document_ids=[corpus.cve])
    started = asyncio.Event()

    async def slow(*_: Any, **__: Any) -> Outcome:
        started.set()
        await asyncio.sleep(30)
        raise AssertionError("not reached")

    monkeypatch.setattr(evaluation, "_evaluate_case", slow)
    r = await mgr.post(RUNS, json={})
    await asyncio.wait_for(started.wait(), 10)
    assert (await mgr.get(f"{RUNS}/{r.json()['id']}")).json()["status"] == "running"
    await evaluation.manager.shutdown()
    got = (await mgr.get(f"{RUNS}/{r.json()['id']}")).json()
    assert got["status"] == "failed" and got["error"] == "cancelled"


async def test_stale_runs_are_failed_at_startup(mgr: AsyncClient, db_session: AsyncSession) -> None:
    await db_session.execute(
        text(
            "INSERT INTO eval_runs (status, started_at) VALUES "
            "('running', now() - interval '2 hours'), ('done', now()), ('failed', now())"
        )
    )
    await db_session.commit()
    assert await evaluation.fail_stale_runs() == 1
    items = (await mgr.get(RUNS)).json()["items"]
    assert sorted(i["status"] for i in items) == ["done", "failed", "failed"]
    assert sorted(i["error"] or "" for i in items) == ["", "", "interrupted"]
    assert all(i["finished_at"] for i in items if i["error"] == "interrupted")
    assert await evaluation.fail_stale_runs() == 0

    # A recent run (maybe another process still working on it) is left alone.
    await db_session.execute(
        text("INSERT INTO eval_runs (status, started_at) VALUES ('running', now())")
    )
    await db_session.commit()
    assert await evaluation.fail_stale_runs() == 0
    assert await evaluation.fail_stale_runs(older_than=timedelta(0)) == 1


async def test_only_one_run_can_be_active_and_a_failed_one_is_not_overwritten(
    mgr: AsyncClient, corpus: Corpus, db_session: AsyncSession
) -> None:
    # The database refuses a second active run, whoever inserts it.
    sql = text("INSERT INTO eval_runs (status, started_at) VALUES (:s, now())")
    await db_session.execute(sql, {"s": "pending"})
    await db_session.commit()
    with pytest.raises(IntegrityError):
        await db_session.execute(sql, {"s": "running"})
    await db_session.rollback()
    await db_session.execute(text("DELETE FROM eval_runs"))
    await db_session.commit()
    # Two requests at once: one starts, the other gets 409.
    await case(mgr, question="zzqx plugh", kind="off_topic")
    first, second = await asyncio.gather(mgr.post(RUNS, json={}), mgr.post(RUNS, json={}))
    assert sorted([first.status_code, second.status_code]) == [202, 409]
    await evaluation.manager.join()

    # A run the startup sweep closed keeps its state when the runner finishes late.
    row = (await db_session.execute(text("SELECT id FROM eval_runs"))).scalar_one()
    await db_session.execute(
        text(
            "UPDATE eval_runs SET status = 'failed', error = 'interrupted', metrics = NULL "
            "WHERE id = :i"
        ),
        {"i": row},
    )
    await db_session.execute(text("DELETE FROM eval_results"))
    await db_session.commit()
    from magi.db import get_sessionmaker

    await evaluation._finish(
        get_sessionmaker(),
        row,
        status=EvalRunStatus.DONE,
        metrics={},
        outcomes=[Outcome(None, "q", "off_topic", None, [], True)],
    )
    got = (await mgr.get(f"{RUNS}/{row}")).json()
    assert got["status"] == "failed" and got["error"] == "interrupted"
    assert got["metrics"] is None and got["results"] == []


# --- the metrics ---------------------------------------------------------------------


def outcome(kind: str, rank: int | None, passed: bool | None = None) -> Outcome:
    ok = (rank is not None) if passed is None else passed
    return Outcome(None, "q", kind, rank, [], ok)


def test_metrics_are_fractions_of_the_right_cases() -> None:
    m = compute_metrics(
        [
            outcome("exact", 1),
            outcome("exact", 3),
            outcome("semantic", 7),
            outcome("semantic", None),
            outcome("off_topic", None, True),
            outcome("off_topic", None, False),
            outcome("off_topic", None, True),
        ]
    )
    assert m["overall"] == {
        "recall_at_5": 0.5,  # ranks 1 and 3 of four
        "recall_at_10": 0.75,  # ... and 7
        "mrr": round((1 + 1 / 3 + 1 / 7) / 4, 4),
        "off_topic_rejection": round(2 / 3, 4),
        "cases": 7,
    }
    assert m["by_kind"]["exact"]["recall_at_5"] == 1.0
    assert m["by_kind"]["semantic"] == {
        "recall_at_5": 0.0,
        "recall_at_10": 0.5,
        "mrr": round(1 / 14, 4),
        "off_topic_rejection": None,
        "cases": 2,
    }
    assert set(m["by_kind"]) == {"exact", "semantic", "off_topic"}
    empty = compute_metrics([])
    assert empty == {
        "overall": {
            "recall_at_5": None,
            "recall_at_10": None,
            "mrr": None,
            "off_topic_rejection": None,
            "cases": 0,
        },
        "by_kind": {},
    }


# --- the instance default ------------------------------------------------------------


async def test_the_instance_default_is_in_me(
    viewer: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from magi.config import get_settings

    assert (await viewer.get(f"{API}/auth/me")).json()["model_knowledge_default"] is True
    monkeypatch.setenv("MAGI_MODEL_KNOWLEDGE_DEFAULT", "false")
    get_settings.cache_clear()
    try:
        assert (await viewer.get(f"{API}/auth/me")).json()["model_knowledge_default"] is False
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


# --- command line --------------------------------------------------------------------


def cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        [sys.executable, "-m", "magi.cli", *args],
        env=dict(os.environ),
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=120,
        check=False,
    )


async def run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return await asyncio.to_thread(cli, *args)


async def test_cli_eval_run(mgr: AsyncClient, corpus: Corpus) -> None:
    done = await run_cli("eval", "run")
    assert done.returncode == 1 and "no case" in done.stderr.lower()
    await standard_cases(mgr, corpus)
    done = await run_cli("eval", "run", "--label", "from cli", "--provider", "local")
    assert done.returncode == 0, done.stderr
    lines = done.stdout.splitlines()
    table = [line.split() for line in lines[1:]]
    assert table[0] == [
        "scope",
        "cases",
        "recall_at_5",
        "recall_at_10",
        "mrr",
        "off_topic_rejection",
    ]
    assert table[1] == ["overall", "5", "0.75", "0.75", "0.75", "1.00"]
    assert {row[0] for row in table[2:]} == {"entity", "exact", "off_topic", "semantic"}
    assert SECRET not in done.stdout
    saved = (await mgr.get(RUNS)).json()["items"]
    assert len(saved) == 1 and saved[0]["label"] == "from cli" and saved[0]["status"] == "done"
    assert saved[0]["provider_id"] == "local" and saved[0]["started_by"] is None
    bad = await run_cli("eval", "run", "--provider", "nope")
    assert bad.returncode == 1 and "Unknown provider" in bad.stderr


async def test_cli_eval_export_and_import(mgr: AsyncClient, corpus: Corpus, tmp_path: Path) -> None:
    await standard_cases(mgr, corpus)
    target = tmp_path / "cases.yaml"
    out = await run_cli("eval", "export", str(target))
    assert out.returncode == 0, out.stderr
    exported = target.read_text(encoding="utf-8")
    assert exported.startswith("version: 1") and corpus.cve in exported

    # The file also goes through the API import.
    r = await mgr.post(
        f"{CASES}/import", content=exported.encode(), headers={"Content-Type": "application/yaml"}
    )
    assert r.json() == {"imported": 5}
    back = await run_cli("eval", "import", str(target))
    assert back.returncode == 0, back.stderr
    assert "5 case(s) imported" in back.stdout
    assert (await mgr.get(CASES)).json()["total"] == 15

    broken = tmp_path / "broken.yaml"
    broken.write_text("cases:\n  - question: x\n    kind: nope\n", encoding="utf-8")
    refused = await run_cli("eval", "import", str(broken))
    assert refused.returncode == 1 and "error:" in refused.stderr
    unsafe = tmp_path / "unsafe.yaml"
    unsafe.write_text("cases: !!python/object/apply:os.getcwd []\n", encoding="utf-8")
    assert (await run_cli("eval", "import", str(unsafe))).returncode == 1
    missing = await run_cli("eval", "import", str(tmp_path / "absent.yaml"))
    assert missing.returncode == 1 and "Cannot read" in missing.stderr
    assert (await mgr.get(CASES)).json()["total"] == 15
