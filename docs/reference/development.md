# Development

## Running the backend on the host

Start only the database (`docker compose up -d --wait db`), then:

```sh
cd backend
uv sync
uv run alembic upgrade head
uv run uvicorn magi.main:app --reload
```

`DATABASE_URL` in `.env` must point at `localhost`.

## Web application

For development, run the API on the host and start the dev server, which proxies
`/api` to `http://127.0.0.1:8000`:

```sh
cd frontend
npm ci
npm run dev
```

Checks: `npm run lint`, `npm run typecheck`, `npm run test`, `npm run build`.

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

## API contract

The API is frozen: `tests/test_api_contract.py` compares the OpenAPI document with
`backend/tests/data/openapi.snapshot.json`, pins the events of the streams, and checks the
error codes and the "Key" column of the [API reference](../api.md) against the code. It needs
no database. After a compatible change, rewrite the snapshot and review its diff:

```sh
MAGI_UPDATE_SNAPSHOT=1 uv run pytest tests/test_api_contract.py
```

A failure that says "breaking change" is not to be accepted this way: such a change goes
under a new prefix.
