"""The second stage of the search: ordering rules, the setting, fallbacks, and what an
evaluation run records. No model is downloaded: the scorers are fakes."""

import time
import uuid
from collections.abc import Iterator, Sequence
from typing import Any

import pytest
from httpx import AsyncClient
from pydantic import ValidationError

from magi.casper import instance_settings
from magi.config import get_settings
from magi.melchior import evaluation, rerank
from magi.melchior.rerank import FakeScorer, OnnxCrossEncoder, RerankUnavailable, ordered
from magi.melchior.search import SearchHit
from tests.conftest import ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.helpers import settings_patch
from tests.test_orchestrator_api import KERBEROS, ask, new_session, shared_doc

API = "/api/v1"


def hit(name: str, reasons: list[str], *, identifier: bool = False, score: float = 0.1) -> Any:
    return SearchHit(
        chunk_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        version_id=uuid.uuid4(),
        title=name,
        collection_id=uuid.uuid4(),
        collection_name="c",
        heading_path="",
        snippet="",
        reasons=reasons,
        scores={r: 0.5 for r in reasons},
        score=score,
        tlp="green",
        doc_type="other",
        tags=[],
        visibility="shared",
        identifier=identifier,
    )


# --- ordering ------------------------------------------------------------------------


def test_identifier_hits_stay_above_everything_else() -> None:
    hits = [
        hit("literal", ["exact"], identifier=True, score=10.1),
        hit("entity", ["entity"], identifier=True, score=10.05),
        hit("words", ["exact"]),
        hit("meaning", ["semantic"]),
    ]
    found = ordered(hits, [0.01, 0.2, 0.9, 0.99])
    assert [h.title for h in found] == ["entity", "literal", "words", "meaning"]
    # The hybrid values are kept; the new score is added.
    assert [(h.score, h.rerank_score) for h in found[:2]] == [(10.05, 0.2), (10.1, 0.01)]
    assert found[0].scores == {"entity": 0.5} and found[0].reasons == ["entity"]


def test_a_full_text_hit_never_falls_below_a_semantic_only_hit_it_was_above() -> None:
    words, meaning = hit("words", ["exact"]), hit("meaning", ["semantic"])
    assert [h.title for h in ordered([words, meaning], [0.1, 0.9])] == ["words", "meaning"]
    # It was below: the cross-encoder decides, both ways.
    assert [h.title for h in ordered([meaning, words], [0.9, 0.1])] == ["meaning", "words"]
    assert [h.title for h in ordered([meaning, words], [0.1, 0.9])] == ["words", "meaning"]


def test_the_ordering_invariants_hold_for_every_small_ranking() -> None:
    import itertools

    kinds = [(["exact"], True), (["entity"], True), (["exact"], False), (["semantic"], False)]
    scores = [0.1, 0.5, 0.9, 0.5]
    for combo in itertools.product(kinds, repeat=4):
        # Hybrid order: identifiers first, as the search returns them.
        hits = sorted(
            (hit(str(i), r, identifier=ident) for i, (r, ident) in enumerate(combo)),
            key=lambda h: not h.identifier,
        )
        for values in itertools.permutations(scores):
            place = {h.title: i for i, h in enumerate(ordered(hits, values))}
            assert len(place) == 4
            for above, below in itertools.combinations(hits, 2):
                if above.reasons != ["semantic"] and below.reasons == ["semantic"]:
                    assert place[above.title] < place[below.title]


def test_meaning_only_hits_follow_the_model_and_unscored_ones_come_last() -> None:
    hits = [hit(n, ["semantic"]) for n in "abcd"]
    found = ordered(hits, [0.1, 0.9, 0.5])
    assert [h.title for h in found] == ["b", "c", "a", "d"]
    assert found[-1].rerank_score is None


# --- model names ---------------------------------------------------------------------


def test_only_a_pinned_model_is_accepted(tmp_path: Any) -> None:
    spec = instance_settings.EDITABLE["rerank_model"]
    assert spec.validate(get_settings().rerank_model)
    assert spec.validate("owner/name@" + "a" * 40)
    for bad in ("owner/name", "owner/name@main", "../x@" + "a" * 40, "", "x"):
        with pytest.raises(ValidationError):
            spec.validate(bad)
    with pytest.raises(RerankUnavailable):
        OnnxCrossEncoder("owner/name", tmp_path)
    assert not OnnxCrossEncoder(get_settings().rerank_model, tmp_path).is_loaded


def test_the_pair_is_truncated_and_scored(tmp_path: Any) -> None:
    import numpy as np

    class Encoding:
        def __init__(self, ids: list[int]) -> None:
            self.ids = ids

    class Tokenizer:
        def encode_batch(self, pairs: list[tuple[str, str]], **_: Any) -> list[Encoding]:
            return [Encoding([0, *([5] * len(text)), 2]) for _q, text in pairs]

        def token_to_id(self, _t: str) -> int:
            return 1

    class Input:
        def __init__(self, name: str) -> None:
            self.name = name

    class Session:
        shapes: list[tuple[int, int]] = []

        def get_inputs(self) -> list[Input]:
            return [Input("input_ids"), Input("attention_mask")]

        def run(self, _names: None, feeds: dict[str, Any]) -> list[Any]:
            ids, mask = feeds["input_ids"], feeds["attention_mask"]
            self.shapes.append(ids.shape)
            assert set(feeds) == {"input_ids", "attention_mask"}
            assert all(row[int(m.sum()) - 1] == 2 for row, m in zip(ids, mask, strict=True))
            return [(mask.sum(axis=1, keepdims=True) - 100).astype(np.float32)]

    model = OnnxCrossEncoder(get_settings().rerank_model, tmp_path)
    model._tokenizer, model._session = Tokenizer(), Session()
    scores = model.score("q", ["x" * 2000, "x" * 98, "x"] + ["y"] * 7)
    assert len(scores) == 10 and scores[0] > 0.99 and scores[1] == pytest.approx(0.5)
    assert scores[2] < 0.01
    assert Session.shapes == [(8, rerank.MAX_SEQUENCE), (2, 3)]


# --- through the API -----------------------------------------------------------------


class Reversed(FakeScorer):
    """Prefers the texts naming ``FAVOURITE``."""

    def score(self, query: str, texts: Sequence[str]) -> list[float]:
        self.calls.append((query, list(texts)))
        return [0.9 if "FAVOURITE" in t else 0.1 for t in texts]


class Broken(FakeScorer):
    def score(self, query: str, texts: Sequence[str]) -> list[float]:
        super().score(query, texts)
        raise RuntimeError("secret path C:/models")


class Slow(FakeScorer):
    def score(self, query: str, texts: Sequence[str]) -> list[float]:
        time.sleep(0.4)
        return super().score(query, texts)


@pytest.fixture(autouse=True)
def _no_scorer_left_behind() -> Iterator[None]:
    yield
    rerank.close_runner()


@pytest.fixture
async def boss(make_user: MakeUser, client_for: ClientFor, fake_embedder: Any) -> AsyncClient:
    return await client_for(await make_user("boss", role="admin"))


async def enable(c: AsyncClient, **more: Any) -> None:
    r = await c.patch(f"{API}/settings", json=settings_patch({"rerank_enabled": True, **more}))
    assert r.status_code == 200, r.text


async def corpus(c: AsyncClient, cid: str) -> tuple[str, str]:
    first = await shared_doc(c, cid, KERBEROS, title="Plain")
    second = await shared_doc(
        c, cid, "FAVOURITE kerberoasting notes about many other unrelated things.", title="Fav"
    )
    return first, second


QUERY = "kerberoasting detection event 4769 RC4"


async def found(c: AsyncClient, query: str = QUERY, **body: Any) -> list[dict[str, Any]]:
    r = await c.post(f"{API}/search", json={"query": query, **body})
    assert r.status_code == 200, r.text
    return list(r.json()["items"])


@pytest.mark.integration
async def test_off_by_default_and_on_it_orders_the_results(
    boss: AsyncClient, general_id: str
) -> None:
    scorer = Reversed()
    rerank.set_scorer(scorer)
    plain, fav = await corpus(boss, general_id)
    before = await found(boss, "kerberoasting")
    assert scorer.calls == [] and all(h["rerank_score"] is None for h in before)

    await enable(boss)
    after = await found(boss, "kerberoasting")
    assert [h["document_id"] for h in after] == [fav, plain]
    assert [h["rerank_score"] for h in after] == [0.9, 0.1]
    assert {h["document_id"]: h["score"] for h in after} == {
        h["document_id"]: h["score"] for h in before
    }
    # The best of the wider search comes back even when one result is asked for.
    assert [h["document_id"] for h in await found(boss, "kerberoasting", limit=1)] == [fav]
    assert "text" not in after[0] and "identifier" not in after[0]


@pytest.mark.integration
@pytest.mark.parametrize("kind", ["broken", "slow"])
async def test_a_failing_model_leaves_the_hybrid_order_and_a_note(
    boss: AsyncClient, general_id: str, kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    await corpus(boss, general_id)
    before = [h["document_id"] for h in await found(boss)]
    scorer = Broken() if kind == "broken" else Slow()
    rerank.set_scorer(scorer)
    monkeypatch.setattr(rerank, "SCORE_TIMEOUT_SECONDS", 0.05 if kind == "slow" else 5.0)
    await enable(boss)
    after = await found(boss)
    assert [h["document_id"] for h in after] == before
    assert all(h["rerank_score"] is None for h in after)
    state = (await boss.get(f"{API}/status")).json()["melchior"]
    assert state["details"]["reranker"]["state"] == "unavailable"
    note = state["details"]["reranker"]["note"]
    assert ("in time" if kind == "slow" else "RuntimeError") in note and "C:/" not in note
    assert state["status"] != "down"
    # Not asked again at every question.
    calls = len(scorer.calls)
    await found(boss)
    assert kind == "slow" or len(scorer.calls) == calls


async def test_a_model_that_cannot_load_is_not_waited_for(monkeypatch: pytest.MonkeyPatch) -> None:
    class Missing(FakeScorer):
        is_loaded = False
        loads = 0

        def load(self) -> None:
            self.loads += 1
            raise RerankUnavailable("no network")

    scorer = Missing()
    runner = rerank.RerankRunner(scorer)
    assert await runner.score("q", ["a"]) is None  # loading in the background
    assert await runner.score("q", ["a"], patient=True) is None
    assert runner.state == "unavailable" and "could not be loaded" in (runner.note or "")
    assert await runner.score("q", ["a"], patient=True) is None
    assert scorer.loads == 1 and scorer.calls == []
    runner.close()


@pytest.mark.integration
async def test_an_answer_uses_the_new_order_and_records_the_score(
    boss: AsyncClient, general_id: str, fake_provider: FakeProvider
) -> None:
    _, fav = await corpus(boss, general_id)
    rerank.set_scorer(Reversed())
    await enable(boss)
    sid = await new_session(boss)
    await ask(boss, sid, "how do I detect kerberoasting in general")
    answer = (await boss.get(f"{API}/sessions/{sid}/messages")).json()["items"][1]
    ctx = (await boss.get(f"{API}/sessions/{sid}/messages/{answer['id']}/context")).json()
    assert ctx["items"][0]["document_id"] == fav and ctx["items"][0]["label"] == "S1"
    assert ctx["items"][0]["scores"]["rerank_score"] == 0.9


@pytest.mark.integration
async def test_runs_record_the_second_stage(boss: AsyncClient, general_id: str) -> None:
    _, fav = await corpus(boss, general_id)
    r = await boss.post(
        f"{API}/evaluation/cases",
        json={"question": "kerberoasting", "kind": "semantic", "expected_document_ids": [fav]},
    )
    assert r.status_code == 201, r.text

    async def run() -> dict[str, Any]:
        started = await boss.post(f"{API}/evaluation/runs", json={})
        assert started.status_code == 202, started.text
        await evaluation.manager.join()
        got = await boss.get(f"{API}/evaluation/runs/{started.json()['id']}")
        return dict(got.json())

    off = await run()
    assert off["settings"]["rerank"] == {"enabled": False, "model": None, "top_n": None}
    rerank.set_scorer(Reversed())
    await enable(boss, rerank_top_n=12)
    on = await run()
    model = get_settings().rerank_model
    assert on["settings"]["rerank"] == {
        "enabled": True,
        "model": model,
        "top_n": 12,
        "fallbacks": 0,
    }
    assert on["results"][0]["hit_rank"] == 1
    rerank.set_scorer(Broken())
    assert (await run())["settings"]["rerank"]["fallbacks"] == 1


@pytest.mark.parametrize("case", ["too large", "missing file", "fits", "cached"])
async def test_the_size_is_checked_before_any_download(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    import huggingface_hub

    downloads: list[str] = []
    lookups: list[str] = []

    class File:
        def __init__(self, path: str, size: int) -> None:
            self.path, self.size = path, size

    class Api:
        def get_paths_info(self, repo: str, paths: list[str], *, revision: str) -> list[File]:
            lookups.append(f"{repo}@{revision}")
            big = rerank.MAX_MODEL_BYTES if case == "too large" else 1000
            files = [File("tokenizer.json", 10), File("onnx/model.onnx", big)]
            return files[:1] if case == "missing file" else files

    def download(_repo: str, filename: str, **_: Any) -> str:
        downloads.append(filename)
        raise OSError("offline")

    monkeypatch.setattr(huggingface_hub, "HfApi", Api)
    monkeypatch.setattr(huggingface_hub, "hf_hub_download", download)
    monkeypatch.setattr(
        huggingface_hub,
        "try_to_load_from_cache",
        lambda *_a, **_k: "/a/path" if case == "cached" else None,
    )
    runner = rerank.RerankRunner(OnnxCrossEncoder("owner/name@" + "a" * 40, tmp_path))
    assert await runner.score("q", ["a"], patient=True) is None
    note = runner.note or ""
    runner.close()
    assert runner.state == "unavailable"
    if case in ("fits", "cached"):
        assert downloads == ["tokenizer.json"] and "RerankUnavailable" in note
        assert lookups == ([] if case == "cached" else ["owner/name@" + "a" * 40])
    else:
        assert downloads == []
        assert ("2 GiB" if case == "too large" else "onnx/model.onnx") in note
