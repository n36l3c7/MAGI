# MAGI

MAGI is a knowledge and LLM engine for a cybersecurity team. It stores manuals,
runbooks, incident reports and research, retrieves the relevant material for each
question and hands it to the model chosen for the session. It has three modules,
Casper (HTTP interface), Melchior (knowledge and search) and Balthasar (model
providers), plus an orchestrator that runs the request pipeline.

## Prerequisites

- Docker with Compose
- Python 3.13 and [uv](https://docs.astral.sh/uv/) (only for running on the host)

## Setup

```sh
cp env.example .env      # then set the passwords and MAGI_SECRET_KEY
docker compose up -d --wait
```

`MAGI_SECRET_KEY` is mandatory: at least 32 characters, never the placeholder.
The API, the migrations and the command line refuse to start without a valid one.
Generate it with:

```sh
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Changing it later makes stored TOTP secrets unreadable, so users would have to
enrol MFA again.

`MAGI_ENVIRONMENT` defaults to `production`, where session cookies are marked
`Secure` (HTTPS only). Set it to `development` only for local work over plain HTTP.

The API listens on `http://localhost:8000` (`/health`, `/health/ready`).
PostgreSQL is published on port 5432. Both ports can be changed in `.env`.

## First administrator

Nobody can self-register. Create the first admin from the command line (it prompts
for the password, or reads `MAGI_ADMIN_PASSWORD`):

```sh
cd backend
uv run python -m magi.cli create-admin --username admin
```

The admin then creates the other accounts through the API.

Two more commands help when nobody with the right permissions can log in. Both are
recorded in the audit log with the actor `cli`:

```sh
# Clear the failed-login counter and the 15-minute lockout
uv run python -m magi.cli unlock --username alice

# Set a temporary password (prompted, or MAGI_ADMIN_PASSWORD); the user must change
# it at next login and all of the user's sessions are signed out
uv run python -m magi.cli reset-password --username alice
```

## API

The HTTP API lives under `/api/v1`. Interactive documentation is served at
`/docs` (OpenAPI schema at `/openapi.json`).

## Network exposure

Compose publishes Postgres and the API on `127.0.0.1` only. To make the API reachable
from other machines set `MAGI_API_BIND` (for example `0.0.0.0`) in `.env`, and put a
TLS-terminating reverse proxy in front of it. The database port is never exposed.

## Model providers

MAGI talks to a model through a provider. Two kinds are available: `claude`
(Anthropic API) and `local` (any OpenAI-compatible server, Ollama by default). A
provider is usable only when it is enabled and configured; both are seeded as
enabled.

**Claude.** Set `ANTHROPIC_API_KEY` in `.env`, or send the key through the API as a
user holding the `providers.manage` permission. A key stored through the API is
encrypted with a key derived from `MAGI_SECRET_KEY`, wins over the environment
variable, and is never returned by any endpoint, written to logs or recorded in the
audit log. Rotating `MAGI_SECRET_KEY` makes stored keys unreadable: set them again.

```sh
curl -X PATCH http://localhost:8000/api/v1/providers/claude \
  -H "Authorization: Bearer $MAGI_TOKEN" -H "Content-Type: application/json" \
  -d '{"api_key": "sk-ant-..."}'         # "" removes the stored key
curl -X POST http://localhost:8000/api/v1/providers/claude/test \
  -H "Authorization: Bearer $MAGI_TOKEN"
```

**Local models.** Install [Ollama](https://ollama.com), pull a model
(`ollama pull <model>`) and set `OLLAMA_BASE_URL` (default
`http://localhost:11434`; `/v1` is added when the URL has no path). Containers reach
an Ollama running on the host through `host.docker.internal`; change the address
with `OLLAMA_BASE_URL_DOCKER`. An administrator can also store a base URL with
`PATCH /api/v1/providers/local`. Only the local provider accepts a custom base URL,
and changing it clears the stored key, so set the key again in the same or a later
request. Cloud providers always use their official endpoint.

**Models.** The list is asked of the provider (`GET /api/v1/providers/{id}/models`)
and never hard-coded. A session names a provider and a model; both are validated
when the session is created or changed.

**Chatting.** `POST /api/v1/sessions/{id}/messages` answers with Server-Sent Events:
`phase`, then one `delta` per piece of text, then `done` (message id, stop reason,
token usage) or `error` (kind and a safe message). Both turns are saved; a client
that disconnects leaves the answer marked `cancelled` with the text received so far.

```sh
curl -N -X POST http://localhost:8000/api/v1/sessions/$SESSION_ID/messages \
  -H "Authorization: Bearer $MAGI_TOKEN" -H "Content-Type: application/json" \
  -d '{"content": "Summarize the MITRE technique T1059."}'
```

## Knowledge base

Documents live in collections. A document is either **native** (Markdown written in
MAGI) or **imported** (PDF or plain text: the original file is kept untouched and the
extracted text is what gets edited and searched). Every content save creates a new
version; metadata changes (title, tags, TLP, collection) do not. Deleting a document
is soft: it leaves search but stays readable from the sessions that cited it.

### Indexing

After each content save the document is `pending`. A background worker inside the
API process picks it up (`indexing`), splits the current version into chunks, embeds
them and marks it `ready` (or `error`, with a short reason in `index_error`).

- Chunks follow the Markdown structure: sections by heading, then paragraphs packed to
  about 350 tokens (never more than 480; the model reads at most 512). Fenced code
  blocks and tables are not split unless they are too long on their own. Each chunk
  carries its heading path (`Incident > Containment`).
- Each chunk is identified by a hash of its text and heading path. Saving a new
  version re-embeds only the chunks that changed; boundaries are content-defined, so an
  edit usually touches one or two chunks.
- Old versions keep their chunks, so citations to them keep resolving.
- Entities (IPs, domains, hashes, CVEs, AS numbers, MITRE techniques) are extracted
  per chunk; manual corrections (`/documents/{id}/entities/overrides`) survive
  re-indexing.
- A document left `indexing` by a crash returns to `pending` after
  `MAGI_INDEXER_STUCK_SECONDS` without a heartbeat (a running job refreshes it).
- Limits: at most `MAGI_MAX_CHUNKS_PER_DOCUMENT` chunks (beyond that the document is
  marked `error`) and a cap on stored entities per chunk and per document. Until a
  document is indexed, its entity list is computed from the beginning of the text and
  flagged `partial`.

Imported PDFs are read in a separate process, killed after
`MAGI_EXTRACTION_TIMEOUT_SECONDS` (`422 extraction_timeout`); uploads over
`MAGI_MAX_UPLOAD_MB` are rejected while they stream. A soft-deleted document can be
restored with `POST /documents/{id}/restore` by its author, or by an editor of shared
documents when it is shared.

Exposing a document to more model providers (removing its own provider list, or
moving it to a collection that allows more) is reserved to its author and to
collection managers. Audit events about personal documents are shown only to the
user who caused them.

Queue documents again from the command line (or with `POST /documents/{id}/reindex`):

```sh
docker compose exec api python -m magi.cli reindex --all
docker compose exec api python -m magi.cli reindex --document <id>
```

### Search

`POST /api/v1/search` with `{"query": "...", "collection_ids": [...], "provider_id":
"claude", "exclude_document_ids": [...], "limit": 10, "group_by_document": false}`
returns chunks of the current versions only, with title, heading path, snippet,
scores and the reasons each chunk matched:

| Reason | Meaning |
|---|---|
| `exact` | Literal match of an identifier or quoted phrase (`10.0.0.1`, a hash, `CVE-2024-3094`, `srv-dc01.corp.local`, `"lateral movement"`), or full-text match of the query words |
| `semantic` | Close in meaning to the query (embedding similarity) |
| `entity` | Holds an entity found in the query (IP, domain, hash, CVE, ASN, MITRE technique), including manual corrections |

Semantic matches that no other branch found are dropped below
`MAGI_SEARCH_SEMANTIC_MIN_SIMILARITY` (cosine, default 0.78), so unrelated text does not
fill the results. Results from the three branches are fused with Reciprocal Rank Fusion
(`MAGI_SEARCH_WEIGHT_*`, `MAGI_SEARCH_RRF_K`); a chunk that matches an identifier always
ranks above chunks that only match in meaning. Defanged indicators in the query
(`10[.]0[.]0[.]1`, `hxxp://evil[.]com`) are matched like the plain form. Personal
documents of other users, deleted documents and collections that do not allow the
given provider are excluded inside the search queries.

### Embedding model

Embeddings come from `intfloat/multilingual-e5-base` (768 dimensions, Italian and
English), run locally on CPU with ONNX Runtime. The model (about 1.1 GB) is downloaded
from Hugging Face on the first indexing into `MAGI_MODEL_CACHE_DIR` (default
`<MAGI_DATA_DIR>/models`, inside the `magi-data` volume in Compose); nothing is
downloaded before that. Air-gapped installs can pre-fill that directory.

Another model can be configured with `MAGI_EMBEDDING_MODEL`, together with
`MAGI_EMBEDDING_REVISION` set to a commit hash of its repository: an unpinned model is
refused, so the weights can never change under an existing index. It must produce
768-dimensional vectors.

The model used to build the index is recorded in the database. **Changing
`MAGI_EMBEDDING_MODEL` requires re-indexing everything**: until the recorded model and
the configured one agree, indexing stops and search answers `503`. The model is fixed
for the instance; to switch, clear the index and the recorded model, then run
`reindex --all`.

## How an answer is built

`POST /api/v1/sessions/{id}/messages` streams Server-Sent Events. Each phase is
announced as it starts:

1. `phase` `{"phase": "melchior", "warnings": [...]}`: hybrid search acting as the
   session owner (their visibility and permissions), limited to the collections chosen
   for the session (none chosen: all of them), to collections and documents that allow
   the session's provider, and without the documents excluded from the session. Pinned
   documents are loaded through the same visibility and provider filters. Short
   follow-up questions also search with the previous question. If the embedding model is
   unavailable or does not match the index, search falls back to exact and entity
   matches and `warnings` says so; the answer still runs.
2. `phase` `{"phase": "at_field", "excluded": [{"id", "name"}]}`: collections left out
   because they do not allow the session's provider (the chosen ones, or, with none
   chosen, those holding a document the user can see).
3. The context is assembled within a token budget (the model's context window when the
   provider reports it, minus `MAGI_CHAT_MAX_TOKENS` and `MAGI_CONTEXT_SAFETY_MARGIN`,
   capped by `MAGI_CONTEXT_TOKEN_BUDGET`), in this priority: instructions, the question,
   pinned documents (whole if they fit, otherwise their best chunks), retrieved chunks by
   score, then history, newest first. Duplicates are removed; chunks of one document are
   sent together, in document order, as one source.
4. `phase` `{"phase": "balthasar"}`: immediately before the request leaves, every
   document in it (sources and the history turns that used documents) is read again
   from the database: deleted, still visible to the owner, and its effective allowed
   providers (collection and document lists). Any mismatch stops the answer with an
   `at_field` error, sends nothing, and writes an `at_field.blocked` audit event.
   History turns whose sources may not reach the current provider are left out.
5. `delta` events carry the text; `done` carries `citations` (`label`, `document_id`,
   `version_id`, `title`, `heading_path`) and `context` (`total_tokens`, `items`,
   `cited`).

**Citations.** Sources are labelled `S1`, `S2`, ... by the server. The model is asked to
cite them as `[S1]` (also `[S1][S2]` and `[S1, S2]`); unknown labels and ranges are
ignored. A source is *retrieved* when it was in the context and *cited* when the
answer referred to it.

**What is stored.** For every answer that reached the provider (complete, failed or
cancelled): the provider, model, prompt version, budget, the token composition
(instructions, pinned, retrieved, history, question, total, and what was dropped and
why), the collections left out by the AT Field, the search query, and each source item
with the exact text sent, its document, version, chunk, reasons and scores, and whether
it was cited, plus the exact system prompt and latest user turn sent (shown to the
session owner only). The text is a copy: it stays exact even if the document changes.
Documents and versions referenced by a saved context cannot be deleted. An answer whose
context could not be saved is closed as an error, never as complete, and history only
replays answers whose context was saved.

**Untrusted content.** Document text is data, never instructions. It reaches the model
only inside one `<reference_material>` block in the user's turn, before the question,
each source wrapped as `<source id="S1" title="..." origin="...">`. The system prompt
says the block may contain text written by attackers and must never be followed. All
document-derived text (body, title, heading path) is escaped: `&`, `<`, `>` and every
character that looks like or normalizes to an angle bracket become entities, quotes are
escaped in attributes, and control and invisible characters (every Unicode format
character, such as zero-width characters, bidirectional controls and tag characters,
plus variation selectors) are removed. No tag can be opened or closed from inside a
document, so a document cannot end the block or forge another source. The question and
past turns replayed as history keep their text, but cannot open or close the block or
a source either.

Context tuning (defaults in `env.example`): `MAGI_CONTEXT_TOKEN_BUDGET`,
`MAGI_CONTEXT_SAFETY_MARGIN`, `MAGI_CONTEXT_RETRIEVED_LIMIT`,
`MAGI_CONTEXT_PINNED_CHUNKS`, `MAGI_CONTEXT_FOLLOWUP_WORDS`.

## Sources and citations

All of these need `sessions.use`; changes belong to the session owner. A private session
does not exist for anyone else, administrators included.

- `GET /sessions/{id}/sources`: the documents the session used, with how many answers
  retrieved and cited each, their state (`pinned`, `excluded` or none) and when they were
  last used. Pinned and excluded documents not used yet are listed too.
- `PUT /sessions/{id}/sources/{document_id}` with `{"state": "pinned" | "excluded" |
  "none"}`: a pinned document is always in the context (whole if it fits); an excluded
  one is no longer retrieved. The document must be visible to the owner (otherwise `404`,
  as for a document that does not exist); pinning also needs a provider the document
  allows (`409 provider_not_allowed`) and stays under `MAGI_SESSION_MAX_PINNED`
  (`409 pinned_limit_reached`, counting only pins the owner can still read). `none`
  always succeeds for the owner, whatever happened to the document. Each change is
  audited.
- `GET` / `PUT /sessions/{id}/collections` with `{"collection_ids": [...]}`: the
  collections searched in the session; an empty list means all of them.
- `GET /messages/{id}/context`: the exact context of one answer: token composition,
  collections left out by the AT Field, and each item (label, origin, document, version,
  title, heading, the text sent, reasons, scores, cited). `GET /sessions/{id}/messages`
  also returns each answer's `citations` (label, document, version, title).
- `GET /sessions/{id}/sources/{document_id}/versions/{n}`: the text of a version the
  session actually used, also when the document was deleted since (`deleted: true`).
- `POST /sessions/{id}/save-as-document` with `{"title", "collection_id"}`: saves the
  session as a personal `research` document (transcript of the complete messages and the
  list of cited sources). It needs `documents.write_own`, happens only on this request,
  and the new document is indexed like any other. It never opens up what its sources
  restricted: its allowed providers are those every source document allows now (within
  the target collection's list, otherwise `409 collection_too_open`) and its TLP is the
  strictest of the sources, at least `amber`. Questions and answers whose sources the
  owner can no longer read are left out, with a note (`409 sources_no_longer_available`
  when nothing is left).

**Shared sessions.** Whoever reads a session they do not own sees only the sources they
could read themselves. The owner's personal documents are absent from sources, context
items, citations and counts, and the token composition of an answer is recomputed from
the items the reader may see. Because the answer text itself may quote personal
documents, sharing a session whose answers used any of them needs
`"acknowledge_personal_sources": true` in the `PATCH` (otherwise
`409 personal_sources_require_acknowledgement`); unsharing takes effect at once.
While a session is shared, new answers never use personal documents, the owner's
included (the `melchior` phase event carries `personal_sources_disabled: true`):
personal pins are ignored and personal documents cannot be pinned
(`409 personal_document_in_shared_session`). A session cannot be shared while an answer
is streaming (`409 stream_in_progress`). Changes of a session's provider or model are
audited (`session.model_changed`).

## Running the backend on the host

Start only the database (`docker compose up -d --wait db`), then:

```sh
cd backend
uv sync
uv run alembic upgrade head
uv run uvicorn magi.main:app --reload
```

`DATABASE_URL` in `.env` must point at `localhost`.

## Checks

From `backend/`:

```sh
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest
```

Integration tests need the database and are skipped when it is unreachable.
Set `MAGI_REQUIRE_DB=1` to make them fail instead. They never touch the development
database: they recreate and use a separate `<database>_test` database (for example
`magi_test`) on the same server, derived from `DATABASE_URL`.

## Migrations

```sh
uv run alembic upgrade head
uv run alembic downgrade base
uv run alembic revision -m "describe the change"
```

## Layout

```
compose.yaml          db, migrate, api
env.example           environment template
backend/
  src/magi/           casper, melchior, balthasar, orchestrator
  migrations/         Alembic environment and versions
  tests/
docs/                 plans and mockups
```
