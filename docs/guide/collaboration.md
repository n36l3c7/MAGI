# Collaborative sessions

The owner of a session shares it with the whole team and/or with named people, at level
`read` or `write`. Writing in a session someone else owns also needs the
`sessions.collaborate` permission.

- One person writes at a time. The floor is taken by typing and released when the
  message is sent, when the draft is cleared, or after `MAGI_FLOOR_IDLE_SECONDS` of
  inactivity.
- Participants see drafts, phases and the answer live.
- Who joins later sees the session as if present from the start: every message with who
  asked it, the sources they may read, the draft being typed and the running answer with its
  phases, the number of passages, the text so far and when it started. What they may not read stays hidden;
  source labels are not renumbered, so a gap may show.
- A draft is kept only while it is being typed, in memory and in a table that is not part of
  backups, so that the other API processes can show it. It is deleted when it is sent or
  cleared or when the floor passes on, and is never logged or audited.
- Each question searches with the permissions of whoever asks it. An answer built from
  documents a participant cannot read is withheld from that participant, including an
  answer that only builds on an earlier one made from such documents.
- Answers run on the server and continue when the browser is closed. They stop only
  with the stop button; after a restart of the server they go on
  ([Restarts and upgrades](../admin/upgrades.md)).
- The live view ends when the login session expires for inactivity; reload the page
  after signing in again.
- The API can run as several processes on one database (`uvicorn --workers`, or several
  containers behind a proxy, with the same settings and the same `MAGI_DATA_DIR`): they tell
  each other what changed through PostgreSQL `LISTEN`/`NOTIFY`, with ids only, and each one
  reads the data again with the rights of whoever is listening. Each process keeps one
  more database connection open for this; a pooler in transaction mode in between does not
  work. The text of an answer run by another process arrives about once a second.
  A change to the instance settings or to a provider made through one process is told to
  the others the same way; the TLP policy and whether a provider may be used are read from
  the database each time.
  Counted in the database, so for all processes together and across restarts: failed API
  keys per address, the requests and questions of a Nik playbook key, the pause between two
  tests of a provider and the files of a user received at a time. When the database cannot
  be asked, each of them refuses (`429`). A process that dies gives back its places for
  uploads within a minute. The daily reading of Nik's API description and the hourly notices
  are done by one process.
  Still counted by each process: the open live views of a user and the pace of drafts. They
  only protect the memory and the load of the process that holds the streams, and give no
  access to anything, so with N processes a user may hold up to N times as many.

Settings (defaults in `env.example`): `MAGI_FLOOR_IDLE_SECONDS`,
`MAGI_DRAFT_MIN_INTERVAL_MS`, `MAGI_DRAFT_MAX_CHARS` (longer drafts are refused with
`422 draft_too_long`) and `MAGI_LIVE_MAX_STREAMS_PER_USER` (more open live views get
`429 too_many_live_streams`).
