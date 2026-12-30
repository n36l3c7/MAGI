"""Application settings read from environment variables."""

import ipaddress
import re
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    Field,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network

_ROOT_ENV = Path(__file__).resolve().parents[3] / ".env"

SECRET_KEY_MIN_LENGTH = 32
DEFAULT_EMBEDDING_MODEL = "intfloat/multilingual-e5-base"
# Small multilingual cross-encoder; its revision is pinned in ``melchior.rerank``.
DEFAULT_RERANK_MODEL = "cross-encoder/mmarco-mMiniLMv2-L12-H384-v1"
RERANK_MODEL_PATTERN = (
    rf"^({re.escape(DEFAULT_RERANK_MODEL)}"
    r"|[A-Za-z0-9][A-Za-z0-9._\-]*/[A-Za-z0-9][A-Za-z0-9._\-]*@[0-9a-f]{40})$"
)
_COMMIT = re.compile(r"[0-9a-f]{40}")
_SECRET_KEY_PLACEHOLDERS = frozenset({"change_me", "changeme"})
_SECRET_KEY_HINT = 'generate one with: python -c "import secrets; print(secrets.token_urlsafe(48))"'  # noqa: S105


def _off_or_at_least_5(value: float) -> float:
    """0 (paused) or at least 5 seconds."""
    if 0 < value < 5:
        raise ValueError("must be 0 (paused) or at least 5 seconds")
    return value


OCR_MEMORY_MIN_MB = 256


def _off_or_at_least_256(value: int) -> int:
    """0 (no limit) or enough memory for the OCR programs to start."""
    if 0 < value < OCR_MEMORY_MIN_MB:
        raise ValueError(f"must be 0 (no limit) or at least {OCR_MEMORY_MIN_MB} MB")
    return value


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=_ROOT_ENV, extra="ignore")

    database_url: str
    secret_key: SecretStr = Field(validation_alias="MAGI_SECRET_KEY")
    # The key before the last change: stored secrets are still read with it, never
    # written, until ``python -m magi.cli rotate-secret-key`` has run.
    secret_key_previous: SecretStr | None = Field(
        default=None, validation_alias="MAGI_SECRET_KEY_PREVIOUS"
    )
    # "production" (default) or "development" (local plain-HTTP work only).
    environment: str = Field(default="production", validation_alias="MAGI_ENVIRONMENT")

    # Argon2id cost parameters. Defaults follow argon2-cffi's recommended profile;
    # lower them only for tests.
    argon2_time_cost: int = Field(default=3, ge=1, validation_alias="MAGI_ARGON2_TIME_COST")
    argon2_memory_cost: int = Field(default=65536, ge=8, validation_alias="MAGI_ARGON2_MEMORY_COST")
    argon2_parallelism: int = Field(default=4, ge=1, validation_alias="MAGI_ARGON2_PARALLELISM")
    # Maximum concurrent Argon2 computations, run in worker threads off the event loop.
    argon2_max_threads: int = Field(default=4, ge=1, validation_alias="MAGI_ARGON2_MAX_THREADS")

    # Model providers. Secrets: never logged, never returned by the API.
    anthropic_api_key: SecretStr | None = Field(default=None, validation_alias="ANTHROPIC_API_KEY")
    # May embed credentials (user:pass@host), so it is handled as a secret too.
    ollama_base_url: SecretStr | None = Field(default=None, validation_alias="OLLAMA_BASE_URL")
    openai_api_key: SecretStr | None = Field(default=None, validation_alias="OPENAI_API_KEY")
    # Gemini through a Google Cloud project (Vertex AI). Credentials are never read from
    # the environment here: a stored service account, or Application Default
    # Credentials when the provider is explicitly set to use them.
    google_cloud_project: str | None = Field(default=None, validation_alias="GOOGLE_CLOUD_PROJECT")
    google_cloud_location: str | None = Field(
        default=None, validation_alias="GOOGLE_CLOUD_LOCATION"
    )
    # Addresses or networks (comma-separated) of reverse proxies allowed to state the
    # client address in X-Forwarded-For. Empty: the connecting peer is the client.
    trusted_proxies: Annotated[tuple[IPNetwork, ...], NoDecode] = Field(
        default=(), validation_alias="MAGI_TRUSTED_PROXIES"
    )
    # Address people open MAGI at (https://magi.example.org), for the links given to other
    # systems. Empty: the address of the request that asks for the link.
    public_url: str = Field(default="", max_length=300, validation_alias="MAGI_PUBLIC_URL")
    # Most e-mails the instance sends within an hour; the others wait.
    mail_max_per_hour: int = Field(
        default=200, ge=1, le=5000, validation_alias="MAGI_MAIL_MAX_PER_HOUR"
    )
    # Background health checks of the enabled providers; 0 switches them off.
    # 0 pauses them; otherwise every 5 seconds at the most often, every hour at the least.
    provider_health_interval_seconds: Annotated[float, AfterValidator(_off_or_at_least_5)] = Field(
        default=60.0, ge=0, le=3600, validation_alias="MAGI_PROVIDER_HEALTH_INTERVAL_SECONDS"
    )
    # How long the state changes behind the status history are kept.
    status_history_days: int = Field(
        default=90, ge=1, le=3650, validation_alias="MAGI_STATUS_HISTORY_DAYS"
    )
    # How long the status endpoint reuses its answer.
    status_cache_seconds: float = Field(
        default=5.0, ge=0, le=300, validation_alias="MAGI_STATUS_CACHE_SECONDS"
    )

    # Chat turns.
    # Whether new sessions let answers add the model's general knowledge (always
    # labelled); each session can change it.
    model_knowledge_default: bool = Field(
        default=True, validation_alias="MAGI_MODEL_KNOWLEDGE_DEFAULT"
    )
    # Language of the answers where neither the session nor the asker chose one; ``auto``:
    # nothing is asked of the model.
    answer_language: Literal["auto", "it", "en"] = Field(
        default="auto", validation_alias="MAGI_ANSWER_LANGUAGE"
    )
    chat_max_tokens: int = Field(
        default=2048, ge=1, le=32000, validation_alias="MAGI_CHAT_MAX_TOKENS"
    )
    # Up to three suggested follow-up questions after an answer (one more small call to
    # the session's model); each session can switch them off.
    suggestions_enabled: bool = Field(default=False, validation_alias="MAGI_SUGGESTIONS_ENABLED")
    # Summarize the older turns of a session when they no longer fit the history budget (one
    # more call to the session's model from time to time); off: they are dropped.
    history_summary_enabled: bool = Field(
        default=True, validation_alias="MAGI_HISTORY_SUMMARY_ENABLED"
    )
    chat_history_token_budget: int = Field(
        default=8000, ge=1, le=200_000, validation_alias="MAGI_CHAT_HISTORY_TOKEN_BUDGET"
    )
    # A process not heard of for this long is gone, and so are the answers it was writing.
    chat_stream_stale_seconds: int = Field(
        default=120, ge=10, validation_alias="MAGI_CHAT_STREAM_STALE_SECONDS"
    )
    # Concurrent streaming answers one user may have across all of their sessions.
    chat_max_streams_per_user: int = Field(
        default=3, ge=1, validation_alias="MAGI_CHAT_MAX_STREAMS_PER_USER"
    )
    # SSE keep-alive comment interval while waiting for the provider.
    chat_heartbeat_seconds: float = Field(
        default=15.0, gt=0, validation_alias="MAGI_CHAT_HEARTBEAT_SECONDS"
    )
    # Collaborative sessions: the floor lapses after this long without a draft update,
    # and one user may publish a draft at most this often.
    floor_idle_seconds: float = Field(
        default=30.0, gt=0, le=3600, validation_alias="MAGI_FLOOR_IDLE_SECONDS"
    )
    draft_min_interval_ms: int = Field(
        default=200, ge=0, le=10_000, validation_alias="MAGI_DRAFT_MIN_INTERVAL_MS"
    )
    # Longest draft (characters); a message may be longer, its draft is then not shared.
    draft_max_chars: int = Field(
        default=8000, ge=1, le=100_000, validation_alias="MAGI_DRAFT_MAX_CHARS"
    )
    # Live event streams (``/events``) one user may have open at once, across sessions.
    live_max_streams_per_user: int = Field(
        default=12, ge=1, validation_alias="MAGI_LIVE_MAX_STREAMS_PER_USER"
    )

    # Context of an answer. The token budget is the model's context window (when the
    # provider reports it) minus the answer's max tokens minus the safety margin, never
    # more than the cap below.
    context_token_budget: int = Field(
        default=16000, ge=256, le=400_000, validation_alias="MAGI_CONTEXT_TOKEN_BUDGET"
    )
    context_safety_margin: int = Field(
        default=1000, ge=0, le=50_000, validation_alias="MAGI_CONTEXT_SAFETY_MARGIN"
    )
    # Chunks retrieved for a question, and best chunks of a pinned document too large
    # to be sent whole.
    context_retrieved_limit: int = Field(
        default=20, ge=1, le=200, validation_alias="MAGI_CONTEXT_RETRIEVED_LIMIT"
    )
    context_pinned_chunks: int = Field(
        default=8, ge=1, le=200, validation_alias="MAGI_CONTEXT_PINNED_CHUNKS"
    )
    # Documents that may be pinned to one session.
    session_max_pinned: int = Field(
        default=10, ge=1, le=100, validation_alias="MAGI_SESSION_MAX_PINNED"
    )
    # A question with fewer words than this is a follow-up: the previous question is
    # added to the search query.
    context_followup_words: int = Field(
        default=6, ge=0, le=200, validation_alias="MAGI_CONTEXT_FOLLOWUP_WORDS"
    )

    # Steps of an answer that uses tools (a step is one model call; the last one answers).
    # ``manual``: sessions without autonomy. ``default``: sessions with it.
    # ``investigation``: with it, once this very answer set a verdict of true positive, of high
    # or critical severity and at least ``verdict_confidence_floor`` percent sure.
    tool_steps_manual: int = Field(
        default=5, ge=2, le=50, validation_alias="MAGI_TOOL_STEPS_MANUAL"
    )
    tool_steps_default: int = Field(
        default=50, ge=2, le=500, validation_alias="MAGI_TOOL_STEPS_DEFAULT"
    )
    tool_steps_investigation: int = Field(
        default=80, ge=2, le=500, validation_alias="MAGI_TOOL_STEPS_INVESTIGATION"
    )
    verdict_confidence_floor: int = Field(
        default=70, ge=0, le=100, validation_alias="MAGI_VERDICT_CONFIDENCE_FLOOR"
    )
    # Times an answer interrupted by a restart is resumed by itself. 0: only when asked to.
    run_auto_resume_max: int = Field(
        default=1, ge=0, le=5, validation_alias="MAGI_RUN_AUTO_RESUME_MAX"
    )
    # Days an interrupted answer can still be continued from its steps.
    run_parked_days: int = Field(default=7, ge=1, le=90, validation_alias="MAGI_RUN_PARKED_DAYS")
    # Longest work of one answer, the time spent waiting for people left out.
    run_max_minutes: int = Field(default=60, ge=1, le=1440, validation_alias="MAGI_RUN_MAX_MINUTES")
    # Tokens the context of an answer may grow to with the results of its tools (never more
    # than the model's window, when the provider reports it).
    run_context_token_budget: int = Field(
        default=64_000, ge=1000, le=1_000_000, validation_alias="MAGI_RUN_CONTEXT_TOKEN_BUDGET"
    )
    # Tokens all the steps of an answer may use together, input and output.
    run_token_budget: int = Field(
        default=2_000_000, ge=1000, le=1_000_000_000, validation_alias="MAGI_RUN_TOKEN_BUDGET"
    )
    tool_calls_per_step: int = Field(
        default=8, ge=1, le=32, validation_alias="MAGI_TOOL_CALLS_PER_STEP"
    )
    # A longer result is cut, and says so.
    tool_result_max_chars: int = Field(
        default=12_000, ge=500, le=200_000, validation_alias="MAGI_TOOL_RESULT_MAX_CHARS"
    )
    tool_timeout_seconds: float = Field(
        default=60.0, gt=0, le=3600, validation_alias="MAGI_TOOL_TIMEOUT_SECONDS"
    )
    # A confirmation or a question nobody answered in this time counts as refused.
    tool_confirmation_hours: int = Field(
        default=24, ge=1, le=168, validation_alias="MAGI_TOOL_CONFIRMATION_HOURS"
    )
    # Hours one answer may wait for people, all its confirmations and questions together.
    run_max_wait_hours: int = Field(
        default=72, ge=1, le=720, validation_alias="MAGI_RUN_MAX_WAIT_HOURS"
    )

    # Knowledge base: where original files are kept, and the upload size limit.
    data_dir: Path = Field(default=Path("./data"), validation_alias="MAGI_DATA_DIR")
    max_upload_mb: int = Field(default=50, ge=1, le=1024, validation_alias="MAGI_MAX_UPLOAD_MB")
    # Largest file attached to a question. The number of files is not limited.
    max_attachment_mb: int = Field(
        default=400, ge=1, le=2048, validation_alias="MAGI_MAX_ATTACHMENT_MB"
    )
    # Bytes one user may keep in files uploaded and not sent yet, all sessions together, in
    # GB; 0: no limit.
    max_unsent_attachment_gb: int = Field(
        default=10, ge=0, le=10_000, validation_alias="MAGI_MAX_UNSENT_ATTACHMENT_GB"
    )
    # Files one user may upload at the same time, on each API process: the others wait for
    # their turn. A file that takes longer than this to arrive is refused.
    attachment_uploads_per_user: int = Field(
        default=4, ge=1, le=100, validation_alias="MAGI_ATTACHMENT_UPLOADS_PER_USER"
    )
    attachment_upload_timeout_seconds: float = Field(
        default=1800.0, gt=0, le=86_400, validation_alias="MAGI_ATTACHMENT_UPLOAD_TIMEOUT_SECONDS"
    )
    # Attachments whose text is read at the same time, apart from the imports of documents
    # (``extraction_concurrency``): neither makes the other wait.
    attachment_extraction_concurrency: int = Field(
        default=2, ge=1, le=32, validation_alias="MAGI_ATTACHMENT_EXTRACTION_CONCURRENCY"
    )
    # A file uploaded and never sent with a question is removed after this many hours.
    unsent_attachment_hours: int = Field(
        default=24, ge=1, le=24 * 365, validation_alias="MAGI_UNSENT_ATTACHMENT_HOURS"
    )
    # How long the personal material of a deleted user is kept, for an administrator to
    # restore the account; then it is purged. 0: purged with the deletion. A change applies
    # to later deletions.
    deleted_user_days: int = Field(
        default=30, ge=0, le=3650, validation_alias="MAGI_DELETED_USER_DAYS"
    )
    # PDF extraction runs in a subprocess, killed after this many seconds.
    extraction_timeout_seconds: float = Field(
        default=60.0, gt=0, validation_alias="MAGI_EXTRACTION_TIMEOUT_SECONDS"
    )
    extraction_concurrency: int = Field(
        default=2, ge=1, le=32, validation_alias="MAGI_EXTRACTION_CONCURRENCY"
    )
    # Memory (address space) of the process that reads a PDF, in MB; 0: no limit. POSIX only.
    extraction_memory_mb: Annotated[int, AfterValidator(_off_or_at_least_256)] = Field(
        default=2048, ge=0, le=65536, validation_alias="MAGI_EXTRACTION_MEMORY_MB"
    )
    pdf_max_pages: int = Field(default=2000, ge=1, validation_alias="MAGI_PDF_MAX_PAGES")
    # OCR for PDF pages without text (needs tesseract and poppler-utils; without them the
    # import keeps the text layer and says so in its note).
    ocr_enabled: bool = Field(default=True, validation_alias="MAGI_OCR_ENABLED")
    ocr_max_pages: int = Field(default=50, ge=1, le=2000, validation_alias="MAGI_OCR_MAX_PAGES")
    ocr_timeout_seconds: float = Field(
        default=120.0, gt=0, le=1800, validation_alias="MAGI_OCR_TIMEOUT_SECONDS"
    )
    # Memory (address space) each OCR program may use, in MB; 0: no limit. POSIX only.
    ocr_memory_mb: Annotated[int, AfterValidator(_off_or_at_least_256)] = Field(
        default=1024, ge=0, le=65536, validation_alias="MAGI_OCR_MEMORY_MB"
    )
    # Entities computed from text before a document is indexed: only this prefix is read.
    entities_preview_chars: int = Field(
        default=200_000, ge=1000, validation_alias="MAGI_ENTITIES_PREVIEW_CHARS"
    )
    # Entities stored by the indexer; beyond these the chunk is marked truncated.
    max_entities_per_chunk: int = Field(
        default=500, ge=1, validation_alias="MAGI_MAX_ENTITIES_PER_CHUNK"
    )
    max_entities_per_document: int = Field(
        default=20_000, ge=1, validation_alias="MAGI_MAX_ENTITIES_PER_DOCUMENT"
    )
    # A document that would need more chunks is not indexed (status `error`).
    max_chunks_per_document: int = Field(
        default=5000, ge=1, validation_alias="MAGI_MAX_CHUNKS_PER_DOCUMENT"
    )

    # Embeddings. One model per instance; changing it requires re-indexing everything.
    embedder: Literal["onnx", "fake"] = Field(default="onnx", validation_alias="MAGI_EMBEDDER")
    embedding_model: str = Field(
        default=DEFAULT_EMBEDDING_MODEL, validation_alias="MAGI_EMBEDDING_MODEL"
    )
    # Commit hash of the model repository. Required for any model but the default one,
    # whose revision is pinned in the code: weights must never change under an index.
    embedding_revision: str | None = Field(default=None, validation_alias="MAGI_EMBEDDING_REVISION")
    # Where the model is downloaded on first use. Default: <MAGI_DATA_DIR>/models.
    model_cache_dir: Path | None = Field(default=None, validation_alias="MAGI_MODEL_CACHE_DIR")
    embedding_batch_size: int = Field(
        default=16, ge=1, le=256, validation_alias="MAGI_EMBEDDING_BATCH_SIZE"
    )
    # CPU threads for the model; 0 lets the runtime decide.
    embedding_threads: int = Field(default=0, ge=0, validation_alias="MAGI_EMBEDDING_THREADS")

    # Background indexer.
    indexer_enabled: bool = Field(default=True, validation_alias="MAGI_INDEXER_ENABLED")
    indexer_poll_seconds: float = Field(
        default=2.0, gt=0, validation_alias="MAGI_INDEXER_POLL_SECONDS"
    )
    # A document left `indexing` longer than this (a crashed worker) is queued again.
    indexer_stuck_seconds: int = Field(
        default=900, ge=30, validation_alias="MAGI_INDEXER_STUCK_SECONDS"
    )

    # Hybrid search: Reciprocal Rank Fusion constant, branch weights, candidates per branch.
    search_rrf_k: int = Field(default=60, ge=1, le=1000, validation_alias="MAGI_SEARCH_RRF_K")
    search_weight_exact: float = Field(
        default=1.0, ge=0, le=10, validation_alias="MAGI_SEARCH_WEIGHT_EXACT"
    )
    search_weight_semantic: float = Field(
        default=1.0, ge=0, le=10, validation_alias="MAGI_SEARCH_WEIGHT_SEMANTIC"
    )
    search_weight_entity: float = Field(
        default=1.0, ge=0, le=10, validation_alias="MAGI_SEARCH_WEIGHT_ENTITY"
    )
    search_branch_limit: int = Field(
        default=50, ge=1, le=500, validation_alias="MAGI_SEARCH_BRANCH_LIMIT"
    )
    # Semantic neighbours below this cosine similarity are dropped unless another branch
    # also found them. Calibrated for multilingual-e5-base (matching ~0.82-0.88,
    # unrelated ~0.66-0.76).
    search_semantic_min_similarity: float = Field(
        default=0.78, ge=-1, le=1, validation_alias="MAGI_SEARCH_SEMANTIC_MIN_SIMILARITY"
    )

    # Second stage of the search: a local cross-encoder scores the question against each of
    # the best ``rerank_top_n`` results and orders them. Off by default: the model is
    # downloaded (about 470 MB) the first time it is needed. Any model but the default one
    # needs its commit, `owner/name@<40 hex characters>`: weights are always pinned.
    rerank_enabled: bool = Field(default=False, validation_alias="MAGI_RERANK_ENABLED")
    rerank_model: str = Field(
        default=DEFAULT_RERANK_MODEL,
        pattern=RERANK_MODEL_PATTERN,
        max_length=200,
        validation_alias="MAGI_RERANK_MODEL",
    )
    rerank_top_n: int = Field(default=30, ge=2, le=50, validation_alias="MAGI_RERANK_TOP_N")

    # Evaluation runs that judge answers: the provider and model of the judge. Both empty:
    # such runs are not available.
    eval_judge_provider: str = Field(
        default="", max_length=64, validation_alias="MAGI_EVAL_JUDGE_PROVIDER"
    )
    eval_judge_model: str = Field(
        default="", max_length=200, validation_alias="MAGI_EVAL_JUDGE_MODEL"
    )

    # Governance. ISO 4217 code shown next to costs (the prices entered by the admin are
    # in this currency; nothing is converted). Days a new API key stays valid.
    currency: str = Field(default="EUR", pattern=r"^[A-Z]{3}$", validation_alias="MAGI_CURRENCY")
    api_key_max_days: int = Field(
        default=90, ge=1, le=365, validation_alias="MAGI_API_KEY_MAX_DAYS"
    )

    # Sharing a personal document needs the approval of another person (`documents.review`).
    sharing_review_required: bool = Field(
        default=False, validation_alias="MAGI_SHARING_REVIEW_REQUIRED"
    )
    # Restoring a deleted user needs the approval of another person who manages users.
    user_restore_second_approver: bool = Field(
        default=True, validation_alias="MAGI_USER_RESTORE_SECOND_APPROVER"
    )

    @property
    def resolved_model_cache_dir(self) -> Path:
        return self.model_cache_dir or (self.data_dir / "models")

    @field_validator("trusted_proxies", mode="before")
    @classmethod
    def _parse_trusted_proxies(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        networks: list[IPNetwork] = []
        for position, entry in enumerate(value.split(","), start=1):
            entry = entry.strip()
            if not entry:
                continue
            try:
                networks.append(ipaddress.ip_network(entry, strict=False))
            except ValueError:
                raise ValueError(
                    f"MAGI_TRUSTED_PROXIES entry {position} is not an IP address or CIDR network"
                ) from None
        return tuple(networks)

    @field_validator("public_url")
    @classmethod
    def _check_public_url(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if value and re.fullmatch(r"https?://[A-Za-z0-9.\-\[\]:]+", value) is None:
            raise ValueError("MAGI_PUBLIC_URL must be like https://host or https://host:port")
        return value

    @field_validator("embedding_revision", mode="before")
    @classmethod
    def _blank_revision(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @model_validator(mode="after")
    def _pinned_model(self) -> "Settings":
        if self.embedding_revision is not None and not _COMMIT.fullmatch(self.embedding_revision):
            raise ValueError("MAGI_EMBEDDING_REVISION must be a 40-character commit hash")
        if (
            self.embedder == "onnx"
            and self.embedding_model != DEFAULT_EMBEDDING_MODEL
            and self.embedding_revision is None
        ):
            raise ValueError(
                "MAGI_EMBEDDING_MODEL is not the default model: set MAGI_EMBEDDING_REVISION "
                "to the commit hash of the model repository to use"
            )
        return self

    @field_validator(
        "anthropic_api_key",
        "ollama_base_url",
        "openai_api_key",
        "google_cloud_project",
        "google_cloud_location",
        mode="before",
    )
    @classmethod
    def _blank_is_unset(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("secret_key")
    @classmethod
    def _check_secret_key(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value().strip()
        if raw.lower() in _SECRET_KEY_PLACEHOLDERS:
            raise ValueError(f"MAGI_SECRET_KEY is still the placeholder; {_SECRET_KEY_HINT}")
        if len(raw) < SECRET_KEY_MIN_LENGTH:
            raise ValueError(
                f"MAGI_SECRET_KEY must be at least {SECRET_KEY_MIN_LENGTH} characters; "
                + _SECRET_KEY_HINT
            )
        return value

    @field_validator("secret_key_previous", mode="before")
    @classmethod
    def _blank_previous_key(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("secret_key_previous")
    @classmethod
    def _check_previous_key(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and len(value.get_secret_value().strip()) < SECRET_KEY_MIN_LENGTH:
            raise ValueError(
                f"MAGI_SECRET_KEY_PREVIOUS must be at least {SECRET_KEY_MIN_LENGTH} characters"
            )
        return value

    @property
    def is_development(self) -> bool:
        return self.environment == "development"

    @property
    def async_database_url(self) -> str:
        """Database URL normalized to the asyncpg driver."""
        url = self.database_url
        for prefix in ("postgresql://", "postgres://"):
            if url.startswith(prefix):
                return "postgresql+asyncpg://" + url[len(prefix) :]
        return url


class ConfigurationError(RuntimeError):
    """Settings are missing or invalid. The message never contains the values."""


@lru_cache
def get_settings() -> Settings:
    try:
        return Settings()  # type: ignore[call-arg]
    except ValidationError as exc:
        # Pydantic's own message echoes the input, which may be a secret.
        problems = [
            f"{'.'.join(str(p) for p in err['loc']) or 'settings'}: {err['msg']}"
            for err in exc.errors()
        ]
        raise ConfigurationError("Invalid configuration:\n  " + "\n  ".join(problems)) from None
