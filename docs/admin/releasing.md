# Releasing

Every release is a wave of work with its own version.

## Checklist

- [ ] Create a branch for the wave.
- [ ] Run the backend checks from `backend/`:

    ```sh
    uv run ruff check .
    uv run ruff format --check .
    uv run mypy
    uv run pytest
    ```

- [ ] Run the web application checks from `frontend/`:
      `npm run lint`, `npm run typecheck`, `npm run test`, `npm run build`.
- [ ] Bump the version in `backend/pyproject.toml`, `backend/uv.lock`, `frontend/package.json`
      and `frontend/package-lock.json`.
- [ ] Add the section of the version to `CHANGELOG.md`, breaking changes in bold.
- [ ] Open a pull request and wait for a green CI.
- [ ] Rebase-merge the pull request.
- [ ] Tag the merge commit on `main` as `vX.Y.Z` and push the tag.
- [ ] The documentation site deploys by itself when `main` moves.

## Upgrade notes

The `migrate` service runs the database migrations when the stack starts.
[Back up](backup.md) before upgrading, and write in [Migrations](migrations.md) whatever an
operator has to know.
