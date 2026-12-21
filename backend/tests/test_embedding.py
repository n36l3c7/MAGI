"""Embedders, the runner, the recorded model, and one opt-in check of the real model."""

import math
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from magi.config import get_settings
from magi.melchior import embedding
from magi.melchior.chunker import chunk_markdown
from magi.melchior.embedding import (
    EmbeddingModelMismatch,
    EmbeddingRunner,
    EmbeddingUnavailable,
    FakeEmbedder,
    OnnxE5Embedder,
)

BACKEND_DIR = Path(__file__).resolve().parents[1]


def cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


def test_fake_embedder_is_deterministic_normalized_and_lexical() -> None:
    fake = FakeEmbedder()
    a = fake.embed_query("lateral movement with psexec")
    assert a == fake.embed_passages(["lateral movement with psexec"])[0]
    assert len(a) == 768 and math.isclose(math.sqrt(cosine(a, a)), 1.0)
    near = fake.vector("psexec lateral movement detected")
    far = fake.vector("quarterly budget spreadsheet")
    assert cosine(a, near) > cosine(a, far)
    assert math.isclose(math.sqrt(cosine(fake.vector(""), fake.vector(""))), 1.0)
    assert fake.count_tokens("one, two three") == 4
    assert fake.query_calls == ["lateral movement with psexec"]


async def test_runner_batches_off_the_event_loop() -> None:
    import threading

    seen: list[tuple[int, str]] = []

    class Spy(FakeEmbedder):
        def embed_passages(self, texts: list[str]) -> list[list[float]]:
            seen.append((len(texts), threading.current_thread().name))
            return super().embed_passages(texts)

    runner = EmbeddingRunner(Spy(), batch_size=3)
    try:
        vectors = await runner.embed_passages([f"t{i}" for i in range(7)])
        assert len(vectors) == 7
        assert [n for n, _ in seen] == [3, 3, 1]
        assert all(name.startswith("magi-embed") for _, name in seen)
        assert len({name for _, name in seen}) == 1  # one dedicated thread
        assert await runner.embed_passages([]) == []
    finally:
        runner.close()


def test_settings_choose_the_embedder(tmp_path: Path) -> None:
    settings = get_settings()
    assert isinstance(embedding.build_embedder(settings), FakeEmbedder)  # tests use the fake
    onnx = embedding.build_embedder(
        settings.model_copy(update={"embedder": "onnx", "model_cache_dir": tmp_path})
    )
    assert isinstance(onnx, OnnxE5Embedder)
    assert onnx.model_name == "intfloat/multilingual-e5-base" and onnx.dimension == 768
    assert list(tmp_path.iterdir()) == []  # nothing downloaded until first use
    default_cache = settings.model_copy(update={"model_cache_dir": None})
    assert default_cache.resolved_model_cache_dir == settings.data_dir / "models"


def test_importing_the_app_loads_no_model_runtime() -> None:
    code = (
        "import sys, magi.main\n"
        "bad = [m for m in ('onnxruntime', 'tokenizers', 'huggingface_hub') if m in sys.modules]\n"
        "print(','.join(bad))\n"
    )
    env = {**os.environ, "MAGI_EMBEDDER": "onnx"}
    out = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code], cwd=BACKEND_DIR, env=env, capture_output=True, text=True
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == ""


@pytest.mark.integration
async def test_model_is_recorded_once_and_mismatch_refused(db_session: AsyncSession) -> None:
    assert await embedding.verify_model(db_session, "m/a", 768) is False
    await embedding.record_model(db_session, "m/a", 768)
    await db_session.commit()
    assert await embedding.verify_model(db_session, "m/a", 768) is True
    await embedding.record_model(db_session, "m/a", 768)  # idempotent
    with pytest.raises(EmbeddingModelMismatch, match="re-index"):
        await embedding.verify_model(db_session, "m/b", 768)
    with pytest.raises(EmbeddingModelMismatch):
        await embedding.record_model(db_session, "m/a", 384)


# --- real model (opt-in) -------------------------------------------------------------


@pytest.mark.skipif(
    os.environ.get("MAGI_RUN_MODEL_TESTS") != "1",
    reason="downloads the real model (~1.1 GB); set MAGI_RUN_MODEL_TESTS=1",
)
def test_real_e5_model(capsys: pytest.CaptureFixture[str]) -> None:
    cache = Path(os.environ.get("MAGI_MODEL_CACHE_DIR") or Path.home() / ".cache" / "magi-models")
    model = OnnxE5Embedder("intfloat/multilingual-e5-base", cache)
    started = time.perf_counter()
    model.warm_up()
    loaded = time.perf_counter() - started

    passage_en = "To contain ransomware, isolate infected hosts from the network immediately."
    passage_it = "Per contenere un ransomware, isola subito dagli altri host le macchine infette."
    unrelated = "The cafeteria menu changes every Monday and includes vegetarian options."
    unrelated_it = "La mensa aziendale cambia il menu ogni lunedì con opzioni vegetariane."
    v_en, v_it, v_un, v_un_it = model.embed_passages(
        [passage_en, passage_it, unrelated, unrelated_it]
    )
    assert model.embed_passages([passage_en])[0] == pytest.approx(v_en, abs=1e-6)
    for v in (v_en, v_it, v_un):
        assert len(v) == 768 and math.isclose(math.sqrt(cosine(v, v)), 1.0, abs_tol=1e-4)

    q_en = model.embed_query("how do I contain a ransomware outbreak?")
    q_it = model.embed_query("come contenere un attacco ransomware?")
    margins = {
        "en": cosine(q_en, v_en) - cosine(q_en, v_un),
        "it": cosine(q_it, v_it) - cosine(q_it, v_un_it),
        "cross": cosine(q_it, v_en) - cosine(q_it, v_un),
    }
    assert all(m > 0.03 for m in margins.values()), margins
    assert model.count_tokens("10.0.0.1") > 1

    # Token offsets let the chunker cut long unbroken runs from one encode.
    run = "a1b2c3d4e5f6/" * 20_000
    ends = model.token_ends(run)
    assert ends == sorted(ends) and ends[-1] == len(run)
    started = time.perf_counter()
    drafts = chunk_markdown(run, model.count_tokens, token_ends=model.token_ends)
    chunked = time.perf_counter() - started
    assert max(model.count_tokens(d.content) for d in drafts) <= 480
    assert "".join(d.content[d.overlap_chars :] for d in drafts) == run

    # Chunk-sized passages (about 350 tokens), as the indexer sends them.
    long_passage = " ".join([passage_en, passage_it] * 12)
    tokens = model.count_tokens(long_passage)
    batch = [f"{long_passage} Variant {i}." for i in range(32)]
    started = time.perf_counter()
    for start in range(0, 32, 16):  # the default batch size
        model.embed_passages(batch[start : start + 16])
    elapsed = time.perf_counter() - started
    with capsys.disabled():
        print(
            f"\n[e5] load {loaded:.1f}s; {len(run)} chars chunked in {chunked:.2f}s; "
            f"32 passages of {tokens} tokens in {elapsed:.2f}s; "
            f"en {cosine(q_en, v_en):.3f} vs {cosine(q_en, v_un):.3f}; "
            f"it {cosine(q_it, v_it):.3f} vs {cosine(q_it, v_un_it):.3f}; "
            f"cross {cosine(q_it, v_en):.3f} vs {cosine(q_it, v_un):.3f}"
        )


def test_non_default_models_must_be_pinned(tmp_path: Path) -> None:
    from pydantic import ValidationError

    from magi.config import Settings

    def make(**env: str) -> Settings:
        return Settings(**{"MAGI_EMBEDDER": "onnx", **env})  # type: ignore[arg-type]

    with pytest.raises(ValidationError, match="MAGI_EMBEDDING_REVISION"):
        make(MAGI_EMBEDDING_MODEL="someone/other-model")
    with pytest.raises(ValidationError, match="commit hash"):
        make(MAGI_EMBEDDING_REVISION="main")
    pinned = make(MAGI_EMBEDDING_MODEL="someone/other-model", MAGI_EMBEDDING_REVISION="a" * 40)
    assert pinned.embedding_revision == "a" * 40
    assert make().embedding_revision is None  # the default model is pinned in code
    # The embedder itself refuses an unpinned model, whatever builds it.
    with pytest.raises(EmbeddingUnavailable, match="pinned revision"):
        OnnxE5Embedder("someone/other-model", tmp_path)
    assert OnnxE5Embedder("someone/other-model", tmp_path, revision="b" * 40)._revision == "b" * 40
