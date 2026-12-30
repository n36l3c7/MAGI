# Migrations

```sh
uv run alembic upgrade head
uv run alembic downgrade base
uv run alembic revision -m "describe the change"
```

Upgrading to 0.13.0 (migration 0012) rewrites every row of the messages table to index
it for search: run it at a quiet moment.

Upgrading to 0.14.0 (migration 0013) classifies every provider for the TLP policy and
fails closed: only an OpenAI-compatible provider whose base URL (stored, else
`OLLAMA_BASE_URL` for `local`) points at a local host (loopback, a private or
link-local address, `localhost`, a single-label name such as a Compose service, or
`host.docker.internal` and its equivalents) becomes `local`; every other provider is
`external`. **Review the provider localities after upgrading** (Models page or
`PATCH /api/v1/providers/{id}`): a provider left
`external` no longer reads RED, AMBER+STRICT or AMBER documents under the default
policy. It also fills the usage ledger from the answers already saved.

Upgrading to 0.15.0 (migration 0014) adds personal API keys and the `api_keys.use`
permission. The migration grants it to the default roles (`reader`, `editor`, `admin`)
and to every role that holds `users.manage`, so that those roles can still manage the
users who have it. Grant it to other custom roles if their members need API keys.

Upgrading to 0.16.0 (migration 0015) changes two things API clients may notice. Import
responses return `warnings` as objects (`{code, params, message}`) instead of plain
strings. A `TLP:` marking written in the text of an imported file is now read even when
no `tlp` is sent: it can raise the classification but never lower it below the default
(amber), and the strictest marking anywhere in the file wins.

Upgrading to 0.17.0 (migration 0016) adds answer evaluation with a judge model,
optional re-ranking, suggested follow-ups (all off until configured) and a rolling
summary of older turns in long sessions. The summary is on by default and costs one
extra call to the session's model when a session outgrows its history budget; switch
it off with `history_summary_enabled` in the instance settings if that is not wanted.

Migration 0016 adds judged evaluation, session summaries, suggested questions and the purpose
of each usage row (every earlier row is an `answer`). Sessions longer than the history budget
now make one more model call from time to time, for the summary
(`MAGI_HISTORY_SUMMARY_ENABLED=false` avoids it); re-ranking, suggestions and
the judge stay off until an administrator turns them on.

Upgrading to 0.19.0 (migrations 0018, 0019 and 0020) changes what operators and members
see in several places:

- **User deletion.** The new permission `users.delete` is granted to the administrator
  role only, and a role that holds it must also hold `users.manage`. Deleting a user removes
  their personal documents and private sessions for good; see [Deleting a user](governance.md#deleting-a-user).
- **Names reach the provider.** Every question in the prompt is labelled with the display
  name of the person who asked it (`PROMPT_VERSION` 6).
- **Drafts.** The draft being typed in a collaborative session is kept in an `UNLOGGED`
  table that several API processes share: short-lived, never part of backups.
- **Notifications.** Members now hear of sessions opened to the whole team unless they
  switched `session.team_shared` or `session.invited` off.
- **Imports.** A `TLP:` marking counts only when it stands on its own; a TLP level named
  inside a sentence gives the warning `tlp_mention_found` instead of raising the document.
- **Secret key.** `MAGI_SECRET_KEY_PREVIOUS` and the `rotate-secret-key` command allow changing the
  secret key without losing stored provider keys; see [Changing the secret key](security.md#changing-the-secret-key).
- **Database log.** The Compose database runs with `log_error_verbosity=terse`; recreate
  the `db` container to apply it.

Migration 0018 adds the deletion of users and the tables that several API processes share.
Migration 0019 adds the progress of evaluation runs and the live connections of each API
process. Migration 0020 adds the list of files still to be removed after a deletion and what
a shared session needs to pass to another owner. Let the API run once before downgrading
it: files still waiting would stay on the disk. `alembic downgrade 0019` is refused while a
session that outlived its deleted owner exists (passed on or archived): the older version
would show answers that are withheld now. Delete those sessions first.

Upgrading to 0.20.0 (migrations 0021 to 0024) changes what operators and members
see in several places:

- **Attachments.** Files and images can be attached to a question. They belong to the
  session, never enter the knowledge base or the search, and their TLP is checked against
  the provider before sending; see [Attachments](../guide/sessions.md#attachments). New settings: `max_attachment_mb`
  (default 400), `max_unsent_attachment_gb` (default 10 per user, 0 for no limit) and
  `MAGI_UNSENT_ATTACHMENT_HOURS` (default 24, after which a file never sent is removed).
- **Disk and backups.** Attachments are stored with the originals; plan the disk for them.
  Backups hold the files of sent questions and of documents, not the ones still unsent.
- **More than one answer.** An answer can be written again, the last question edited and a
  second model asked for comparison; one answer of a turn is the active one.
- **Prompt.** Answer language, personal instructions and attached files are part of the
  prompt (`PROMPT_VERSION` 8). Personal instructions reach the provider with every
  question of their author.
- **Reasoning.** A session can set a reasoning level for a model that has it. Reasoning tokens
  count as output, so answers cost more, and `MAGI_CHAT_MAX_TOKENS` bounds reasoning and
  answer together.
- **Models added by hand.** An administrator can add a model the provider does not list and
  override what a model is said to accept (images, reasoning).
- **Imports.** The 2048 MB limit of text extraction now applies to document imports too.

Migration 0021 adds attachments and the variants of a turn; every message so far is the only
variant of its turn. A reverse proxy of your own must let bodies of `MAGI_MAX_ATTACHMENT_MB` through on
`/api/v1/sessions/*/attachments`; the nginx of the web container already does. `alembic downgrade 0020` is refused
while an answer built from an attachment exists: nothing would keep it from a provider the
TLP of the file does not allow. Delete those sessions first. Variants that are not active
are deleted by it.

Migration 0022 adds models added by hand and capability overrides, answer language and
personal instructions, reasoning, and session labels and pins. `alembic downgrade 0021`
drops them; answers marked `attachments` become `none`.

Migration 0023 adds the marking found in an attachment, its removal after it was sent, what
became of each file, and who had an answer written again. `alembic downgrade 0022` is refused
while a removed attachment, or an answer that somebody else than the asker had written, exists.
Migration 0024 lets the usage ledger hold the calls that verify a model; a downgrade counts them
as answers.

Upgrading to 0.21.0 (migrations 0025 to 0026) changes what operators and members
see in several places:

- **Folders.** Collections can hold nested folders, handled like a file explorer in
  Resources; see [Folders](../guide/knowledge-base.md#folders). Every existing document is at the top of its collection.
- **Deleted users.** Their personal material is now kept for `MAGI_DELETED_USER_DAYS`
  (default 30, `0` to purge with the deletion as before). Holders of `users.manage` can list
  it (titles, sizes and dates, never a content), restore the account or purge it early; see
  "Deleting a user". Users deleted before the upgrade have nothing left to restore. Plan the
  disk for files that now stay a month longer.
- **Ownership.** A shared session of a deleted owner passes by itself to the longest-standing
  participant who may write, and an answer being written at that moment is shown.
- **Images.** Images can be imported and attachments that are images saved as documents, with
  their text read by OCR.
- **Install scripts.** `deploy/install.sh` and `deploy/install.ps1` set up the stack with
  HTTPS; see [Install](../get-started/install.md).
- **Backups.** They hold the database and the original files of documents and sent
  attachments, the material still kept of deleted users included. An archive made before a
  purge still holds what was purged: apply your retention to old archives too.

Migration 0025 adds folders. `alembic downgrade 0024` drops them; the documents stay in their
collections. Migration 0026 adds the record of pending deletions. `alembic downgrade 0025` is
refused while the material of a deleted user is still kept, because the older version would
delete it and could not give the account back: restore those users or purge them first.

Upgrading to 0.22.0 (migration 0027) changes what operators and members see in several places:

- **Tools.** The model can search again, read documents, look up indicators, ask a question and
  record a verdict while it answers; see [Tools and steps](../guide/tools.md). An answer may now take several calls
  to the provider, up to `MAGI_TOOL_STEPS_MANUAL` (default 5) in ordinary sessions: check the
  budgets. Usage and cost of an answer are the sum of its steps. `MAGI_TOOL_STEPS_MANUAL` and the
  other limits are in `env.example` and in the settings; a tool can be switched off for everybody.
- **Permissions.** `sessions.autonomy` and `sessions.tools.approve` are new and given to the
  default `editor` and `admin` roles. Custom roles do not get them: add them where needed. API
  keys never carry them.
- **Prompt.** Questions are sent with a new prompt (`PROMPT_VERSION` 9): results of tools are
  marked as reference material, like documents.
- **API.** The stream of an answer has new events and may stay open while it waits for a person;
  clients must ignore events they do not know.

Migration 0027 adds the steps and calls of the answers, the settings of the tools, approvals and
verdicts. `alembic downgrade 0026` drops them: the answers stay, but without the restrictions
that came from the results of tools and not from documents.

Migration 0032 adds what answers need to survive a restart. Answers running during that upgrade
are closed as interrupted, as before; Continue asks their question again. `alembic downgrade
0031` drops it: interrupted answers can no longer be resumed.

Upgrading to 0.24.0 changes no data. With a Nik that has them, the two operations that ask the
systems Nik is connected to are shown to the model from the start once an administrator
switches them on (refresh the operations first); they are off until then.

Upgrading to 0.23.0 (migrations 0028 and 0029) adds the integration with Nik; until an administrator sets
it up nothing changes and nothing is sent anywhere. See "Nik integration".

- **Permissions.** `integrations.manage`, `integrations.nik.use`, `integrations.nik.write`,
  `integrations.nik.sessions` and `integrations.nik.sessions.follow` are new. Every role that
  holds `users.manage` gets all five, the default `editor` gets `integrations.nik.use`, the
  default `reader` none. Other custom roles do not get them: add them where needed.
- **Setting.** `MAGI_PUBLIC_URL` is the address in the links given to Nik; without it none is
  given.
- **Notifications.** Members of a session a playbook started are told when it waits for a
  confirmation or an answer, and when it ends.
- **Secret key.** `rotate-secret-key` encrypts the API key of Nik again too.

`alembic downgrade 0028` drops the addresses recorded with the calls to Nik and the marks "to be
reviewed" (those operations stay off), and a question answered by a playbook becomes one answered
without a name. `alembic downgrade 0027` drops the integration, its key and the link between sessions and
incidents; the sessions stay.
