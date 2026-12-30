# Restarts and upgrades

To upgrade, [back up](backup.md) first, `git pull`, then recreate the containers (or run the
[install script](../get-started/install.md#https) again). The `migrate` service applies the
[migrations](migrations.md) when the stack starts.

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
