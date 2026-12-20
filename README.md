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
