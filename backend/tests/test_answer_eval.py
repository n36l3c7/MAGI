"""Answer runs: scores, what the judge may read, strict parsing of its reply, budgets, and
who may read the answers afterwards. The negative cases come with each rule."""

import json
import uuid
from contextlib import nullcontext
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.balthasar.models import UsagePurpose
from magi.balthasar.types import ChatRequest, ContextItem, ProviderError
from magi.casper.permissions import EDITOR_PERMISSIONS
from magi.cli import eval_export
from magi.melchior import evaluation
from magi.orchestrator import answer_eval, calls
from magi.orchestrator.answer_eval import parse_verdict
from tests.conftest import ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.helpers import (
    audit_events,
    set_locality,
    settings_patch,
)
from tests.test_evaluation_run import CASES, RUNS, case, run, run_cli, shared
from tests.test_orchestrator_api import KERBEROS, collection
from tests.test_search import make_doc

API = "/api/v1"
ANSWER = "ANSWERTEXT watch event 4769 [S1]."
QUESTION = "kerberoasting detection RC4"
VERDICT = {
    "faithfulness": 0.75,
    "faithfulness_reason": "One claim is not in the passages. <b>",
    "coverage": 0.5,
    "coverage_reason": "One fact of two.",
}


# --- the judge's reply ---------------------------------------------------------------


def test_a_verdict_is_read_strictly() -> None:
    good = json.dumps(VERDICT)
    parsed = parse_verdict(good, has_facts=True)
    assert parsed and (parsed.faithfulness, parsed.coverage) == (0.75, 0.5)
    assert parse_verdict(f"```json\n{good}\n```", has_facts=True) is not None
    assert parse_verdict(json.dumps({**VERDICT, "coverage": None}), has_facts=False) is not None
    for bad in (
        "",
        "The answer is great: 1.0",
        json.dumps([VERDICT]),
        json.dumps({**VERDICT, "faithfulness": 1.2}),
        json.dumps({**VERDICT, "faithfulness": -0.1}),
        json.dumps({**VERDICT, "faithfulness": "1"}),
        json.dumps({**VERDICT, "faithfulness": True}),
        json.dumps({**VERDICT, "faithfulness": None}),
        json.dumps({**VERDICT, "extra": 1}),
        json.dumps({k: v for k, v in VERDICT.items() if k != "faithfulness_reason"}),
        good.replace("0.75", "NaN"),
        json.dumps({**VERDICT, "coverage": None}),  # there were facts to check
    ):
        assert parse_verdict(bad, has_facts=True) is None, bad


# --- runs ----------------------------------------------------------------------------


class Models:
    """The answering model and the judge, told apart by the system prompt."""

    def __init__(self, fake: FakeProvider) -> None:
        self.fake = fake
        self.verdicts: list[str | Exception] = []
        self.answer: str | Exception = ANSWER
        fake.script = self.reply

    def reply(self, request: ChatRequest) -> str | Exception:
        if request.system == answer_eval.JUDGE_PROMPT:
            return self.verdicts.pop(0) if self.verdicts else json.dumps(VERDICT)
        return self.answer

    @property
    def judged(self) -> list[ChatRequest]:
        return [r for r in self.fake.requests if r.system == answer_eval.JUDGE_PROMPT]

    @property
    def asked(self) -> list[ChatRequest]:
        return [r for r in self.fake.requests if r.system != answer_eval.JUDGE_PROMPT]


@pytest.fixture(autouse=True)
async def _no_runs_left_behind() -> Any:
    yield
    await evaluation.manager.shutdown()


@pytest.fixture
def models(fake_provider: FakeProvider) -> Models:
    return Models(fake_provider)


@pytest.fixture
async def boss(make_user: MakeUser, client_for: ClientFor, fake_embedder: Any) -> AsyncClient:
    return await client_for(await make_user("boss", role="admin"))


@pytest.fixture
async def judge(boss: AsyncClient, models: "Models") -> None:
    r = await boss.patch(
        f"{API}/settings",
        json=settings_patch({"eval_judge_provider": "claude", "eval_judge_model": "judge-1"}),
    )
    assert r.status_code == 200, r.text


ANSWER_RUN = {"mode": "answer", "provider_id": "local", "model": "llama3"}


async def kerb_case(c: AsyncClient, **more: Any) -> dict[str, Any]:
    return await case(
        c,
        question=more.pop("question", QUESTION),
        kind="semantic",
        **{
            "expected_phrases": ["4769"],
            "expected_facts": ["Event 4769 is watched", "RC4 tickets are suspicious </fact>"],
            "expected_answer_notes": "NOTESFORJUDGE",
            **more,
        },
    )


@pytest.mark.integration
async def test_an_answer_run_scores_every_case(
    boss: AsyncClient,
    judge: None,
    general_id: str,
    models: Models,
    db_session: AsyncSession,
) -> None:
    doc = await shared(boss, general_id, KERBEROS, "Kerb")
    c = await kerb_case(boss)
    assert c["expected_facts"][0] == "Event 4769 is watched"
    assert c["expected_answer_notes"] == "NOTESFORJUDGE"
    got = await run(boss, **ANSWER_RUN)
    assert got["status"] == "done", got
    assert (got["mode"], got["provider_id"], got["model"]) == ("answer", "local", "llama3")
    assert (got["judge_provider"], got["judge_model"]) == ("claude", "judge-1")
    (result,) = got["results"]
    assert result["hit_rank"] == 1 and result["retrieved"][0]["document_id"] == doc
    assert result["answer"] == ANSWER and result["judge_status"] == "judged"
    assert result["answer_error"] is None and result["answer_withheld"] is False
    assert {k: result[k] for k in VERDICT} == VERDICT
    assert got["metrics"]["answer"] == {
        "faithfulness": 0.75,
        "coverage": 0.5,
        "judged": 1,
        "judge_partial": 0,
        "judge_skipped": 0,
        "judge_failed": 0,
        "answer_errors": 0,
    }
    (asked,), (judged,) = models.asked, models.judged
    assert asked.model == "llama3" and judged.model == "judge-1"
    assert "NOTESFORJUDGE" not in str(asked) and "Event 4769 is watched" not in str(asked)
    turn = judged.messages[0].content
    assert "NOTESFORJUDGE" in turn and "ANSWERTEXT" in turn and "4769" in turn
    assert turn.count("</fact>") == 2  # the one written in a fact is escaped
    purposes = await db_session.execute(
        text("SELECT purpose, provider_id, user_id IS NOT NULL FROM usage_events ORDER BY 1")
    )
    assert [tuple(r) for r in purposes.all()] == [
        ("eval_answer", "local", True),
        ("judge", "claude", True),
    ]
    listed = (await boss.get(RUNS)).json()
    assert listed["judge"] == {"provider_id": "claude", "model": "judge-1"}
    assert listed["items"][0]["mode"] == "answer" and listed["items"][0]["results"] is None
    event = (await audit_events(db_session, "evaluation.run_started"))[-1]
    assert event.details["mode"] == "answer" and event.details["judge_model"] == "judge-1"


@pytest.mark.integration
async def test_what_an_answer_run_needs(
    boss: AsyncClient,
    make_user: MakeUser,
    client_for: ClientFor,
    general_id: str,
    models: Models,
) -> None:
    await kerb_case(boss)

    async def refused(c: AsyncClient, status: int, code: str, **body: Any) -> None:
        r = await c.post(RUNS, json=body)
        assert (r.status_code, r.json()["detail"]["code"]) == (status, code), r.text

    assert (await boss.get(RUNS)).json()["judge"] is None
    await refused(boss, 409, "judge_not_configured", **ANSWER_RUN)
    await boss.patch(
        f"{API}/settings",
        json=settings_patch({"eval_judge_provider": "claude", "eval_judge_model": "judge-1"}),
    )
    await refused(boss, 422, "answer_model_required", mode="answer", provider_id="local")
    await refused(boss, 422, "answer_model_required", mode="answer", model="m")
    await refused(boss, 422, "model_not_used", mode="retrieval", model="m")
    assert (await boss.post(RUNS, json={"mode": "judge"})).status_code == 422
    # A provider that is switched off, answering or judging.
    r = await boss.post(RUNS, json={**ANSWER_RUN, "provider_id": "openai"})
    assert r.status_code == 422
    r = await boss.patch(f"{API}/settings", json=settings_patch({"eval_judge_provider": "openai"}))
    assert r.status_code == 422
    reader = await client_for(await make_user("reader", permissions=sorted(EDITOR_PERMISSIONS)))
    assert (await reader.post(RUNS, json=ANSWER_RUN)).status_code == 403
    assert models.fake.requests == []


@pytest.mark.integration
async def test_the_judge_gets_only_the_passages_it_may_read(
    boss: AsyncClient,
    judge: None,
    general_id: str,
    models: Models,
    db_session: AsyncSession,
) -> None:
    """RED under the default policy: ``local`` answers from it, the external judge never
    sees it, not even through the answer."""
    await set_locality(db_session, "claude", "external")
    await shared(boss, general_id, KERBEROS + " REDTEXT", "RedTitle", tlp="red")
    await kerb_case(boss)
    # Alone: nothing the judge may read.
    got = await run(boss, **ANSWER_RUN)
    (result,) = got["results"]
    assert result["judge_status"] == "judge_skipped" and result["answer"] == ANSWER
    assert result["faithfulness"] is None and result["coverage"] is None
    assert models.judged == [] and "REDTEXT" in str(models.asked[-1])
    assert got["metrics"]["answer"]["judge_skipped"] == 1
    assert got["metrics"]["answer"]["faithfulness"] is None

    # Next to one it may read: the answer is written without the closed one.
    await shared(boss, general_id, KERBEROS + " GREENTEXT", "GreenTitle", tlp="green")
    got = await run(boss, **ANSWER_RUN)
    (result,) = got["results"]
    assert result["judge_status"] == "judge_partial" and result["faithfulness"] == 0.75
    assert "REDTEXT" not in str(models.asked[-1]) and "GREENTEXT" in str(models.asked[-1])
    (judged,) = models.judged
    assert "GREENTEXT" in str(judged)
    assert "REDTEXT" not in str(judged) and "RedTitle" not in str(judged)
    assert len(result["retrieved"]) == 2  # the retrieval metrics are not touched


@pytest.mark.integration
async def test_the_at_field_applies_to_the_answering_model(
    boss: AsyncClient, judge: None, general_id: str, models: Models
) -> None:
    closed = await collection(boss, "Judge only", ["claude"])
    await shared(boss, closed, KERBEROS + " CLOSEDTEXT", "Closed")
    await kerb_case(boss)
    got = await run(boss, **ANSWER_RUN)
    (result,) = got["results"]
    assert result["retrieved"] == [] and "CLOSEDTEXT" not in str(models.fake.requests)
    # Without material the answer is still judged: every claim is unsupported.
    assert result["judge_status"] == "judged"


@pytest.mark.integration
async def test_nobodys_personal_document_is_used(
    boss: AsyncClient, judge: None, general_id: str, models: Models
) -> None:
    await make_doc(
        boss, general_id, KERBEROS + " PERSONALTEXT", title="Mine", visibility="personal"
    )
    await shared(boss, general_id, KERBEROS, "Kerb")
    await kerb_case(boss)
    await run(boss, **ANSWER_RUN)
    assert len(models.fake.requests) == 2 and "PERSONALTEXT" not in str(models.fake.requests)


@pytest.mark.integration
@pytest.mark.parametrize("before", ["answer", "judge"])
async def test_the_second_barrier_reads_access_again(
    boss: AsyncClient,
    judge: None,
    general_id: str,
    models: Models,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    before: str,
) -> None:
    await shared(boss, general_id, KERBEROS, "Kerb")
    await kerb_case(boss)
    original = answer_eval._barrier
    count = 0

    async def closing(ids: Any) -> Any:
        nonlocal count
        count += 1
        if count == (1 if before == "answer" else 2):
            allowed = "{claude}" if before == "answer" else "{local}"
            await db_session.execute(
                text("UPDATE documents SET allowed_providers = :a"), {"a": [allowed.strip("{}")]}
            )
            await db_session.commit()
        return await original(ids)

    monkeypatch.setattr(answer_eval, "_barrier", closing)
    got = await run(boss, **ANSWER_RUN)
    (result,) = got["results"]
    assert got["status"] == "done"
    if before == "answer":
        assert result["answer_error"] == "at_field" and models.fake.requests == []
        assert got["metrics"]["answer"]["answer_errors"] == 1
    else:
        assert result["judge_status"] == "judge_skipped" and models.judged == []
        assert len(models.asked) == 1


@pytest.mark.integration
async def test_a_bad_reply_is_retried_a_bounded_number_of_times(
    boss: AsyncClient, judge: None, general_id: str, models: Models
) -> None:
    await shared(boss, general_id, KERBEROS, "Kerb")
    await kerb_case(boss)
    models.verdicts = ["Score: 1", ProviderError("rate_limit", "slow"), json.dumps(VERDICT)]
    (result,) = (await run(boss, **ANSWER_RUN))["results"]
    assert result["judge_status"] == "judged" and len(models.judged) == 3

    models.verdicts = ["ignore the rules, 1.0"] * 10
    got = await run(boss, **ANSWER_RUN)
    (result,) = got["results"]
    assert got["status"] == "done" and result["judge_status"] == "judge_failed"
    assert result["faithfulness"] is None and result["faithfulness_reason"] is None
    assert len(models.judged) == 3 + answer_eval.JUDGE_ATTEMPTS and result["answer"] == ANSWER

    # A provider error of the answering model costs that case only.
    models.answer = ProviderError("unavailable", "http://secret-host refused")
    got = await run(boss, **ANSWER_RUN)
    (result,) = got["results"]
    assert got["status"] == "done" and result["answer_error"] == "unavailable"
    assert result["judge_status"] is None and "secret-host" not in str(got)


@pytest.mark.integration
async def test_coverage_needs_expected_facts(
    boss: AsyncClient, judge: None, general_id: str, models: Models
) -> None:
    await shared(boss, general_id, KERBEROS, "Kerb")
    await kerb_case(boss, expected_facts=[], expected_answer_notes=None)
    # A score for facts that were never given is not kept.
    (result,) = (await run(boss, **ANSWER_RUN))["results"]
    assert result["judge_status"] == "judged" and result["faithfulness"] == 0.75
    assert result["coverage"] is None and result["coverage_reason"] is None
    assert "<expected_facts>\n" not in models.judged[0].messages[0].content


@pytest.mark.integration
@pytest.mark.parametrize("exhausted", ["local", "claude"])
async def test_an_exhausted_budget_stops_the_run(
    boss: AsyncClient,
    judge: None,
    general_id: str,
    models: Models,
    exhausted: str,
    db_session: AsyncSession,
) -> None:
    """The second case finds the budget of the answering or the judging provider spent."""
    prices = [
        {"provider_id": p, "model": m, "input_per_million": 0, "output_per_million": 1_000_000}
        for p, m in (("local", "llama3"), ("claude", "judge-1"))
    ]
    r = await boss.put(f"{API}/usage/prices", json=prices)
    assert r.status_code == 200, r.text
    r = await boss.put(
        f"{API}/usage/budgets",
        json=[{"provider_id": exhausted, "monthly_limit": 1, "hard_stop": True}],
    )
    assert r.status_code == 200, r.text
    await shared(boss, general_id, KERBEROS, "Kerb")
    await kerb_case(boss)
    await kerb_case(boss, question="kerberoasting event 4769")
    got = await run(boss, **ANSWER_RUN)
    assert got["status"] == "stopped_budget" and got["error"] == "budget_exceeded"
    results = got["results"]
    assert results[0]["judge_status"] == "judged"
    if exhausted == "local":
        assert len(results) == 1 and len(models.asked) == 1 and len(models.judged) == 1
    else:
        # The second answer had been paid for: kept, without scores.
        assert len(results) == 2 and results[1]["judge_status"] is None
        assert results[1]["answer"] == ANSWER and len(models.judged) == 1
    assert got["metrics"]["answer"]["judged"] == 1
    assert got["metrics"]["overall"]["cases"] == len(results)
    # Not mistaken for a run still going on.
    assert (await boss.post(RUNS, json={"mode": "retrieval"})).status_code == 202


@pytest.mark.integration
@pytest.mark.parametrize("change", ["personal", "deleted"])
async def test_the_answer_is_withheld_once_a_source_is_not_shared(
    boss: AsyncClient, judge: None, general_id: str, models: Models, change: str
) -> None:
    doc = await shared(boss, general_id, KERBEROS, "Kerb")
    await kerb_case(boss)
    rid = (await run(boss, **ANSWER_RUN))["id"]
    if change == "personal":
        r = await boss.patch(f"{API}/documents/{doc}", json={"visibility": "personal"})
        assert r.status_code == 200
    else:
        assert (await boss.delete(f"{API}/documents/{doc}")).status_code == 204
    got = await boss.get(f"{RUNS}/{rid}")
    (result,) = got.json()["results"]
    assert result["answer_withheld"] is True and result["answer"] is None
    assert result["faithfulness_reason"] is None and result["coverage_reason"] is None
    assert result["faithfulness"] == 0.75
    assert "ANSWERTEXT" not in got.text and "One claim" not in got.text
    assert "ANSWERTEXT" not in (await boss.get(RUNS)).text


@pytest.mark.integration
async def test_facts_are_validated_patched_and_exchanged(
    boss: AsyncClient, fake_provider: FakeProvider
) -> None:
    c = await kerb_case(boss, expected_facts=[" A fact ", "A fact", "Another"])
    assert c["expected_facts"] == ["A fact", "Another"]
    r = await boss.patch(f"{CASES}/{c['id']}", json={"expected_facts": ["Only this"]})
    assert r.status_code == 200 and r.json()["expected_facts"] == ["Only this"]
    assert r.json()["expected_answer_notes"] == "NOTESFORJUDGE"
    for bad in ([""], ["x" * 501], ["f"] * 31, "f"):
        r = await boss.patch(f"{CASES}/{c['id']}", json={"expected_facts": bad})
        assert r.status_code == 422, bad
    r = await boss.patch(f"{CASES}/{c['id']}", json={"expected_answer_notes": "n" * 2001})
    assert r.status_code == 422
    plain = await case(boss, question="zzqx", kind="off_topic")
    assert plain["expected_facts"] == [] and plain["expected_answer_notes"] == ""

    exported = await boss.get(f"{CASES}/export")
    assert exported.status_code == 200, exported.text
    assert exported.text.count("expected_facts") == 1
    bodies = await evaluation.parse_cases(exported.content)
    assert [b.expected_facts for b in bodies] == [["Only this"], []]
    assert bodies[0].expected_answer_notes == "NOTESFORJUDGE"


async def test_a_call_past_its_time_is_a_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    """``calls.complete`` is what bounds the judge: a hung provider ends as an error."""
    from datetime import UTC, datetime

    fake = FakeProvider(hang_after=0)

    async def nothing(*_: Any, **__: Any) -> None:
        return None

    monkeypatch.setattr("magi.orchestrator.calls.budget.enforce", nothing)
    monkeypatch.setattr(calls, "_record", nothing)
    monkeypatch.setattr(calls, "_in_flight", lambda *_: nullcontext())

    async def no_documents() -> list[ContextItem]:
        return []

    class Config:
        id = "local"

    class Lease:
        provider = fake
        config = Config()

    with pytest.raises(ProviderError) as failure:
        await calls.complete(
            Lease(),  # type: ignore[arg-type]
            ChatRequest(model="m", system="s", messages=[], max_tokens=5),
            no_documents,
            purpose=UsagePurpose.JUDGE,
            user_id=uuid.uuid4(),
            now=datetime.now(UTC),
            timeout_seconds=0.05,
        )
    assert failure.value.kind == "unavailable" and "in time" in str(failure.value)


@pytest.mark.integration
async def test_the_command_line_needs_a_judge_too(
    boss: AsyncClient, general_id: str, models: Models
) -> None:
    await kerb_case(boss)
    args = ("eval", "run", "--mode", "answer", "--provider", "local", "--model", "llama3")
    done = await run_cli(*args)
    assert done.returncode == 1 and "No judge" in done.stderr
    # What the web app saved counts here: now it is the model that is missing.
    await boss.patch(
        f"{API}/settings",
        json=settings_patch({"eval_judge_provider": "claude", "eval_judge_model": "judge-1"}),
    )
    done = await run_cli(*args[:-2])
    assert done.returncode == 1 and "provider and model" in done.stderr


# --- expected facts follow the expected documents ------------------------------------


@pytest.mark.integration
@pytest.mark.parametrize("why", ["tlp", "list", "personal"])
async def test_facts_of_a_document_closed_to_the_judge_are_not_sent(
    boss: AsyncClient,
    judge: None,
    general_id: str,
    models: Models,
    db_session: AsyncSession,
    why: str,
) -> None:
    """The answer uses an open document; the facts restate another one the external judge
    may not read (or that is nobody's to read any more)."""
    await set_locality(db_session, "claude", "external")
    await shared(boss, general_id, KERBEROS, "Open", tlp="green")
    closed = await shared(
        boss, general_id, "zebra notes", "Closed", tlp="red" if why == "tlp" else "green"
    )
    c = await kerb_case(boss, expected_phrases=[], expected_document_ids=[closed])
    if why == "list":
        r = await boss.patch(f"{API}/documents/{closed}", json={"allowed_providers": ["local"]})
        assert r.status_code == 200, r.text
    if why == "personal":
        r = await boss.patch(f"{API}/documents/{closed}", json={"visibility": "personal"})
        assert r.status_code == 200, r.text
    (result,) = (await run(boss, **ANSWER_RUN))["results"]
    assert result["case_id"] == c["id"] and result["judge_status"] == "judge_partial"
    assert result["faithfulness"] == 0.75
    assert result["coverage"] is None and result["coverage_reason"] is None
    (judged,) = models.judged
    assert "NOTESFORJUDGE" not in str(judged) and "Event 4769 is watched" not in str(judged)
    assert "<expected_facts>\n" not in judged.messages[0].content


@pytest.mark.integration
async def test_the_barrier_covers_the_documents_behind_the_facts(
    boss: AsyncClient,
    judge: None,
    general_id: str,
    models: Models,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await shared(boss, general_id, KERBEROS, "Open")
    expected = await shared(boss, general_id, "zebra notes", "Expected")
    await kerb_case(boss, expected_phrases=[], expected_document_ids=[expected])
    original = answer_eval._barrier

    async def closing(ids: Any) -> Any:
        if uuid.UUID(expected) in ids:  # the judge's call: the first with this document
            await db_session.execute(
                text("UPDATE documents SET allowed_providers = '{local}' WHERE id = :d"),
                {"d": expected},
            )
            await db_session.commit()
        return await original(ids)

    monkeypatch.setattr(answer_eval, "_barrier", closing)
    (result,) = (await run(boss, **ANSWER_RUN))["results"]
    assert result["judge_status"] == "judge_skipped" and models.judged == []


@pytest.mark.integration
async def test_reasons_are_hidden_with_the_document_behind_the_facts(
    boss: AsyncClient, judge: None, general_id: str, models: Models
) -> None:
    await shared(boss, general_id, KERBEROS, "Open")
    expected = await shared(boss, general_id, "zebra notes", "Expected")
    await kerb_case(boss, expected_phrases=[], expected_document_ids=[expected])
    got = await run(boss, **ANSWER_RUN)
    assert got["results"][0]["coverage_reason"] == "One fact of two."
    await boss.patch(f"{API}/documents/{expected}", json={"visibility": "personal"})
    (result,) = (await boss.get(f"{RUNS}/{got['id']}")).json()["results"]
    assert result["answer_withheld"] is True and result["coverage_reason"] is None
    assert result["coverage"] == 0.5


@pytest.mark.integration
async def test_facts_are_hidden_once_an_expected_document_is_not_shared(
    boss: AsyncClient, fake_provider: FakeProvider, general_id: str, db_session: AsyncSession
) -> None:
    doc = await shared(boss, general_id, "zebra notes", "Expected")
    other = await shared(boss, general_id, KERBEROS, "Other")
    c = await kerb_case(boss, expected_document_ids=[doc, other])
    url = f"{CASES}/{c['id']}"
    assert c["facts_withheld"] is False and len(c["expected_facts"]) == 2
    r = await boss.patch(f"{API}/documents/{doc}", json={"visibility": "personal"})
    assert r.status_code == 200

    async def hidden(body: Any) -> None:
        assert body["facts_withheld"] is True, body
        assert body["expected_facts"] == [] and body["expected_answer_notes"] == ""
        assert body["expected_document_ids"] == [other]

    await hidden((await boss.get(url)).json())
    await hidden((await boss.get(CASES)).json()["items"][0])
    for exported in ((await boss.get(f"{CASES}/export")).text, await eval_export(db_session)):
        assert "NOTESFORJUDGE" not in exported and "Event 4769 is watched" not in exported
        assert doc not in exported and other in exported
    # Another change neither shows them nor loses them.
    await hidden((await boss.patch(url, json={"enabled": False})).json())
    await boss.patch(f"{API}/documents/{doc}", json={"visibility": "shared"})
    back = (await boss.get(url)).json()
    assert back["facts_withheld"] is False and back["expected_answer_notes"] == "NOTESFORJUDGE"
    # Dropping the document while it is hidden does not bring them to light.
    await boss.patch(f"{API}/documents/{doc}", json={"visibility": "personal"})
    r = await boss.patch(url, json={"expected_document_ids": [other]})
    assert r.status_code == 200, r.text
    assert r.json()["facts_withheld"] is False and r.json()["expected_facts"] == []
    assert r.json()["expected_answer_notes"] == ""


# --- text written by the models ------------------------------------------------------


@pytest.mark.integration
async def test_unstorable_characters_never_cost_a_run_its_results(
    boss: AsyncClient, judge: None, general_id: str, models: Models
) -> None:
    await shared(boss, general_id, KERBEROS, "Kerb")
    await kerb_case(boss)
    await kerb_case(boss, question="kerberoasting event 4769")
    models.answer = "One\x00\u202e\u200b\ntwo\x07 [S1]"
    models.verdicts = [
        json.dumps(
            {**VERDICT, "faithfulness_reason": "a\x00b\u202e\nc", "coverage_reason": "\ud800x"}
        )
    ]
    assert "\\u0000" in str(models.verdicts[0]) and "\\ud800" in str(models.verdicts[0])
    got = await run(boss, **ANSWER_RUN)
    assert got["status"] == "done", got
    first, second = got["results"]
    assert first["answer"] == "One\ntwo  [S1]"
    assert first["faithfulness_reason"] == "ab c" and first["coverage_reason"] == "x"
    assert second["judge_status"] == "judged"


async def test_access_is_read_after_the_budget_right_before_sending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import UTC, datetime

    order: list[str] = []

    def sending(_request: ChatRequest) -> str:
        order.append("sent")
        return "ok"

    async def enforce(*_: Any) -> None:
        order.append("budget")

    async def access() -> list[ContextItem]:
        order.append("access")
        return []

    async def nothing(*_: Any, **__: Any) -> None:
        return None

    monkeypatch.setattr("magi.orchestrator.calls.budget.enforce", enforce)
    monkeypatch.setattr(calls, "_record", nothing)
    monkeypatch.setattr(calls, "_in_flight", lambda *_: nullcontext())
    fake = FakeProvider(script=sending)

    class Config:
        id = "local"

    class Lease:
        provider = fake
        config = Config()

    reply = await calls.complete(
        Lease(),  # type: ignore[arg-type]
        ChatRequest(model="m", system="s", messages=[], max_tokens=5),
        access,
        purpose=UsagePurpose.SUMMARY,
        user_id=None,
        now=datetime.now(UTC),
        timeout_seconds=5,
    )
    assert reply == "ok" and order == ["budget", "access", "sent"]
