# Backup and restore

```sh
python -m magi.cli backup OUT [--passphrase-file FILE] [--force] [--pg-dump PATH]
python -m magi.cli backup-verify IN [--passphrase-file FILE]
python -m magi.cli restore IN [--passphrase-file FILE] [--force] [--keep-pending] [--pg-restore PATH]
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

**Not in the archive:** `MAGI_SECRET_KEY`, `.env`, any other environment variable,
the downloaded embedding model (fetched again when needed), and what running processes only tell
each other: drafts being typed, who is online, the counters of the rate limits. Without the
`MAGI_SECRET_KEY` of its time (as such or as `MAGI_SECRET_KEY_PREVIOUS`) the secrets stored in a
restored instance cannot be decrypted: provider keys, MFA secrets, the API key of Nik and the
password of the SMTP server. Keep the key in a password manager or secret vault, **separately** from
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
login session and API key is revoked, so everybody must sign in again (and Nik needs a new API key
of its service user), and accounts disabled or deleted since then are back, the deleted ones with
their personal material: disable or delete them again. Backups and restores are recorded in the
audit log.

**A restore that does not finish keeps MAGI from starting.** From before it changes anything until
the last step is done, `restore` keeps the file `restore-in-progress.json` in the data directory
(`MAGI_DATA_DIR`; with Compose the `magi-data` volume, which `restore`, `migrate` and `api` share).
If the command is killed, or its last step fails, the file stays: the migrations, the API and the
other commands stop at start with an error that says what was left (`docker compose logs migrate`).
Run the same `restore` again with `--force`: once it ends, the file and what the first attempt left are gone. A file
that cannot be read counts as present, and `restore` changes nothing when it cannot write it.
On a plain install, run `restore` and the API with the same `MAGI_DATA_DIR`, from the same directory
if it is a relative path: MAGI looks for the file nowhere else.

Stop the application first. `restore` refuses while any other client is connected to the database,
also with `--force`, and names them; `magi` is MAGI itself. It looks again after the load: if one
connected meanwhile, the restore counts as not finished.

```sh
docker compose stop web api
docker compose up -d --wait db
docker compose run --rm --no-deps -v /var/backups/magi:/backups \
  -v /etc/magi/backup.pass:/run/backup.pass:ro api \
  python -m magi.cli restore /backups/magi-2026-12-22.magibak --passphrase-file /run/backup.pass --force
docker compose up -d --wait      # runs `alembic upgrade head` before the API starts
```

What was being done when the archive was made does not go on by itself: see
[What was under way](#what-was-under-way).

On a plain install, run `alembic upgrade head` when the command asks for it (the archive
is older than the code).

With `--force`, a database already migrated **past** the archive's revision is refused
(for example when rolling back an upgrade). Drop and recreate it, then restore without
`--force` into the empty database (add `--force` only if original files are
present, or an earlier restore did not finish):

```sh
docker compose exec db sh -c 'dropdb --force -U "$POSTGRES_USER" "$POSTGRES_DB" && createdb -U "$POSTGRES_USER" "$POSTGRES_DB"'
```

## What was under way

An archive also holds what MAGI was doing when it was made, and MAGI cannot know what happened
after. So before it ends `restore` closes it, and nothing goes on by itself when the API starts:

- **Answers being written** end as interrupted. Who asked can continue one from its steps for
  `MAGI_RUN_PARKED_DAYS`; no tool runs before that.
- **Approvals of changes** are withdrawn: a change that was allowed and not made yet asks again
  when its answer is continued, and nothing stays allowed for a whole session. What an administrator
  marked as safe still does not ask: **check what the answer did after the archive was made before
  continuing it**, or such a change may be made a second time.
- **E-mails not sent yet** are not sent.
- **Password recovery links** not used yet stop working: ask for a new one.
- **Deleted users** whose material was due to be purged, or is within 7 days, are kept 7 days from
  the restore: time to restore them, or to purge them at once.

The command prints how many of each. The audit log has a `backup.restored` event of `system` for
each kind, with the count. Sign-in sessions and API keys are always revoked.

These stay as they were in the archive:

- **Confirmations and questions** that were waiting keep their original time. They can be decided
  once the answer they belong to is continued.
- **Requests to restore a deleted user** wait until their original time, also one that was rejected
  or withdrawn after the archive. A second entitled person still has to approve it.
- **Users deleted after the archive** are back with their personal material: delete them again.
- **What was closed after the archive** is open again: sessions no longer shared, documents made
  personal, operations of Nik switched off. Close them again before letting people in.
- **Nik** needs a new API key of its service user. Runs started by a playbook after the archive are
  not known: the same request, sent again, starts another session.

### Moving an instance to another host

With `--keep-pending`, `restore` leaves all of this as it is, and it
goes on when the API starts, as after a restart. Use it only to move an instance, when all of this is true:

- the API was stopped **before** the backup and has not been started since;
- the old instance will not be started again;
- the archive is restored once.

Otherwise answers call the provider again, a change already made (in Nik, for instance) may be made
a second time without asking, e-mails may go out twice, and a recovery link used since works again
until it expires. Everybody has to sign in again also in this case.

## Restore drill

Run it after setting up backups and then regularly; an untested backup is not a backup.

1. `backup-verify` the latest archive.
2. On another machine (or a copy of the project with its own Compose project name,
   ports and subnet), set the **same** `MAGI_SECRET_KEY` in `.env` and start only the
   database: `docker compose up -d --wait db`.
3. Restore the archive into the empty database (the command above, without `--force`, and never
   with `--keep-pending`). The copy still knows the SMTP server, the providers and Nik, and uses
   them for what happens in it from then on: keep it off their network, or switch them off in it.
4. `docker compose up -d --wait`, then log in (with MFA if enabled), open an imported
   document and download its original, run a search, and check that the providers
   still pass their health test.
5. Remove the drill instance and its volumes: it holds a full copy of the data.
