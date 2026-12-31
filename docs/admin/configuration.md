# Configuration

Settings come from environment variables, read from `.env` (the template is `env.example`).

Variables marked **Web app** can also be changed at run time under the instance settings; a value
stored there wins over the environment until it is removed.

## Environment file and secret key

```sh
./init.sh                # creates .env with random secrets (Windows: .\init.ps1)
docker compose up -d --wait
```

`MAGI_SECRET_KEY` is mandatory: at least 32 characters, never the placeholder.
The API, the migrations and the command line refuse to start without a valid one.
Generate it with:

```sh
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

It encrypts the provider keys and the MFA secrets in the database. To change it later,
follow [Changing the secret key](security.md#changing-the-secret-key).

`MAGI_ENVIRONMENT` defaults to `production`, where session cookies are marked
`Secure` (HTTPS only). Set it to `development` only for local work over plain HTTP.

The API listens on `http://localhost:8000` (`/health`, `/health/ready`).
PostgreSQL is published on port 5432. Both ports can be changed in `.env`. Its server log runs
with `log_error_verbosity=terse`, so that a failing statement does not leave the values of the
row there; set the same on a PostgreSQL server of your own.

## Editing settings in the web app

**Settings editable in the web app.** `GET /api/v1/settings` (`settings.manage`) lists
the settings an administrator can change at run time, each with its bounds, its
default and where the value comes from; `PATCH /api/v1/settings` changes several at once
(all or none), `POST /api/v1/settings/{key}/reset` goes back to the environment value. They
are stored in the database, audited with before and after, and take effect within a few
seconds on every worker. Editable: context budgets and limits (`MAGI_CONTEXT_*`,
`MAGI_SESSION_MAX_PINNED`, `MAGI_CHAT_HISTORY_TOKEN_BUDGET`), search weights, thresholds
and branch limit (`MAGI_SEARCH_*`), `MAGI_MAX_UPLOAD_MB`, `MAGI_MAX_ATTACHMENT_MB`, `MAGI_MAX_UNSENT_ATTACHMENT_GB`, OCR (`MAGI_OCR_*`), floor and
draft timings, `MAGI_PROVIDER_HEALTH_INTERVAL_SECONDS` (switching the checks on from
`0` needs a restart), `MAGI_STATUS_CACHE_SECONDS`, `MAGI_MODEL_KNOWLEDGE_DEFAULT`,
`MAGI_CHAT_MAX_TOKENS`, `MAGI_ANSWER_LANGUAGE`, re-ranking (`MAGI_RERANK_*`), `MAGI_SUGGESTIONS_ENABLED`,
`MAGI_HISTORY_SUMMARY_ENABLED`, the judge (`MAGI_EVAL_JUDGE_*`), `MAGI_CURRENCY` (ISO 4217, default `EUR`),
`MAGI_API_KEY_MAX_DAYS` (1 to 365, default 90), `MAGI_SHARING_REVIEW_REQUIRED`
(default off: when on, making a personal document shared needs the approval of someone
else who holds `documents.review`; switching it off withdraws the requests still pending
and tells who asked) and `MAGI_USER_RESTORE_SECOND_APPROVER` (default on, see [Deleting a user](governance.md#deleting-a-user); changing it needs every permission and a proof of identity). Everything else (database URL, secret
key, provider keys, proxies, paths, embedding model, indexer, extraction limits) is
environment-only: the settings list says only whether it is set, never its value.
The **Web app** column of the tables below marks every editable setting.

## Database

| Variable | Default | What it does |
|---|---|---|
| `POSTGRES_USER` | `magi` | Database user (Compose `db` service) |
| `POSTGRES_PASSWORD` | set by `init.sh` | Database password |
| `POSTGRES_DB` | `magi` | Database name |
| `POSTGRES_PORT` | `5432` | Published port, loopback only |
| `DATABASE_URL` | set by `init.sh` | Used when the backend runs on the host; inside Compose the API builds its own |

## Network and addresses

| Variable | Default | What it does |
|---|---|---|
| `MAGI_API_PORT` | `8000` | Published API port |
| `MAGI_API_BIND` | `127.0.0.1` | Address the API port is published on |
| `MAGI_WEB_BIND` | `127.0.0.1` | Address of the web application (`0.0.0.0` with HTTPS) |
| `MAGI_WEB_PORT` | `8080` | Port of the web application |
| `MAGI_HTTPS_PORT` | `8443` | Published HTTPS port (`deploy/compose.tls.yml`) |
| `MAGI_TLS_HOST` | empty | Host name of the generated certificate |
| `MAGI_NET_SUBNET` | `172.31.250.0/24` | Subnet of the Compose network |
| `MAGI_WEB_ADDRESS` | `172.31.250.10` | Fixed address of the web container |
| `MAGI_TRUSTED_PROXIES` | the web container (Compose) | Addresses or CIDRs allowed to set `X-Forwarded-For` to the API |
| `MAGI_WEB_TRUSTED_PROXIES` | empty | Address or CIDR of your reverse proxy, as the web container sees it |
| `MAGI_PUBLIC_URL` | empty | Address people open MAGI at (`https://magi.example.test`): links given to Nik, password recovery, alerts |

## Security and accounts

| Variable | Default | What it does |
|---|---|---|
| `MAGI_SECRET_KEY` | set by `init.sh` | Mandatory, at least 32 characters: encrypts stored secrets |
| `MAGI_SECRET_KEY_PREVIOUS` | empty | The old key, only while [changing it](security.md#changing-the-secret-key) |
| `MAGI_ENVIRONMENT` | `production` | `development` only for local work over plain HTTP |
| `MAGI_ARGON2_TIME_COST` | `3` | Argon2id time cost |
| `MAGI_ARGON2_MEMORY_COST` | `65536` | Argon2id memory cost, KiB |
| `MAGI_ARGON2_PARALLELISM` | `4` | Argon2id parallelism |
| `MAGI_ARGON2_MAX_THREADS` | `4` | Argon2 computations at the same time |
| `MAGI_ADMIN_PASSWORD` | empty | Password read by `create-admin` and `reset-password` instead of the prompt |
| `MAGI_DELETED_USER_DAYS` | `30` | Days the personal material of a deleted user is kept; `0` purges with the deletion |

## Model providers

| Variable | Default | What it does |
|---|---|---|
| `ANTHROPIC_API_KEY` | empty | Key for Claude |
| `OPENAI_API_KEY` | empty | Key for OpenAI |
| `GOOGLE_CLOUD_PROJECT` | empty | Project for Gemini (Vertex AI) |
| `GOOGLE_CLOUD_LOCATION` | empty | Location for Gemini |
| `GOOGLE_APPLICATION_CREDENTIALS` | empty | Service-account file, used when `use_adc` is on |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | Ollama or another OpenAI-compatible server |
| `OLLAMA_BASE_URL_DOCKER` | `http://host.docker.internal:11434` | The same, as the Compose containers see it |

## Answers

| Variable | Default | Web app | What it does |
|---|---|---|---|
| `MAGI_CHAT_MAX_TOKENS` | `2048` | yes | Output tokens of one call, reasoning included |
| `MAGI_ANSWER_LANGUAGE` | `auto` | yes | `auto`, `it`, `en` |
| `MAGI_CHAT_HISTORY_TOKEN_BUDGET` | `8000` | yes | Tokens of history sent |
| `MAGI_CHAT_MAX_STREAMS_PER_USER` | `3` |  | Answers one user may have running |
| `MAGI_CHAT_STREAM_STALE_SECONDS` | `120` |  | A process silent this long is gone: its answers are resumed |
| `MAGI_CHAT_HEARTBEAT_SECONDS` | `15` |  | Keep-alive interval of the answer stream |
| `MAGI_RUN_AUTO_RESUME_MAX` | `1` | yes | Automatic resumes of an interrupted answer |
| `MAGI_RUN_PARKED_DAYS` | `7` | yes | Days an interrupted answer can be continued |
| `MAGI_MODEL_KNOWLEDGE_DEFAULT` | `true` | yes | New sessions may add the model's general knowledge, labelled |
| `MAGI_SUGGESTIONS_ENABLED` | `false` | yes | Suggested follow-up questions |
| `MAGI_HISTORY_SUMMARY_ENABLED` | `true` | yes | Summarize older turns |
| `MAGI_EVAL_JUDGE_PROVIDER` | empty | yes | Provider of the judge of evaluation runs |
| `MAGI_EVAL_JUDGE_MODEL` | empty | yes | Model of the judge |

## Context

| Variable | Default | Web app | What it does |
|---|---|---|---|
| `MAGI_CONTEXT_TOKEN_BUDGET` | `16000` | yes | Cap of the context of an answer |
| `MAGI_CONTEXT_SAFETY_MARGIN` | `1000` | yes | Tokens left free in the model window |
| `MAGI_CONTEXT_RETRIEVED_LIMIT` | `20` | yes | Chunks retrieved per question |
| `MAGI_CONTEXT_PINNED_CHUNKS` | `8` | yes | Best chunks of a pinned document too large to send whole |
| `MAGI_SESSION_MAX_PINNED` | `10` | yes | Pinned documents per session |
| `MAGI_CONTEXT_FOLLOWUP_WORDS` | `6` | yes | Shorter questions also search with the previous one |

## Tools

| Variable | Default | Web app | What it does |
|---|---|---|---|
| `MAGI_TOOL_STEPS_MANUAL` | `5` | yes | Steps without autonomy |
| `MAGI_TOOL_STEPS_DEFAULT` | `50` | yes | Steps with autonomy |
| `MAGI_TOOL_STEPS_INVESTIGATION` | `80` | yes | Steps after a confirmed-enough serious verdict |
| `MAGI_VERDICT_CONFIDENCE_FLOOR` | `70` | yes | Confidence that verdict needs, percent |
| `MAGI_RUN_MAX_MINUTES` | `60` | yes | Work time of one answer |
| `MAGI_RUN_CONTEXT_TOKEN_BUDGET` | `64000` | yes | Context with tool results |
| `MAGI_RUN_TOKEN_BUDGET` | `2000000` | yes | Tokens of all steps together |
| `MAGI_TOOL_CALLS_PER_STEP` | `8` | yes | Tool calls in one step |
| `MAGI_TOOL_RESULT_MAX_CHARS` | `12000` | yes | Longer results are cut |
| `MAGI_TOOL_TIMEOUT_SECONDS` | `60` | yes | Time limit of one call |
| `MAGI_TOOL_CONFIRMATION_HOURS` | `24` | yes | After this an unanswered confirmation counts as refused |
| `MAGI_RUN_MAX_WAIT_HOURS` | `72` | yes | Waiting for people, in all |

## Collaborative sessions

| Variable | Default | Web app | What it does |
|---|---|---|---|
| `MAGI_FLOOR_IDLE_SECONDS` | `30` | yes | Inactivity after which the floor is released |
| `MAGI_DRAFT_MIN_INTERVAL_MS` | `200` | yes | Minimum interval between draft updates |
| `MAGI_DRAFT_MAX_CHARS` | `8000` | yes | Longest draft shared |
| `MAGI_LIVE_MAX_STREAMS_PER_USER` | `12` |  | Open live views per user, per process |

## Files and OCR

| Variable | Default | Web app | What it does |
|---|---|---|---|
| `MAGI_DATA_DIR` | `./data` |  | Originals and models (`/data` in Compose) |
| `MAGI_MAX_UPLOAD_MB` | `50` | yes | Largest import |
| `MAGI_MAX_ATTACHMENT_MB` | `400` | yes | Largest attachment |
| `MAGI_MAX_UNSENT_ATTACHMENT_GB` | `10` | yes | Per user, files not sent yet; `0` no limit |
| `MAGI_ATTACHMENT_UPLOADS_PER_USER` | `4` |  | Files of one user received at a time, all processes together |
| `MAGI_ATTACHMENT_UPLOAD_TIMEOUT_SECONDS` | `1800` |  | Time a file may take to arrive |
| `MAGI_ATTACHMENT_EXTRACTION_CONCURRENCY` | `2` |  | Attachments read at the same time |
| `MAGI_UNSENT_ATTACHMENT_HOURS` | `24` |  | A file never sent is removed after this |
| `MAGI_EXTRACTION_TIMEOUT_SECONDS` | `60` |  | Time limit of PDF extraction |
| `MAGI_EXTRACTION_CONCURRENCY` | `2` |  | Extractions at a time |
| `MAGI_EXTRACTION_MEMORY_MB` | `2048` |  | Memory of that process; `0` no limit, else at least 256 (not on Windows) |
| `MAGI_PDF_MAX_PAGES` | `2000` |  | Page limit |
| `MAGI_OCR_ENABLED` | `true` | yes | OCR for images and pages without text |
| `MAGI_OCR_MAX_PAGES` | `50` | yes | OCR pages per document |
| `MAGI_OCR_TIMEOUT_SECONDS` | `120` | yes | OCR time per document |
| `MAGI_OCR_MEMORY_MB` | `1024` | yes | Memory per OCR program; `0` no limit, else at least 256 |

## Indexing, search and embeddings

| Variable | Default | Web app | What it does |
|---|---|---|---|
| `MAGI_ENTITIES_PREVIEW_CHARS` | `200000` |  | Characters read before a document is indexed |
| `MAGI_MAX_ENTITIES_PER_CHUNK` | `500` |  | Entities stored per chunk |
| `MAGI_MAX_ENTITIES_PER_DOCUMENT` | `20000` |  | Entities stored per document |
| `MAGI_MAX_CHUNKS_PER_DOCUMENT` | `5000` |  | Beyond: indexing error |
| `MAGI_EMBEDDING_MODEL` | `intfloat/multilingual-e5-base` |  | Changing it requires re-indexing everything |
| `MAGI_EMBEDDING_REVISION` | empty |  | Commit hash, mandatory for any other model |
| `MAGI_EMBEDDER` | `onnx` |  | Embedding runtime |
| `MAGI_MODEL_CACHE_DIR` | `<MAGI_DATA_DIR>/models` |  | Model download cache |
| `MAGI_EMBEDDING_BATCH_SIZE` | `16` |  | Batch size |
| `MAGI_EMBEDDING_THREADS` | `0` |  | CPU threads; `0` lets the runtime decide |
| `MAGI_INDEXER_ENABLED` | `true` |  | Background indexer |
| `MAGI_INDEXER_POLL_SECONDS` | `2` |  | Poll interval |
| `MAGI_INDEXER_STUCK_SECONDS` | `900` |  | A silent job is queued again after this |
| `MAGI_SEARCH_RRF_K` | `60` | yes | Rank fusion constant |
| `MAGI_SEARCH_WEIGHT_EXACT` | `1.0` | yes | Weight of exact matches |
| `MAGI_SEARCH_WEIGHT_SEMANTIC` | `1.0` | yes | Weight of semantic matches |
| `MAGI_SEARCH_WEIGHT_ENTITY` | `1.0` | yes | Weight of entity matches |
| `MAGI_SEARCH_BRANCH_LIMIT` | `50` | yes | Candidates per branch |
| `MAGI_SEARCH_SEMANTIC_MIN_SIMILARITY` | `0.78` | yes | Semantic-only matches below this are dropped |
| `MAGI_RERANK_ENABLED` | `false` | yes | Re-rank the best results |
| `MAGI_RERANK_MODEL` | `cross-encoder/mmarco-mMiniLMv2-L12-H384-v1` | yes | `owner/name@<commit hash>` for another |
| `MAGI_RERANK_TOP_N` | `30` | yes | Results re-ranked |

## Operations and governance

| Variable | Default | Web app | What it does |
|---|---|---|---|
| `MAGI_PROVIDER_HEALTH_INTERVAL_SECONDS` | `60` | yes | Provider checks; `0` off |
| `MAGI_STATUS_CACHE_SECONDS` | `5` | yes | Status answer reused |
| `MAGI_STATUS_HISTORY_DAYS` | `90` | yes | Status history kept |
| `MAGI_MAIL_MAX_PER_HOUR` | `200` | yes | E-mails per hour; the SMTP server is set in the web app only |
| `MAGI_CURRENCY` | `EUR` | yes | ISO 4217, shown next to costs |
| `MAGI_API_KEY_MAX_DAYS` | `90` | yes | Longest life of a new API key |
| `MAGI_SHARING_REVIEW_REQUIRED` | `false` | yes | Sharing a personal document needs a reviewer |
| `MAGI_USER_RESTORE_SECOND_APPROVER` | `true` | yes | Restoring a deleted user needs a second person |

## Upgrades and development

| Variable | Default | What it does |
|---|---|---|
| `MAGI_ALLOW_LOSSY_DOWNGRADE` | empty | `1` allows a database downgrade that loses entity corrections |
| `MAGI_REQUIRE_DB` | empty | `1` makes integration tests fail without a database (development) |
