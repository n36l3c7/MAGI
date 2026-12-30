# Status page

`GET /api/v1/status` (any signed-in user) returns one verdict (`operational`,
`degraded` or `down`) and the state of the three modules, each with a written label:
Casper (API, database, migrations at the latest revision), Melchior (embedding model
matches the index, indexer running, shared documents waiting or failed) and Balthasar
(enabled providers, from their last recorded health check). `critical` is true when the
database is down, no provider is usable or the embedding model does not match the
index. Holders of `providers.manage` or `settings.manage` also get the details
(versions, queue length, document numbers, one row per provider). The numbers cover
shared documents and the caller's own: another user's personal documents are never
counted. No provider is called to answer; the result is cached for
`MAGI_STATUS_CACHE_SECONDS` (default 5). The details also hold the answers being written
now, the size and free space of the data disk and the uptime of each module over 24 hours,
7 and 30 days. With the details, `instance_id`, `processes` and `live_connections` say
which API process answered, how many are running and how many live streams are open
across them (other processes as of their last heartbeat). The version is also on
`/health`, without signing in.

The health monitor stores every change of state of a module or provider;
`GET /api/v1/status/history?since=&module=&limit=` lists them, newest first, for the same
people who get the details. Uptime is the share of the known time a module was not `down`.
Time nobody was checking (before the first check, after a clean stop, with the checks
switched off) is unknown, not up. A process that dies says nothing: when its heartbeat is
found stale (at a later start, or by another process) a stop is recorded at the time it was
last seen, unless another process was running then. With several processes a change is
stored once, and one of them stopping records nothing.
Changes are kept for `MAGI_STATUS_HISTORY_DAYS` (default 90). `/health` and `/health/ready` stay
unauthenticated and say nothing beyond up/ready.
