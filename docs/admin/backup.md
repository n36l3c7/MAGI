# Backup and restore

```sh
python -m magi.cli backup OUT [--passphrase-file FILE] [--force] [--pg-dump PATH]
python -m magi.cli backup-verify IN [--passphrase-file FILE]
python -m magi.cli restore IN [--passphrase-file FILE] [--force] [--pg-restore PATH]
```

`backup` and `restore` need the PostgreSQL client programs `pg_dump` and `pg_restore`,
of the server's major version (17) or newer. The backend image includes them.

**In the archive:** a custom-format dump of the database, the original uploaded files,
attachments included (`<MAGI_DATA_DIR>/originals`) and a manifest with the size and SHA-256 of each. It holds
every document, personal ones included, and the password hashes: protect it like the
database itself. While a backup runs no original file is removed, so every file the dump
refers to is in it. A file that no document or sent attachment uses (one still waiting to be
removed after a deletion, or uploaded and not sent yet) is left out; a restore drops the rows of
the latter. The personal material of deleted users that is still kept is in the archive like
any other: restoring it brings the deletion back with its date, and what is due is purged.
The archive itself still holds those rows, with the name and the extracted text of files
uploaded and not sent yet: `pg_dump` cannot leave out part of a table. Keep archives encrypted
(`--passphrase-file`).

**Not in the archive:** `MAGI_SECRET_KEY`, `.env`, any other environment variable, and
the downloaded embedding model (fetched again when needed). Without the same
`MAGI_SECRET_KEY` (or with it as `MAGI_SECRET_KEY_PREVIOUS`) the stored provider keys and MFA secrets of a restored instance cannot
be decrypted. Keep the key in a password manager or secret vault, **separately** from
the archives, and keep the passphrase there too: a lost passphrase cannot be recovered.

With `--passphrase-file` (a file holding the passphrase; a final line break is ignored)
the whole archive is encrypted with AES-256-GCM, with a key derived by scrypt. Without
it the archive is a plain tar. `OUT` is never overwritten without `--force`. The
passphrase must be at least 12 characters.

**Restore only archives you trust:** a plain archive is not authenticated and its SQL
runs with the database user's rights. Encrypt anything that leaves the host.

Keep archives and the passphrase file outside the project directory, in separate places.

## Plain install

From `backend/`:

```sh
uv run python -m magi.cli backup /var/backups/magi/magi-$(date +%F).magibak --passphrase-file /etc/magi/backup.pass
uv run python -m magi.cli backup-verify /var/backups/magi/magi-2026-12-22.magibak --passphrase-file /etc/magi/backup.pass
```

The dump is first written unencrypted to the system temporary directory (`TMPDIR`) and
removed when the command ends.

## Docker Compose

Mount a host directory for the archives and, separately and read-only, the passphrase
file; both must be accessible to user id 1000, the user of the image:

```sh
sudo install -d -o 1000 -m 700 /var/backups/magi
sudo chown 1000 /etc/magi/backup.pass && sudo chmod 400 /etc/magi/backup.pass
docker compose run --rm --no-deps -v /var/backups/magi:/backups \
  -v /etc/magi/backup.pass:/run/backup.pass:ro api \
  python -m magi.cli backup /backups/magi-$(date +%F).magibak --passphrase-file /run/backup.pass
```

Rebuild the image once after upgrading (`docker compose build`). For real protection,
copy the archives to another machine, without the passphrase.

A nightly host cron line (`%` must be escaped in crontab):

```
30 2 * * * cd /srv/magi && docker compose run --rm -T --no-deps -v /var/backups/magi:/backups -v /etc/magi/backup.pass:/run/backup.pass:ro api python -m magi.cli backup /backups/magi-$(date +\%F).magibak --passphrase-file /run/backup.pass >> /var/log/magi-backup.log 2>&1
```

Old archives are not removed: add your own retention.

## Restore

`restore` checks the whole archive before changing anything, puts the original files in
place and then restores the database in one transaction; if that fails, the previous
files are put back. It refuses a non-empty database or originals directory unless
`--force`, and an archive made by a newer version of MAGI.

Accounts, passwords, roles and MFA return to their state at the archive date: every
login session and API key is revoked, so everybody must sign in again, and accounts
disabled since then must be disabled again. Backups and restores are recorded in the
audit log. If a restore is killed midway it leaves `restore-in-progress.json` in the
data directory; the next run explains what to check before deleting it.

Stop the application first:

```sh
docker compose stop web api
docker compose up -d --wait db
docker compose run --rm --no-deps -v /var/backups/magi:/backups \
  -v /etc/magi/backup.pass:/run/backup.pass:ro api \
  python -m magi.cli restore /backups/magi-2026-12-22.magibak --passphrase-file /run/backup.pass --force
docker compose up -d --wait      # runs `alembic upgrade head` before the API starts
```

On a plain install, run `alembic upgrade head` when the command asks for it (the archive
is older than the code).

With `--force`, a database already migrated **past** the archive's revision is refused
(for example when rolling back an upgrade). Drop and recreate it, then restore without
`--force` into the empty database (add `--force` only if original files are present):

```sh
docker compose exec db sh -c 'dropdb --force -U "$POSTGRES_USER" "$POSTGRES_DB" && createdb -U "$POSTGRES_USER" "$POSTGRES_DB"'
```

## Restore drill

Run it after setting up backups and then regularly; an untested backup is not a backup.

1. `backup-verify` the latest archive.
2. On another machine (or a copy of the project with its own Compose project name,
   ports and subnet), set the **same** `MAGI_SECRET_KEY` in `.env` and start only the
   database: `docker compose up -d --wait db`.
3. Restore the archive into the empty database (the command above, without `--force`).
4. `docker compose up -d --wait`, then log in (with MFA if enabled), open an imported
   document and download its original, run a search, and check that the providers
   still pass their health test.
5. Remove the drill instance and its volumes: it holds a full copy of the data.
