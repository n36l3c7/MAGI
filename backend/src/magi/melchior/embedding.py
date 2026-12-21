"""Text embeddings: the ``Embedder`` interface, its implementations and the async runner.

- ``OnnxE5Embedder`` runs an E5 model (default ``intfloat/multilingual-e5-base``) with
  ONNX Runtime on CPU: the ONNX export and tokenizer published in the model repository
  are downloaded on first use into ``MAGI_MODEL_CACHE_DIR``. Nothing is downloaded at
  import time or before the first embedding (``count_tokens`` loads only the tokenizer).
- ``FakeEmbedder`` is deterministic hashed bag-of-words, for tests.
- ``EmbeddingRunner`` runs an embedder off the event loop in one dedicated thread, in
  batches.

The model in use is recorded in ``instance_settings`` (``embedding_model``) at the
first indexing. Indexing and search refuse to run when the configured model differs:
vectors of different models are not comparable.
"""

import asyncio
import hashlib
import itertools
import logging
import math
import queue
import re
import threading
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, TypeVar

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper.models import InstanceSetting
from magi.config import Settings, get_settings
from magi.melchior.models import EMBEDDING_DIMENSIONS

if TYPE_CHECKING:
    from magi.melchior.chunker import ChunkDraft

log = logging.getLogger(__name__)

SETTING_EMBEDDING_MODEL = "embedding_model"
E5_MAX_SEQUENCE = 512
# Revisions known to work, so the weights cannot change under an existing index.
_PINNED_REVISIONS = {
    "intfloat/multilingual-e5-base": "d128750597153bb5987e10b1c3493a34e5a4502a",
}
_ONNX_FILE = "onnx/model.onnx"
_TOKENIZER_FILE = "onnx/tokenizer.json"

T = TypeVar("T")


class Embedder(Protocol):
    """Synchronous embedder. Call it through ``EmbeddingRunner`` from async code."""

    @property
    def model_name(self) -> str: ...

    @property
    def dimension(self) -> int: ...

    def embed_passages(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...

    def count_tokens(self, text: str) -> int: ...


class EmbeddingModelMismatch(RuntimeError):
    """The configured model is not the one the index was built with."""

    def __init__(self, configured: str, recorded: str) -> None:
        super().__init__(
            f"Embedding model mismatch: configured {configured!r}, but the index was built "
            f"with {recorded!r}. Restore MAGI_EMBEDDING_MODEL or re-index everything."
        )
        self.configured = configured
        self.recorded = recorded


class EmbeddingUnavailable(RuntimeError):
    """The model could not be loaded (download or runtime failure)."""


# --- fake ----------------------------------------------------------------------------

_FAKE_WORD = re.compile(r"\w+")


class FakeEmbedder:
    """Deterministic hashed bag of words: texts sharing words get close vectors.

    Records every call so tests can assert what was embedded.
    """

    model_name = "fake/hashed-bag-of-words"
    dimension = EMBEDDING_DIMENSIONS
    is_loaded = True

    def __init__(self) -> None:
        self.passage_calls: list[list[str]] = []
        self.query_calls: list[str] = []

    @property
    def embedded_passages(self) -> list[str]:
        return [t for call in self.passage_calls for t in call]

    @staticmethod
    def vector(text: str) -> list[float]:
        values = [0.0] * EMBEDDING_DIMENSIONS
        for word in _FAKE_WORD.findall(text.lower()):
            digest = hashlib.sha256(word.encode()).digest()
            index = int.from_bytes(digest[:4], "big") % EMBEDDING_DIMENSIONS
            values[index] += 1.0 if digest[4] & 1 else -1.0
        norm = math.sqrt(sum(v * v for v in values))
        if norm == 0:
            values[0], norm = 1.0, 1.0  # never a zero vector: cosine would be undefined
        return [v / norm for v in values]

    def embed_passages(self, texts: list[str]) -> list[list[float]]:
        self.passage_calls.append(list(texts))
        return [self.vector(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        self.query_calls.append(text)
        return self.vector(text)

    def count_tokens(self, text: str) -> int:
        from magi.melchior.chunker import simple_token_count

        return simple_token_count(text)

    def token_ends(self, text: str) -> list[int]:
        from magi.melchior.chunker import simple_token_ends

        return simple_token_ends(text)


# --- ONNX E5 -------------------------------------------------------------------------


class OnnxE5Embedder:
    """E5 family on ONNX Runtime: ``passage: ``/``query: `` prefixes, mean pooling over
    the attention mask, L2 normalization. Lazily downloads and loads the model."""

    def __init__(
        self,
        model_name: str,
        cache_dir: Path,
        *,
        threads: int = 0,
        revision: str | None = None,
    ) -> None:
        self._model_name = model_name
        self._cache_dir = cache_dir
        self._threads = threads
        pinned = revision or _PINNED_REVISIONS.get(model_name)
        if pinned is None:
            raise EmbeddingUnavailable(
                f"Refusing to load {model_name} without a pinned revision: "
                "set MAGI_EMBEDDING_REVISION to a commit hash of the model repository"
            )
        self._revision = pinned
        self._lock = threading.Lock()
        self._tokenizer: Any = None
        self._session: Any = None
        self._input_names: set[str] = set()

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def dimension(self) -> int:
        return EMBEDDING_DIMENSIONS

    def _download(self, filename: str) -> str:
        from huggingface_hub import hf_hub_download

        self._cache_dir.mkdir(parents=True, exist_ok=True)
        try:
            return hf_hub_download(
                self._model_name,
                filename,
                revision=self._revision,
                cache_dir=str(self._cache_dir),
            )
        except Exception as exc:
            raise EmbeddingUnavailable(
                f"Cannot download {filename} of {self._model_name}: {type(exc).__name__}"
            ) from exc

    def _load_tokenizer(self) -> Any:
        with self._lock:
            if self._tokenizer is None:
                from tokenizers import Tokenizer

                # Compiled tokenizers are immutable and thread-safe.
                self._tokenizer = Tokenizer.from_file(self._download(_TOKENIZER_FILE)).compile()
            return self._tokenizer

    def _load_session(self) -> Any:
        self._load_tokenizer()
        with self._lock:
            if self._session is None:
                import onnxruntime as ort  # type: ignore[import-untyped]

                options = ort.SessionOptions()
                if self._threads:
                    options.intra_op_num_threads = self._threads
                session = ort.InferenceSession(
                    self._download(_ONNX_FILE), options, providers=["CPUExecutionProvider"]
                )
                self._input_names = {i.name for i in session.get_inputs()}
                self._session = session
            return self._session

    @property
    def is_loaded(self) -> bool:
        return self._session is not None

    def warm_up(self) -> None:
        """Download (first time) and load the model now."""
        self._load_session()

    def count_tokens(self, text: str) -> int:
        """Tokens of ``text`` without special tokens or the E5 prefix."""
        tokenizer = self._load_tokenizer()
        encoding = tokenizer.encode(text, add_special_tokens=False, padding=None, truncation=None)
        return len(encoding.ids)

    def token_ends(self, text: str) -> list[int]:
        """Approximate end offsets of the tokens of ``text`` (from the token pieces). The
        chunker verifies every piece it cuts, so an approximation is safe."""
        tokenizer = self._load_tokenizer()
        pieces = tokenizer.tokenize(text, add_special_tokens=False, padding=None, truncation=None)
        ends: list[int] = []
        pos = 0
        for piece in pieces:
            if piece.startswith("\u2581"):
                while pos < len(text) and text[pos].isspace():
                    pos += 1
            core = piece.lstrip("\u2581")
            pos = min(len(text), pos + (1 if piece == "<unk>" else len(core)))
            ends.append(pos)
        return ends

    def _embed(self, texts: list[str]) -> list[list[float]]:
        import numpy as np

        if not texts:
            return []
        session = self._load_session()
        encodings = self._tokenizer.encode_batch(
            texts, add_special_tokens=True, padding=None, truncation=None
        )
        width = min(E5_MAX_SEQUENCE, max(len(e.ids) for e in encodings))
        ids = np.zeros((len(texts), width), dtype=np.int64)
        mask = np.zeros((len(texts), width), dtype=np.int64)
        pad_id = self._tokenizer.token_to_id("<pad>")
        ids.fill(1 if pad_id is None else pad_id)
        for row, encoding in enumerate(encodings):
            tokens = encoding.ids
            if len(tokens) > width:  # truncate, keeping the closing </s>
                tokens = [*tokens[: width - 1], tokens[-1]]
            ids[row, : len(tokens)] = tokens
            mask[row, : len(tokens)] = 1
        feeds: dict[str, Any] = {"input_ids": ids, "attention_mask": mask}
        if "token_type_ids" in self._input_names:
            feeds["token_type_ids"] = np.zeros_like(ids)
        hidden = session.run(None, feeds)[0]  # (batch, seq, dim)
        weights = mask[..., None].astype(np.float32)
        pooled = (hidden * weights).sum(axis=1) / np.clip(weights.sum(axis=1), 1e-9, None)
        if pooled.shape[1] != EMBEDDING_DIMENSIONS:
            raise EmbeddingUnavailable(
                f"{self._model_name} produces {pooled.shape[1]} dimensions, "
                f"the schema stores {EMBEDDING_DIMENSIONS}"
            )
        norms = np.linalg.norm(pooled, axis=1, keepdims=True)
        normalized = pooled / np.clip(norms, 1e-12, None)
        return [[float(x) for x in row] for row in normalized]

    def embed_passages(self, texts: list[str]) -> list[list[float]]:
        return self._embed([f"passage: {t}" for t in texts])

    def embed_query(self, text: str) -> list[float]:
        return self._embed([f"query: {text}"])[0]


# --- runner --------------------------------------------------------------------------


_QUERY, _PASSAGE = 0, 1


@dataclass(order=True)
class _Job:
    priority: int
    seq: int
    func: Callable[..., Any] = field(compare=False)
    args: tuple[Any, ...] = field(compare=False)
    loop: asyncio.AbstractEventLoop = field(compare=False)
    future: "asyncio.Future[Any]" = field(compare=False)


class EmbeddingRunner:
    """Runs an embedder in one dedicated thread, so the event loop never blocks and the
    model is never used from two threads at once.

    Jobs are served by priority: a query embedding waiting in the queue runs before the
    next passage batch, so search stays responsive during long indexing. Chunking (CPU
    work on the tokenizer) runs in its own thread and never delays the model.
    """

    def __init__(self, embedder: Embedder, *, batch_size: int = 16) -> None:
        self.embedder = embedder
        self.batch_size = batch_size
        self._queue: queue.PriorityQueue[_Job | tuple[int, int, None]] = queue.PriorityQueue()
        self._seq = itertools.count()
        self._thread = threading.Thread(target=self._serve, name="magi-embed", daemon=True)
        self._thread.start()
        self._chunker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="magi-chunk")
        self._closed = False

    @property
    def model_name(self) -> str:
        return self.embedder.model_name

    @property
    def dimension(self) -> int:
        return self.embedder.dimension

    def _serve(self) -> None:
        while True:
            job = self._queue.get()
            if not isinstance(job, _Job):
                return  # shutdown sentinel
            if job.future.cancelled():
                continue
            try:
                result = job.func(*job.args)
            except BaseException as exc:  # handed to the awaiting coroutine
                job.loop.call_soon_threadsafe(_settle, job.future, None, exc)
            else:
                job.loop.call_soon_threadsafe(_settle, job.future, result, None)

    async def run(self, func: Callable[..., T], *args: Any, priority: int = _PASSAGE) -> T:
        """Run ``func`` on the model thread."""
        if self._closed:
            raise EmbeddingUnavailable("The embedding runner is closed")
        loop = asyncio.get_running_loop()
        future: asyncio.Future[T] = loop.create_future()
        self._queue.put(_Job(priority, next(self._seq), func, args, loop, future))
        return await future

    async def run_cpu(self, func: Callable[..., T], *args: Any) -> T:
        """Run CPU work that needs no model (chunking) on its own thread."""
        return await asyncio.get_running_loop().run_in_executor(self._chunker, func, *args)

    async def chunk(self, text: str, *, max_chunks: int | None = None) -> list["ChunkDraft"]:
        from magi.melchior.chunker import chunk_markdown

        ends = getattr(self.embedder, "token_ends", None)
        return await self.run_cpu(
            partial(
                chunk_markdown,
                text,
                self.embedder.count_tokens,
                token_ends=ends,
                max_chunks=max_chunks,
            )
        )

    async def embed_passages(self, texts: Sequence[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self.batch_size):
            batch = list(texts[start : start + self.batch_size])
            vectors.extend(await self.run(self.embedder.embed_passages, batch))
        return vectors

    async def embed_query(self, text: str) -> list[float]:
        return await self.run(self.embedder.embed_query, text, priority=_QUERY)

    async def warm_up(self) -> None:
        warm = getattr(self.embedder, "warm_up", None)
        if warm is not None:
            await self.run(warm)

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._queue.put((99, -1, None))
            self._chunker.shutdown(wait=False, cancel_futures=True)


def _settle(future: "asyncio.Future[Any]", result: Any, exc: BaseException | None) -> None:
    if future.done():
        return
    if exc is not None:
        future.set_exception(exc)
    else:
        future.set_result(result)


def build_embedder(settings: Settings) -> Embedder:
    if settings.embedder == "fake":
        return FakeEmbedder()
    return OnnxE5Embedder(
        settings.embedding_model,
        settings.resolved_model_cache_dir,
        threads=settings.embedding_threads,
        revision=settings.embedding_revision,
    )


_runner: EmbeddingRunner | None = None
_runner_lock = threading.Lock()


def get_runner() -> EmbeddingRunner:
    """The process-wide runner for the configured embedder (created lazily)."""
    global _runner
    with _runner_lock:
        if _runner is None:
            settings = get_settings()
            _runner = EmbeddingRunner(
                build_embedder(settings), batch_size=settings.embedding_batch_size
            )
        return _runner


def set_runner(runner: EmbeddingRunner | None) -> EmbeddingRunner | None:
    """Replace the process-wide runner (tests); returns the previous one."""
    global _runner
    with _runner_lock:
        previous, _runner = _runner, runner
    return previous


def close_runner() -> None:
    runner = set_runner(None)
    if runner is not None:
        runner.close()


# --- recorded model ------------------------------------------------------------------


def _describe(name: str, dimension: int) -> dict[str, Any]:
    return {"name": name, "dimension": dimension}


async def recorded_model(db: AsyncSession) -> dict[str, Any] | None:
    value = (
        await db.execute(
            select(InstanceSetting.value).where(InstanceSetting.key == SETTING_EMBEDDING_MODEL)
        )
    ).scalar_one_or_none()
    return value if isinstance(value, dict) else None


def _check(recorded: dict[str, Any], name: str, dimension: int) -> None:
    if recorded != _describe(name, dimension):
        raise EmbeddingModelMismatch(
            f"{name} ({dimension})", f"{recorded.get('name')} ({recorded.get('dimension')})"
        )


async def verify_model(db: AsyncSession, name: str, dimension: int) -> bool:
    """True if a model is recorded and matches; False if none is recorded yet.
    Raises ``EmbeddingModelMismatch`` otherwise."""
    recorded = await recorded_model(db)
    if recorded is None:
        return False
    _check(recorded, name, dimension)
    return True


async def record_model(db: AsyncSession, name: str, dimension: int) -> None:
    """Record the model if none is (in the caller's transaction); verify it otherwise."""
    await db.execute(
        pg_insert(InstanceSetting)
        .values(key=SETTING_EMBEDDING_MODEL, value=_describe(name, dimension))
        .on_conflict_do_nothing(index_elements=["key"])
    )
    recorded = await recorded_model(db)
    if recorded is None:  # pragma: no cover - the insert above guarantees a row
        raise EmbeddingUnavailable("Embedding model could not be recorded")
    _check(recorded, name, dimension)
