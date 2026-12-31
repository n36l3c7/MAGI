# Restarts and upgrades

To upgrade, [back up](backup.md) first, `git pull`, then recreate the containers (or run the
[install script](../get-started/install.md#https) again). The `migrate` service applies the
[migrations](migrations.md) when the stack starts.

## Upgrading from 0.20.0 or later

**0.20.0 is the oldest version an upgrade is supported from.** The tests upgrade a database filled
by it straight to the current version, without the versions between. Older ones are not covered.

1. [Back up](backup.md), and check the archive with `backup-verify`.
2. Get the new version and rebuild the containers. Keep `.env`, and above all the same
   `MAGI_SECRET_KEY`: without it the stored keys and authenticators cannot be read. No variable of
   0.20.0 was renamed or removed; the new ones have defaults.

   ```sh
   git pull
   docker compose up -d --build
   ```

3. The `migrate` service applies the migrations before the API starts. If it fails the API does not
   start: `docker compose logs migrate` says why.

Accounts, passwords, MFA, sessions, documents and settings stay, nothing is indexed again, and
nobody is signed out. An answer being written by a version before 0.28.0 is closed as interrupted.
What was added since stays off until somebody sets it up (Nik, e-mail, autonomy of a session); the
model may use the built-in [tools](../guide/tools.md) from the start.

Breaking changes since 0.20.0, up to 0.30.0, all of [0.29.0](../changelog.md#0290-2026-12-30):

- restoring a deleted user takes two people, and no password from who asks: the temporary one is
  shown to the approver only (see [Deleting a user](governance.md#deleting-a-user));
- creating or taking over an account that manages users asks for your password or MFA code;
- the reasoning of a session is a level, `off`, `low`, `medium` or `high`, no more a flag. Sessions
  that had it on are at `high`. API clients that send `true` or `false` have to change.

[Migrations](migrations.md) tells what each version changes for operators, with the permissions
that custom roles do not get by themselves.

**Going back** means the old version with the backup made before the upgrade: see
[Restore](backup.md#restore). `alembic downgrade` is not a way back for an instance in use: it drops
what the newer tables hold, and is refused where that would lose or disclose something (the cases
are in [Migrations](migrations.md)).

## Upgrading to 1.0.0

Back up first, then upgrade as usual. Three things to know:

- **API clients** must read the 1.0.0 entries of the [changelog](../changelog.md): several
  routes changed method, path or answer shape for the last time before the API was frozen. The
  web application is updated with them.
- **Nik integration**: open the integration page and refresh the operations once. Operations
  whose definition was never compared in full go back to review; until the refresh, calls ask
  for confirmation even where they did not before.
- **Nik itself** needs no new version: the routes it calls did not change.

## Answers that survive a restart

An answer being written survives a restart of the API: each step is saved when it ends, with
what the next one needs. The answer goes on from its last finished step and says that it was
resumed.

- **When.** After a clean stop, within seconds of the next start, or in another API process that
  is still running. After a crash, once the process has not been heard of for
  `MAGI_CHAT_STREAM_STALE_SECONDS` (default 120). The answer of a process that is alive is never
  touched, however long its model is silent.
- **The step that was cut off** is made again, and shown as interrupted. A tool that only reads
  is called again. A write whose end is not known is never repeated by itself: the model is told,
  and the same operation asks a person again, even for a tool marked as safe.
- **Confirmations and questions** keep waiting until the same time. A decision given while MAGI
  was down counts. A write a person allowed before the interruption asks again when its time has
  passed, or when that person could not allow it any more.
- **Checked again**, as of now: the access and permissions of who asked, that the provider is
  enabled and configured (before each step of every answer, too), collections, the TLP policy.
  All of it before any tool that was left to run. If a document already used by a finished step
  may no longer go to the provider, the answer ends there and nothing more is sent.
- **Limits** carry over: steps, tokens and time already used count. The tokens of the step that was
  cut off are not known: an estimate counts for the limits and the budget, and is shown in the usage
  as `interrupted`.
- **Stop** holds across a crash: the request is recorded, nothing more of the answer is made, and it
  is closed as stopped once its process is known to be gone.
- **How often.** By itself `MAGI_RUN_AUTO_RESUME_MAX` times for each answer (default 1, `0` turns
  it off). After that it ends as interrupted, and who asked can press Continue to resume it from
  its steps. For anybody else Continue asks the question again, with their own rights. An
  interrupted answer can be continued from its steps for `MAGI_RUN_PARKED_DAYS` (default 7); then
  what was kept for it is erased, and Continue asks the question again.
- **Stopping.** The API gives open requests 10 seconds (`--timeout-graceful-shutdown` in the
  Dockerfile), then running answers 10 more; `stop_grace_period` in `compose.yaml` is 30 seconds.
  Killed sooner, it counts as a crash. Keep the three in step if you change one.

Two limits to know:

- a document that may no longer be used after the downtime (deleted, made personal, forbidden for the
  provider) ends an answer that already used it: it is not dropped from the context to go on without
  it;
- an answer whose saved context was erased meanwhile, with an attachment removed from the session or
  the material of a deleted user, cannot be resumed.

The audit log records `answer.interrupted` and `answer.resumed`, with the id of the answer.
