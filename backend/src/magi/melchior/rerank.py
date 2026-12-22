"""Second stage of the hybrid search: a local cross-encoder orders the best results.

The model runs with ONNX Runtime on CPU, in a thread of its own, from the same cache as
the embedding model; nothing leaves the machine. It is optional (``rerank_enabled``) and
never in the way: while the model is missing, loading, slow or broken, the hybrid order
stands and ``status`` says why. The first use starts the download in the background and
does not wait for it (an evaluation run does).

Ordering rules (``ordered``):

- a chunk found by an identifier (a literal or an entity) stays above every chunk found
  only by words or by meaning, as in the hybrid ranking;
- a full-text (``exact``) hit is never moved below a hit found only by meaning that the
  hybrid ranking had placed under it.

Everything else follows the cross-encoder. ``score``, ``scores`` and ``reasons`` keep
their hybrid values; ``rerank_score`` is added.
"""

import asyncio
import logging
import math
import re
import threading
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Protocol

from magi.casper import instance_settings
from magi.config import DEFAULT_RERANK_MODEL, Settings, get_settings
from magi.melchior.search import MAX_LIMIT, REASON_ENTITY, REASON_EXACT, SearchHit

log = logging.getLogger(__name__)

# Revision of the default model: weights never change under a measured setup.
_DEFAULT_REVISION = "1427fd652930e4ba29e8149678df786c240d8825"
_ONNX_FILE = "onnx/model.onnx"
_TOKENIZER_FILE = "tokenizer.json"
MAX_SEQUENCE = 512
BATCH_SIZE = 8
# The files of a model may not be larger than this altogether (the default is about 470 MB).
MAX_MODEL_BYTES = 2 * 1024**3

# A question waits this long for the scores, then keeps the hybrid order.
SCORE_TIMEOUT_SECONDS = 10.0
# An evaluation run may wait for the first download and for a slow machine.
PATIENT_LOAD_TIMEOUT_SECONDS = 900.0
PATIENT_SCORE_TIMEOUT_SECONDS = 120.0
RETRY_SECONDS = 60.0


class RerankUnavailable(RuntimeError):
    """The cross-encoder could not be loaded or gave no usable scores."""


class ModelRefused(RerankUnavailable):
    """The model is not acceptable. The message is written here: it can be shown."""


class Scorer(Protocol):
    """Synchronous cross-encoder: one relevance score in 0..1 per text."""

    @property
    def model_name(self) -> str: ...

    @property
    def is_loaded(self) -> bool: ...

    def load(self) -> None: ...

    def score(self, query: str, texts: Sequence[str]) -> list[float]: ...


class FakeScorer:
    """Share of the query's words found in the text. For tests: records its calls."""

    model_name = "fake/word-overlap"
    is_loaded = True

    def __init__(self) -> None:
        self.calls: list[tuple[str, list[str]]] = []

    def load(self) -> None:
        return None

    def score(self, query: str, texts: Sequence[str]) -> list[float]:
        self.calls.append((query, list(texts)))
        words = set(re.findall(r"\w+", query.lower()))
        return [
            len(words & set(re.findall(r"\w+", t.lower()))) / len(words) if words else 0.0
            for t in texts
        ]


class OnnxCrossEncoder:
    """A sequence-pair classifier with one output, exported to ONNX."""

    def __init__(self, model: str, cache_dir: Path, *, threads: int = 0) -> None:
        name, _, revision = model.partition("@")
        if not revision:
            if name != DEFAULT_RERANK_MODEL:
                raise RerankUnavailable(f"Refusing to load {name} without a pinned revision")
            revision = _DEFAULT_REVISION
        self._name = name
        self._revision = revision
        self._cache_dir = cache_dir
        self._threads = threads
        self._tokenizer: Any = None
        self._session: Any = None

    @property
    def model_name(self) -> str:
        return self._name

    @property
    def is_loaded(self) -> bool:
        return self._session is not None

    def _check_size(self) -> None:
        """Refuse a model over ``MAX_MODEL_BYTES`` before anything is downloaded. Files
        already in the cache are not looked up: an air-gapped install works."""
        from huggingface_hub import HfApi, try_to_load_from_cache

        files = [_TOKENIZER_FILE, _ONNX_FILE]
        cached = [
            try_to_load_from_cache(
                self._name, f, cache_dir=str(self._cache_dir), revision=self._revision
            )
            for f in files
        ]
        if all(isinstance(path, str) for path in cached):
            return
        found = HfApi().get_paths_info(self._name, files, revision=self._revision)
        sizes = {f.path: getattr(f, "size", None) for f in found}
        if any(not isinstance(sizes.get(f), int) for f in files):
            raise ModelRefused(f"its repository has no {_TOKENIZER_FILE} or no {_ONNX_FILE}")
        total = sum(sizes[f] or 0 for f in files)
        if total > MAX_MODEL_BYTES:
            raise ModelRefused(
                f"its files take {total / 1024**3:.1f} GiB, over the limit of "
                f"{MAX_MODEL_BYTES / 1024**3:.0f} GiB"
            )

    def _download(self, filename: str) -> str:
        from huggingface_hub import hf_hub_download

        self._cache_dir.mkdir(parents=True, exist_ok=True)
        return hf_hub_download(
            self._name, filename, revision=self._revision, cache_dir=str(self._cache_dir)
        )

    def load(self) -> None:
        if self._session is not None:
            return
        try:
            import onnxruntime as ort  # type: ignore[import-untyped]
            from tokenizers import Tokenizer

            self._check_size()
            tokenizer = Tokenizer.from_file(self._download(_TOKENIZER_FILE)).compile()
            options = ort.SessionOptions()
            if self._threads:
                options.intra_op_num_threads = self._threads
            session = ort.InferenceSession(
                self._download(_ONNX_FILE), options, providers=["CPUExecutionProvider"]
            )
        except ModelRefused:
            raise
        except Exception as exc:
            raise RerankUnavailable(f"Cannot load {self._name}: {type(exc).__name__}") from exc
        self._tokenizer, self._session = tokenizer, session

    def score(self, query: str, texts: Sequence[str]) -> list[float]:
        self.load()
        scores: list[float] = []
        for start in range(0, len(texts), BATCH_SIZE):
            scores.extend(self._batch(query, texts[start : start + BATCH_SIZE]))
        return scores

    def _batch(self, query: str, texts: Sequence[str]) -> list[float]:
        import numpy as np

        encodings = self._tokenizer.encode_batch(
            [(query, text) for text in texts],
            add_special_tokens=True,
            padding=None,
            truncation=None,
        )
        width = min(MAX_SEQUENCE, max(len(e.ids) for e in encodings))
        pad_id = self._tokenizer.token_to_id("<pad>")
        ids = np.full((len(texts), width), 1 if pad_id is None else pad_id, dtype=np.int64)
        mask = np.zeros((len(texts), width), dtype=np.int64)
        for row, encoding in enumerate(encodings):
            tokens = encoding.ids
            if len(tokens) > width:  # cut the text (it comes last), keep the closing token
                tokens = [*tokens[: width - 1], tokens[-1]]
            ids[row, : len(tokens)] = tokens
            mask[row, : len(tokens)] = 1
        feeds: dict[str, Any] = {"input_ids": ids, "attention_mask": mask}
        if "token_type_ids" in {i.name for i in self._session.get_inputs()}:
            feeds["token_type_ids"] = np.zeros_like(ids)
        logits = self._session.run(None, feeds)[0]
        if logits.ndim != 2 or logits.shape[1] != 1:
            raise RerankUnavailable(f"{self._name} is not a cross-encoder with one output")
        return [float(1 / (1 + math.exp(-max(-60.0, min(60.0, float(x)))))) for x in logits[:, 0]]


# --- ordering ------------------------------------------------------------------------


def ordered(hits: Sequence[SearchHit], scores: Sequence[float]) -> list[SearchHit]:
    """``hits`` (in hybrid order) ordered by the rules above. ``scores`` belongs to the
    first ``len(scores)`` hits; the others follow, unscored, in their order."""
    scored = [
        replace(hit, rerank_score=round(score, 6)) for hit, score in zip(hits, scores, strict=False)
    ]
    keys: list[tuple[int, float, int, float, int]] = []
    floor = math.inf
    for position, (hit, score) in enumerate(zip(scored, scores, strict=False)):
        by_words = REASON_EXACT in hit.reasons or REASON_ENTITY in hit.reasons
        effective = score
        if not hit.identifier:
            if by_words:
                floor = min(floor, score)
            else:
                # Never above a full-text hit it was under (ties go to that hit).
                effective = min(score, floor)
        keys.append(
            (0 if hit.identifier else 1, -effective, 0 if by_words else 1, -score, position)
        )
    order = sorted(range(len(scored)), key=keys.__getitem__)
    return [scored[i] for i in order] + list(hits[len(scored) :])


# --- running -------------------------------------------------------------------------


def _swallow(future: "asyncio.Future[Any]") -> None:
    if not future.cancelled():
        future.exception()  # retrieved: a late failure is not reported as unhandled


class RerankRunner:
    """One scorer, one thread. Failures are remembered for a while instead of retried on
    every question."""

    def __init__(self, scorer: Scorer) -> None:
        self.scorer = scorer
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="magi-rerank")
        self._loading: asyncio.Future[None] | None = None
        self._late: asyncio.Future[list[float]] | None = None
        self._retry_at = 0.0
        self.note: str | None = None

    @property
    def state(self) -> str:
        if self.note is not None and time.monotonic() < self._retry_at:
            return "unavailable"
        if self.scorer.is_loaded:
            return "loaded"
        return "loading" if self._loading is not None else "not_loaded"

    def _failed(self, note: str) -> None:
        self.note = note
        self._retry_at = time.monotonic() + RETRY_SECONDS
        log.warning("Reranking skipped: %s", note)

    async def _loaded(self, patient: bool) -> bool:
        if self.scorer.is_loaded:
            return True
        loop = asyncio.get_running_loop()
        if self._loading is None or self._loading.get_loop() is not loop:
            loading = loop.run_in_executor(self._executor, self.scorer.load)
            self._loading = loading

            def settled(done: "asyncio.Future[None]") -> None:
                self._loading = None
                error = None if done.cancelled() else done.exception()
                if error is not None:
                    why = str(error) if isinstance(error, ModelRefused) else type(error).__name__
                    self._failed(f"the model could not be loaded ({why})")

            loading.add_done_callback(settled)
        pending = self._loading
        if patient:
            await asyncio.wait({pending}, timeout=PATIENT_LOAD_TIMEOUT_SECONDS)
        return self.scorer.is_loaded

    async def score(
        self, query: str, texts: Sequence[str], *, patient: bool = False
    ) -> list[float] | None:
        """The scores, or None when the hybrid order must stand."""
        if time.monotonic() < self._retry_at:
            return None
        if self._late is not None and not self._late.done():
            return None  # the thread still works on a question that stopped waiting
        if not await self._loaded(patient):
            return None
        future = asyncio.get_running_loop().run_in_executor(
            self._executor, self.scorer.score, query, list(texts)
        )
        future.add_done_callback(_swallow)
        limit = PATIENT_SCORE_TIMEOUT_SECONDS if patient else SCORE_TIMEOUT_SECONDS
        done, _ = await asyncio.wait({future}, timeout=limit)
        if not done:
            self._late = future
            self._failed("the model did not answer in time")
            return None
        error = future.exception()
        if error is not None:
            self._failed(f"the model failed ({type(error).__name__})")
            return None
        scores = future.result()
        if len(scores) != len(texts) or not all(math.isfinite(s) for s in scores):
            self._failed("the model returned unusable scores")
            return None
        self.note = None
        return scores

    def close(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)


_runner: RerankRunner | None = None
_runner_model: str | None = None
_pinned = False
_lock = threading.Lock()


def _build(settings: Settings) -> Scorer:
    if get_settings().embedder == "fake":
        return FakeScorer()
    return OnnxCrossEncoder(
        settings.rerank_model,
        settings.resolved_model_cache_dir,
        threads=settings.embedding_threads,
    )


def get_runner() -> RerankRunner:
    """The process-wide runner of the configured model (created lazily, replaced when the
    setting changes)."""
    global _runner, _runner_model
    settings = instance_settings.effective()
    with _lock:
        if _runner is None or (not _pinned and _runner_model != settings.rerank_model):
            if _runner is not None:
                _runner.close()
            _runner, _runner_model = RerankRunner(_build(settings)), settings.rerank_model
        return _runner


def set_scorer(scorer: Scorer | None) -> None:
    """Use this scorer whatever the settings say; None goes back to them (tests)."""
    global _runner, _runner_model, _pinned
    with _lock:
        if _runner is not None:
            _runner.close()
        _runner = None if scorer is None else RerankRunner(scorer)
        _runner_model, _pinned = None, scorer is not None


def close_runner() -> None:
    set_scorer(None)


def status() -> dict[str, Any]:
    """For the status page: never loads anything."""
    settings = instance_settings.effective()
    details: dict[str, Any] = {
        "enabled": settings.rerank_enabled,
        "model": settings.rerank_model,
        "state": "off",
        "note": None,
    }
    if settings.rerank_enabled:
        with _lock:
            runner = _runner if _pinned or _runner_model == settings.rerank_model else None
        details["state"] = "not_loaded" if runner is None else runner.state
        details["note"] = None if runner is None else runner.note
    return details


def snapshot() -> dict[str, Any]:
    """What an evaluation run records about the second stage."""
    settings = instance_settings.effective()
    return {
        "enabled": settings.rerank_enabled,
        "model": settings.rerank_model if settings.rerank_enabled else None,
        "top_n": settings.rerank_top_n if settings.rerank_enabled else None,
    }


# --- entry points --------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Reranked:
    hits: list[SearchHit]
    # Whether the cross-encoder decided the order (False: hybrid order).
    applied: bool


def candidates(limit: int) -> int:
    """How many hits to ask the hybrid search for, to return ``limit`` after reranking."""
    settings = instance_settings.effective()
    if not settings.rerank_enabled:
        return limit
    return max(limit, min(MAX_LIMIT, settings.rerank_top_n))


async def rerank(
    query: str, hits: Sequence[SearchHit], limit: int, *, patient: bool = False
) -> Reranked:
    """The best ``limit`` of ``hits``. Call it outside any database transaction: the
    model may take seconds. Never fails: without scores the hybrid order stands."""
    settings = instance_settings.effective()
    if not settings.rerank_enabled or not hits:
        return Reranked(list(hits[:limit]), False)
    head = hits[: settings.rerank_top_n]
    texts = ["\n".join(p for p in (h.title, h.heading_path, h.text) if p) for h in head]
    try:
        scores = await get_runner().score(query, texts, patient=patient)
    except Exception as exc:
        log.warning("Reranking failed: %s", type(exc).__name__)
        scores = None
    if scores is None:
        return Reranked(list(hits[:limit]), False)
    return Reranked(ordered(hits, scores)[:limit], True)
