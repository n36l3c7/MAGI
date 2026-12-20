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
