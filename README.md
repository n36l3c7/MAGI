# MAGI

MAGI is a knowledge and LLM engine for a cybersecurity team. It stores manuals,
runbooks, incident reports and research, retrieves the relevant material for each
question and hands it to the model chosen for the session. It has three modules,
Casper (HTTP interface), Melchior (knowledge and search) and Balthasar (model
providers), plus an orchestrator that runs the request pipeline.

## Install

You need git and Docker or Podman (with Compose).

```sh
git clone <repository-url> magi && cd magi
./init.sh                              # Windows: .\init.ps1
podman compose up -d --build           # or: docker compose up -d --build
```

Then open <http://localhost:8080> on the same machine. The first visit asks you to create
the first administrator, which is possible only while MAGI has no user. Until that account
exists, whoever reaches the address first becomes the administrator: create it before you
expose MAGI to a network. The page creates the account only when MAGI is opened as
`localhost`, by IP address or under the host of `MAGI_PUBLIC_URL`; under any other name, set
that variable or use the [command line](#first-administrator).

`init.sh` and `init.ps1` start nothing: they create `.env` with random secrets and never
change an existing one. If PowerShell refuses to run scripts, use
`powershell -ExecutionPolicy Bypass -File init.ps1`. With Podman, use Docker's Compose plugin
as the provider of `podman compose`, or podman-compose 1.6 or newer (older versions misread
`compose.yaml`); on Windows and macOS start the Podman machine first.

This serves plain HTTP on the loopback address only. To open MAGI from other machines, use
HTTPS as below.

### HTTPS

One command sets up MAGI with HTTPS:

```sh
bash deploy/install.sh                                               # Linux
powershell -ExecutionPolicy Bypass -File deploy\install.ps1         # Windows
```

The script creates `.env` as `init.sh` does (an existing one is kept), generates a
self-signed certificate in `deploy/certs/`, builds and starts the stack, and prints the
address (`https://<host>:8443`). While MAGI has no user it offers to create the administrator
before the web application is started; declined, or with `--yes`, it starts it anyway and warns
with the command to run.
Options: `--engine docker|podman`, `--host NAME`, `--https-port`, `--http-port`,
`--no-start`, `--yes`, `--help`. Running it again only rebuilds what changed and restarts.

- **Exposure:** HTTPS and the HTTP port (8080, redirect only) listen on all interfaces.
  Set `MAGI_WEB_BIND=127.0.0.1` in `.env` to keep them local. The API and the database
  stay on loopback.
- **Manual commands:** name both files when you recreate containers, otherwise the web
  container goes back to plain HTTP:
  `docker compose -f compose.yaml -f deploy/compose.tls.yml up -d`.
- **Certificate:** replace `deploy/certs/magi.crt` (full chain) and `magi.key` (no
  passphrase) with your own and run the script again. The files must be readable by the
  container (mode 644 inside the private `deploy/certs/` directory; the script sets it).
- **Podman:** rootless Podman cannot publish ports below 1024, hence 8443. On Windows and
  macOS start the Podman machine first.
- **Upgrade:** make a [backup](#operations-backup-and-restore), `git pull`, run the script
  again.
- **Own reverse proxy:** it can reach port 8080 over plain HTTP when it is listed in
  `MAGI_WEB_TRUSTED_PROXIES` and sends `X-Forwarded-Proto: https`
  (see [Behind a reverse proxy](#behind-a-reverse-proxy)).

## Prerequisites

- Docker with Compose
- Python 3.13 and [uv](https://docs.astral.sh/uv/) (only for running on the host)

## Setup

```sh
./init.sh                # creates .env with random secrets (Windows: .\init.ps1)
docker compose up -d --wait
```

`MAGI_SECRET_KEY` is mandatory: at least 32 characters, never the placeholder.
The API, the migrations and the command line refuse to start without a valid one.
Generate it with:

```sh
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

It encrypts the provider keys and the MFA secrets in the database. To change it later,
follow [Changing the secret key](#changing-the-secret-key).

`MAGI_ENVIRONMENT` defaults to `production`, where session cookies are marked
`Secure` (HTTPS only). Set it to `development` only for local work over plain HTTP.

The API listens on `http://localhost:8000` (`/health`, `/health/ready`).
PostgreSQL is published on port 5432. Both ports can be changed in `.env`. Its server log runs
with `log_error_verbosity=terse`, so that a failing statement does not leave the values of the
row there; set the same on a PostgreSQL server of your own.

## First administrator

Nobody can self-register. While MAGI has no user, the web application asks the first visitor
to create the administrator. The administrator then creates the other accounts.

The command line does the same, and remains the way to add an administrator when the web page
is not an option (it prompts for the password, or reads `MAGI_ADMIN_PASSWORD`):

```sh
docker compose exec api python -m magi.cli create-admin --username admin   # or: podman compose
```

With the backend running on the host, use `uv run python -m magi.cli ...` from `backend/`, as
in the commands below.

Two more commands help when nobody with the right permissions can log in. Both are
recorded in the audit log with the actor `cli`:

```sh
# Clear the failed-login counter and the 15-minute lockout
uv run python -m magi.cli unlock --username alice

# Set a temporary password (prompted, or MAGI_ADMIN_PASSWORD); the user must change
# it at next login and all of the user's sessions are signed out
uv run python -m magi.cli reset-password --username alice
```

### Deleting a user

`DELETE /api/v1/users/{id}` (permission `users.delete`, administrators only, never with an
API key; a role with `users.delete` must also hold `users.manage`, else
`422 delete_requires_manage`) deletes an account for good. It asks who is deleting for a code of their
authenticator app when MFA applies to them, for their password otherwise. Nobody can
delete themselves, the last account able to manage users and roles, or somebody who holds
permissions they lack.

- **Gone at once:** password, MFA, login sessions, API keys, places in other people's
  sessions with the feedback and the unsent attachments left there, drafts and pending
  requests to share a document. The name no longer shows anywhere in the application.
- **Kept for `MAGI_DELETED_USER_DAYS` (30), then purged for good:** personal documents
  (their files and the ones in the trash included), private notes, private sessions with
  their attachments, personal templates, personal instructions, session labels and pins,
  notifications and preferences. Nobody can read any of it: it never shows in search,
  lists, citations, counts, suggestions or exports. With `0` it goes with the deletion.
- **Kept, as written by "Deleted user":** shared documents, shared sessions, shared
  templates, comments on shared documents, questions asked in other people's sessions
  (with their attachments). The
  audit log and the usage ledger keep the id; audit events recorded before the deletion
  keep the username they were written with, because the log cannot be changed.
- When an answer that stays was built on a personal document, that document leaves an empty
  row behind (no title, text or file) that nobody can open: it keeps the answer withheld
  from whoever it was withheld from.
- **Shared sessions** pass to the named participant with write access who has been in them
  longest, by itself: they are notified, and the session says when it happened
  (`owner_transferred_at`). Nobody reads more than before because of it: the new owner keeps
  reading the earlier answers as the participant they were. Answers built on **personal
  documents of the deleted owner** are withheld from everybody from then on, the new owner
  included, whatever the deleted owner had accepted when sharing. The new owner's own
  personal documents are disclosed only after they accept it themselves. An answer that was
  being written at that moment is shown to the session like any other (its sources and saved
  prompt stay hidden from whoever may not read them). With no such participant (only readers, or shared with the team alone) the session is
  archived: its readers keep it (without the answers built on the deleted owner's personal
  documents), and a holder of `users.delete` may delete it
  (`DELETE /api/v1/sessions/{id}`), which gives no right to read it. It is deleted when its
  last reader is.
- The name is also removed from the saved prompts, and the summaries of the sessions where
  the user asked are made again without it. It stays in the audit events mentioned above,
  and wherever somebody, or a model, wrote it in a text.
- A running answer of the user is stopped first. If somebody reactivates the account before
  the rest is deleted, nothing more is (`409 account_reactivated`).
- Files are removed from the disk after the deletion. One that cannot be removed, or that a
  running backup needs, is tried again at start-up and every hour. The same sweep clears
  whatever of a deleted user a request under way may have left.

`GET /api/v1/users/{id}/deletion-preview` says beforehand what stays and which logins and
keys end, and for how many days the rest is kept (`retention_days`). How many personal
documents, private sessions or notes there are is **not** shown there.

While the material is kept, a holder of `users.manage` (never with an API key) can:

- list the pending deletions (`GET /api/v1/users/deletions`) and what each one holds
  (`GET /api/v1/users/deletions/{id}/items`: kind, title, size and dates, never a content
  or a download; every look is audited);
- **ask to restore** the account (`POST /api/v1/users/deletions/{id}/restore`), with another
  username if the old one was taken. **Another person** approves or rejects within 72 hours,
  both confirming who they are; who asked can withdraw. The second factor, API keys, logins,
  places in other people's sessions and sessions that passed to somebody else do not come
  back; a shared session nobody took over comes back archived;
- **purge** it at once (`DELETE /api/v1/users/deletions/{id}`), confirming who they are as
  for a deletion.

A restore takes two people because it ends with a password to somebody else's private
sessions, notes and documents. The server generates that temporary password at the approval
and shows it once, to the approver only: who asks never sees it, and who approves cannot start
the restore. The user must change it at the first login. Rights are read again at the approval:
if who asked was deactivated, deleted or lost a permission, the request is void. A purge gives
nobody access to anything, so one person is enough.

With a single administrator nobody can approve, and MAGI does not make an exception by itself:
create a second one, or switch `MAGI_USER_RESTORE_SECOND_APPROVER` off (default on; also under
Status, Settings). Switched off, one person restores at once and receives the password.
Changing it in the application needs every permission and a confirmation of identity, is
audited, and is notified to everybody else who holds `users.manage`.

The rule protects against a single stolen session and a single mistake, not against a
determined manager acting under two names. Anybody who holds `users.manage` and every
permission of the role involved, not only a full administrator, can create a second account or
take one over, and approve with it. Every way to that takes a proof of identity (one's
password, or a code where MFA applies) and is audited: creating a role with `users.manage` or
adding it to one; creating a user with such a role or giving it to somebody; and, for somebody
who has it, reactivating the account, changing its e-mail address, resetting its password or
its MFA. Whoever approves knows the password until the user changes
it, and whoever runs the host sets the environment.

Asking, deciding and purging also need every permission of the deleted account's role
(`403 insufficient_privilege`). Deactivating (`is_active: false`) remains the simple
reversible choice.

### Changing the secret key

1. Put the current key in `MAGI_SECRET_KEY_PREVIOUS` and a new one in `MAGI_SECRET_KEY`, and
   restart the API (every process). Secrets are read with either key and written with the
   new one.
2. Encrypt what is stored again. It is one transaction: if a secret cannot be read with
   either key, the command names it and nothing is changed.

   ```sh
   uv run python -m magi.cli rotate-secret-key
   # with Docker Compose:
   docker compose run --rm --no-deps api python -m magi.cli rotate-secret-key
   ```

   It prints how many provider keys and authenticators were encrypted again, and is
   recorded in the audit log.
3. Empty `MAGI_SECRET_KEY_PREVIOUS` and restart. Keep the old key as long as you keep
   backups made with it: a restored archive needs the key of its time (set it as
   `MAGI_SECRET_KEY_PREVIOUS` and run the command again).

Nobody is signed out: login sessions, API keys and recovery codes do not depend on the key.

## API

The HTTP API lives under `/api/v1`. Its conventions, every route with the permission it
needs, and what stays stable are in [docs/api.md](docs/api.md). Interactive documentation
is served at `/docs` (OpenAPI schema at `/openapi.json`).

## Personal API keys

A personal API key lets a script or a tool call the API as you. Keys are managed in the
web application (user menu, **Chiavi API**) or under `/api/v1/api-keys`, with a login
session. Creating a key needs the `api_keys.use` permission (held by the predefined
roles); listing and revoking your own keys does not. Send the key in
the `Authorization` header; the value below is a placeholder:

```sh
curl -H "Authorization: Bearer magi_<id>_<secret>" http://127.0.0.1:8000/api/v1/sessions
```

The whole key is shown once, when it is created; only a hash of the secret is stored.
`magi_<id>` stays visible and identifies the key in the list and in the audit log.

**What a key can do.** The scopes of a key are fixed when it is created: the ones you
choose, or all the permissions you hold then that a key may carry. A permission you gain
later is never added to an existing key. A request made with a key has those scopes,
narrowed to what its owner still holds at that moment. It never carries `users.manage`, `users.delete`,
`roles.manage`, `providers.manage`,
`settings.manage`, `collections.manage` or `audit.read`.

**What a key cannot call**, whatever its scopes (`403 not_allowed_with_api_key`):
everything under `/auth` (login, passwords, MFA), `/api-keys`, another user's keys,
password reset, MFA reset and deletion under `/users`, and the draft and floor of a collaborative
session. Asking questions and reading the live stream of a session are allowed.

**Lifetime.**

- Every key expires: you choose the days, up to `api_key_max_days`
  (`MAGI_API_KEY_MAX_DAYS`, default 90, also editable in the web app). The owner is
  notified before a key expires.
- A user can have at most 10 active keys.
- Creating a key asks you to confirm who you are: a fresh code of the authenticator app
  when MFA applies to you (enabled, or required for your role; recovery codes are not
  accepted), your current password otherwise. Repeated wrong attempts lock the account.
- The owner can revoke a key, and so can an administrator with `users.manage` who holds
  every permission of the owner's role (otherwise `403 insufficient_privilege`).
  Revocation is immediate.
- **Changing or resetting the password, resetting MFA and deactivating the account revoke
  all of the user's keys permanently:** they have to be created again.
- A key stops working while the owner's role lacks `api_keys.use`. It is also refused
  while the owner has a password to change or MFA to enrol.

**Failed attempts.** After 20 failed attempts in a minute from one address, further
failing key authentications from that address answer `429 too_many_requests` with
`Retry-After`; requests with a valid key are not affected. The count is kept in the
database, for all API processes together. Behind a reverse proxy set the trusted proxies
(see [Behind a reverse proxy](#behind-a-reverse-proxy); `MAGI_TRUSTED_PROXIES` for a proxy
that reaches the API directly), otherwise all clients share the proxy's address and one
limit.

## Web application

`docker compose up` also starts the web application at <http://127.0.0.1:8080>
(`MAGI_WEB_BIND` and `MAGI_WEB_PORT` change the address). It is a single-page
application served by nginx, which forwards `/api` and `/health` to the API
container, so the browser talks to one origin only.

- Sign in with a local account. A temporary password must be changed at first
  sign-in, and MFA enrolment is requested when the administrator requires it.
- **Sessioni**: chat with the chosen model. While an answer arrives the three
  phases (Melchior, AT Field, Balthasar) are shown; each answer lists the sources
  it cites and the exact context that was sent.
- **Risorse**: collections, document table, search, Markdown editor, versions
  with comparison, entities, import of PDF and text files, trash.
- **Entità**: every indicator found in the documents (IP addresses, domains, hashes,
  CVE, ASN, MITRE techniques, URLs, email addresses, file names) has a page with the
  documents that hold it, the indicators it appears with and the sessions that cited
  those documents. A document page lists the documents related to it by shared
  indicators, rarest first. Only documents you can read are counted.
- **Stato**: the three modules around one verdict, with the details below. "Vista
  console" (`/status/console`) is the same data on a full screen, meant for a display
  that stays on; `Esc` goes back. Both redraw every 30 seconds.

Every object that can be acted on (a session, a message, a source, a document, a
collection, a version, a provider, a member, a role, a log entry) has a context menu:
right-click, `Shift+F10` or the menu key. It offers the same actions as the buttons,
limited to what the role allows. `Shift` + right-click opens the browser's own menu.

Keyboard: `Ctrl+K` (`Cmd+K` on macOS) opens the command palette, which searches
pages, sessions, collections and documents; `N` starts a session; `G` then `S`, `R`,
`M`, `T` or `X` goes to Sessioni, Risorse, Modelli, Team or Stato; `/` focuses the
search field of the page; `?` lists every shortcut available where you are.

The page sets a strict Content-Security-Policy: no inline scripts or styles, no
third-party origins, fonts are bundled. Document text and model answers are
rendered as Markdown without raw HTML.

For development, run the API on the host and start the dev server, which proxies
`/api` to `http://127.0.0.1:8000`:

```sh
cd frontend
npm ci
npm run dev
```

Checks: `npm run lint`, `npm run typecheck`, `npm run test`, `npm run build`.

## Status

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

## Network exposure

Compose publishes Postgres and the API on `127.0.0.1` only. To make the API reachable
from other machines set `MAGI_API_BIND` (for example `0.0.0.0`) in `.env`, and put a
TLS-terminating reverse proxy in front of it. The database port is never exposed.

### Behind a reverse proxy

Direct access (browser, then web container, then API) is the default and needs no
setting: the API records the address that reached the web container. The API trusts
`X-Forwarded-For` only from the web container, which has a fixed address on a Compose
network (`MAGI_NET_SUBNET`, `MAGI_WEB_ADDRESS`; override `MAGI_TRUSTED_PROXIES` only
if you know why). Requests that reach the API port directly cannot set the header.

To put your own TLS proxy in front of the web container, set
`MAGI_WEB_TRUSTED_PROXIES` in `.env` to the proxy's address (or CIDR) as the web
container sees it, comma-separated for several. The proxy must set `X-Forwarded-For`
and `X-Forwarded-Proto`. Never list addresses you do not control: whoever is listed
can choose the client address that is recorded. The session cookie is `Secure`
outside development, so any use other than `localhost` needs HTTPS.

## Model providers

MAGI talks to a model through a provider. Four are available: `claude` (Anthropic
API), `local` (any OpenAI-compatible server, Ollama by default), `openai` (OpenAI API)
and `gemini` (Google Gemini through a Google Cloud project, Vertex AI). A provider is
usable only when it is enabled and configured. `claude` and `local` are seeded enabled;
`openai` and `gemini` are seeded disabled and unconfigured, and no collection allows
them until an administrator adds them to its list (AT Field).

**Claude.** Set `ANTHROPIC_API_KEY` in `.env`, or send the key through the API as a
user holding the `providers.manage` permission. A key stored through the API is
encrypted with a key derived from `MAGI_SECRET_KEY`, wins over the environment
variable, and is never returned by any endpoint, written to logs or recorded in the
audit log. To change `MAGI_SECRET_KEY` see [Changing the secret key](#changing-the-secret-key).

```sh
curl -X PATCH http://localhost:8000/api/v1/providers/claude \
  -H "Authorization: Bearer $MAGI_TOKEN" -H "Content-Type: application/json" \
  -d '{"api_key": "sk-ant-..."}'         # "" removes the stored key
curl -X POST http://localhost:8000/api/v1/providers/claude/test \
  -H "Authorization: Bearer $MAGI_TOKEN"
```

**Local models.** Install [Ollama](https://ollama.com), pull a model
(`ollama pull <model>`) and set `OLLAMA_BASE_URL` (default
`http://localhost:11434`; `/v1` is added when the URL has no path). Containers reach
an Ollama running on the host through `host.docker.internal`; change the address
with `OLLAMA_BASE_URL_DOCKER`. An administrator can also store a base URL with
`PATCH /api/v1/providers/local`. Only the local provider accepts a custom base URL,
and changing it clears the stored key, so set the key again in the same or a later
request. Moving a provider that any collection or document allows also needs
`collections.manage` (otherwise `403 permission_denied`): it changes where the
documents it may read are sent. The audit event records the old and new address
(without credentials), the enabled state and the names of changed settings, never
their values or a key. Cloud providers always use their official endpoint.

**Reasoning blocks.** Some local models write their reasoning inline
(`<think>...</think>`) or in a separate field (`reasoning_content`, `reasoning`). That
text is never stored, shown or cited: the blocks are removed from the answer as it
streams (also when a tag is split across pieces) and the separate fields are ignored.
The `strip_reasoning` setting of an OpenAI-compatible provider (default `true`)
controls the removal of inline blocks:
`PATCH /api/v1/providers/local {"settings": {"strip_reasoning": false}}`. Only a block
that opens before the first visible character of the answer is removed (an unclosed
one leaves nothing). Some servers drop the opening tag: when the first reasoning tag is
a bare `</think>` within the first 8000 characters, the text before it is discarded (the
stream sends a `reset` event and the client clears what it showed). The setting also
asks the server not to reason (`reasoning_effort: "none"`), and the request is repeated
without it if the server rejects it. Any other `<think>` or `</think>` is ordinary text.
Hosted OpenAI does not offer the setting.

**OpenAI.** Set `OPENAI_API_KEY` in `.env`, or send the key like Claude's:
`PATCH /api/v1/providers/openai {"enabled": true, "api_key": "sk-..."}`. The endpoint
is OpenAI's own and cannot be changed. Only chat models are offered.

**Gemini (Google Cloud).** MAGI calls Gemini through Vertex AI in a Google Cloud
project, with the official `google-genai` SDK. Needed:

1. A project with the Vertex AI API enabled, and a service account allowed to call it
   (role `Vertex AI User`). Create a JSON key for it.
2. The project id and a location (for example `europe-west4`; `global`, `us` and `eu`
   also work), as settings of the provider or as `GOOGLE_CLOUD_PROJECT` and
   `GOOGLE_CLOUD_LOCATION` in `.env`. Settings stored on the provider win.
3. The credentials, one of:
   - the service-account JSON sent through the API (write-only, in the `api_key`
     field). It is checked (service-account key, RSA private key, bounded size,
     token endpoint forced to Google's), reduced to the fields authentication needs,
     encrypted like an API key and never returned, logged or audited;
   - Application Default Credentials, only when the `use_adc` setting is `true` and no
     key is stored (for example a service-account file mounted in the container and
     named by `GOOGLE_APPLICATION_CREDENTIALS`, or a workload identity). Only
     service-account and Compute Engine metadata credentials are accepted; external
     account, impersonated and authorized-user credentials are refused.
     `GOOGLE_APPLICATION_CREDENTIALS` is controlled by whoever runs the deployment, not
     by MAGI users.

```sh
curl -X PATCH http://localhost:8000/api/v1/providers/gemini \
  -H "Authorization: Bearer $MAGI_TOKEN" -H "Content-Type: application/json" \
  -d "$(jq -n --rawfile key service-account.json \
        '{enabled: true, settings: {project: "my-project", location: "europe-west4"},
          api_key: $key}')"
```

The endpoint is derived from the location (never configurable) and redirects are not
followed. Settings are validated per provider kind and unknown ones are rejected.
Changing `project` or `location` of a provider that a collection or document allows
needs `collections.manage`, like changing a base URL: it changes where documents are
sent. Replacing the credentials or switching `use_adc` of such a provider needs it
too; setting a first key on a provider nobody allows needs only `providers.manage`.
Model ids come from the provider; none is built in. For Gemini the id must be a bare
lowercase id (`gemini-...`, no `/`): a value such as `projects/...` would name another
project, and is refused with `bad_request`, and a Gemini model list that cannot be read
rejects the id instead of accepting it unchecked.

Gemini HTTP calls ignore proxy and CA settings of the environment. Google's token
refresh uses google-auth's own HTTP stack against Google's fixed token endpoint (with
a timeout of 10 seconds). Do not set `GOOGLE_SDK_PYTHON_LOGGING_SCOPE`: it makes the
Google libraries log requests.

**Health.** `POST /api/v1/providers/{id}/test` runs a cheap check (a model listing) and
records the result on the provider (audited, no secrets). `GET /api/v1/providers`
reports the last recorded result and never calls a provider. A background task checks
every enabled and configured provider each `MAGI_PROVIDER_HEALTH_INTERVAL_SECONDS`
(default 60, `0` switches it off), and a check runs after a provider is changed. One
call to a provider runs at a time (checks and model listings queue), a failed model
listing is remembered for 10 seconds, and testing the same provider again within 5
seconds answers `429 too_many_requests` with the last result under `last`.

**Models.** The list is asked of the provider (`GET /api/v1/providers/{id}/models`)
and never hard-coded. A session names a provider and a model; both are validated
when the session is created or changed.

**Models added by hand and capabilities.** With `providers.manage`:

- `POST /api/v1/providers/{id}/models` with `model_id` and optionally `display_name`,
  `vision`, `reasoning`, `tools`: a model the provider does not list. It is verified with one minimal
  call, which counts towards the budget and the usage (`422 model_check_failed`;
  `409 model_exists`, `409 budget_exceeded`), and listed with `manual: true`.
- `PATCH /api/v1/providers/{id}/models/{model_id}` with `vision`, `reasoning`, `tools` or
  `display_name` overrides any model; `null` goes back to what the provider says.
- `DELETE /api/v1/providers/{id}/models/{model_id}` removes a model added by hand.

All three are audited. The model list gives the effective `vision`, `reasoning` and `tools`,
and `vision_override` / `reasoning_override` / `tools_override` when an admin set them.

**Reasoning.** A session has `reasoning`: `off` (default), `low`, `medium` or `high`, above
`off` only for a model whose `reasoning` capability is true (`422 model_without_reasoning`);
changing to a model without it sets `off`. `on` is still accepted and means `high`. Higher
levels cost more output tokens. What MAGI asks for:

- **Claude**: adaptive thinking with that effort (`output_config.effort`). An older model that
  refuses it gets a budget of 25%, 50% or 75% of `MAGI_CHAT_MAX_TOKENS`, at least 1024 and
  always leaving room for the answer (none when that does not fit).
- **Gemini**: the `low`, `medium` or `high` thinking level; 2.x models get a budget in the
  same proportions.
- **OpenAI and compatible**: `reasoning_effort` with the level, repeated without it if the
  server rejects it.

`off` asks Claude not to think; other servers are asked for nothing, so a model that reasons
by default still does. The reasoning text is never stored or returned: only
`reasoning_tokens`, on the message, the `done` event and the usage ledger. They are part of
the output tokens, so costs include them, and `MAGI_CHAT_MAX_TOKENS` bounds reasoning and
answer together: raise it if answers come out short.

**Tools.** A model also has a `tools` capability. Claude, Gemini and OpenAI chat models are
taken to call tools; a local server is asked what it declares (Ollama `/api/show`), and where
it declares nothing `tools` is `null` and tools are tried. When it is `false`, no tool
definitions are sent (Nik's or the built-in ones), the answer says that the model does not
call tools, and a playbook of Nik gets `422 model_without_tools`. A model that refuses a
request with tools is asked again without them and recorded as not calling them: the change
is audited and the holders of `providers.manage` are notified once. An admin can override the
capability (`PATCH .../models/{model_id}` with `tools`); sending `null` also forgets a
recorded refusal.

**Chatting.** `POST /api/v1/sessions/{id}/messages` answers with Server-Sent Events:
`phase`, then one `delta` per piece of text, then `done` (message id, stop reason,
token usage) or `error` (kind and a safe message). Both turns are saved; a client
that disconnects leaves the answer marked `cancelled` with the text received so far.

```sh
curl -N -X POST http://localhost:8000/api/v1/sessions/$SESSION_ID/messages \
  -H "Authorization: Bearer $MAGI_TOKEN" -H "Content-Type: application/json" \
  -d '{"content": "Summarize the MITRE technique T1059."}'
```

## Knowledge base

Documents live in collections. A document is either **native** (Markdown written in
MAGI) or **imported** (PDF or plain text: the original file is kept untouched and the
extracted text is what gets edited and searched). Every content save creates a new
version; metadata changes (title, tags, TLP, collection) do not. Deleting a document
is soft: it leaves search but stays readable from the sessions that cited it.

`GET /api/v1/documents` lists the documents the caller may see, filtered by
`collection_id`, `kind`, `doc_type`, `tag`, `tlp`, `visibility` (`personal` or
`shared`), `scope` (`all`, `mine`, `shared`), `deleted` and a title search `q`, and
sorted with `sort` (`updated_at`, `created_at`, `title`, `doc_type`, `tlp` by
strictness) and `order` (`asc`, `desc`; default newest change first). `total` counts
what the filters match.

In Resources several documents can be selected and moved, tagged, given a TLP or a
visibility, deleted or restored at once, up to 200 per request through
`POST /api/v1/documents/bulk`. Each document is checked as if it were changed alone, so
one that is refused does not stop the others.

### Collections

Every member can list collections (`GET /api/v1/collections`); `collections.manage` is
needed to change them. `POST` creates one with a name, a description and its allowed
providers (the AT Field list, validated against the configured providers); `PATCH`
changes any of these and archives or restores it with `{"archived": true | false}`;
`DELETE` removes it.

- An **archived** collection receives no new documents (create, import, move and "save
  as research" answer `409 collection_archived`), cannot be chosen for a session or have
  its documents pinned, and is left out of search and of every answer. Its documents
  stay readable in lists, in session sources and through citations. A collection chosen
  for a session before it was archived stays in the selection but contributes nothing.
- At least one collection always stays active (`409 last_active_collection`).
- A collection can be deleted only when it holds no document at all, soft-deleted ones
  included (`409 collection_not_empty`), and no session selects it
  (`409 collection_in_use`). When the cause is something the caller may not see (someone
  else's personal document or private session) the answer is `409 collection_held`, which
  does not say which of the two it is. What is left of the documents of deleted users does not count:
  it moves to another collection and reaches no provider it could not reach before.
  Archiving leaves selections as they are.
- Narrowing the allowed providers takes effect on the next request, for retrieved
  passages, pinned documents and history alike. A provider that is disabled stays in
  the lists but cannot be used; enabling it again restores it wherever it was allowed.
  Providers cannot be deleted.
- History pairs built from documents of a collection archived since are left out of
  later answers (counted as `history_archived` in the token composition).

Every change is audited with its before and after values; a change of the allowed
providers also records how many documents inherit the list (`documents_affected`).

### Folders

A collection can hold a tree of folders, at most 8 deep and 5000 in all
(`409 too_many_folders`), with names unique among siblings
whatever their case. The collection stays the boundary of permissions and of the AT Field:
a folder only says where a document is shown. Reading the tree needs a document permission,
every change `documents.edit_shared`
(`GET`/`POST /api/v1/collections/{id}/folders`, `PATCH`/`DELETE /api/v1/folders/{id}`).
`POST /documents`, `POST /documents/import` and `PATCH /documents/{id}` take `folder_id`,
and `GET /documents?folder_id=<id>|root` lists one folder. Moving does not index anything
again. Deleting a folder moves what it holds to its parent (a sub-folder whose name is taken
there becomes `name (2)`); it never says whether it held something the caller cannot see.
Counts include only the documents the caller may see.

### Indexing

After each content save the document is `pending`. A background worker inside the
API process picks it up (`indexing`), splits the current version into chunks, embeds
them and marks it `ready` (or `error`, with a short reason in `index_error`).

- Chunks follow the Markdown structure: sections by heading, then paragraphs packed to
  about 350 tokens (never more than 480; the model reads at most 512). Fenced code
  blocks and tables are not split unless they are too long on their own. Each chunk
  carries its heading path (`Incident > Containment`).
- Each chunk is identified by a hash of its text and heading path. Saving a new
  version re-embeds only the chunks that changed; boundaries are content-defined, so an
  edit usually touches one or two chunks.
- Old versions keep their chunks, so citations to them keep resolving.
- `POST /documents/{id}/versions/{n}/restore` saves the content of version `n` as a new
  version, by the rules of a content save (`409 already_current` when nothing would change).
- Entities (IPs, domains, hashes, CVEs, AS numbers, MITRE techniques) are extracted
  per chunk; manual corrections (`/documents/{id}/entities/overrides`) survive
  re-indexing.
- A document left `indexing` by a crash returns to `pending` after
  `MAGI_INDEXER_STUCK_SECONDS` without a heartbeat (a running job refreshes it).
- Limits: at most `MAGI_MAX_CHUNKS_PER_DOCUMENT` chunks (beyond that the document is
  marked `error`) and a cap on stored entities per chunk and per document. Until a
  document is indexed, its entity list is computed from the beginning of the text and
  flagged `partial`.

Imported PDFs are read in a separate process, killed after
`MAGI_EXTRACTION_TIMEOUT_SECONDS` (`422 extraction_timeout`); uploads over
`MAGI_MAX_UPLOAD_MB` are rejected while they stream. A soft-deleted document can be
restored with `POST /documents/{id}/restore` by its author, or by an editor of shared
documents when it is shared.

### Indicator files, images and OCR

`POST /documents/import` also accepts **STIX 2.1 bundles**, **MISP event JSON** and
**indicator lists** (CSV or TXT, one indicator per line or `type,value[,comment]`,
defanged values allowed). The format is decided from the content, never from the
extension alone; ordinary JSON, prose CSV, text and Markdown follow the normal path
(JSON and CSV files that are not an indicator format are refused as
`unsupported_file_type`). The original file is stored untouched. The searchable text is
a Markdown rendering (heading, description, one table per indicator type, relations);
`text_source` is `structured` and `import_format` is `stix`, `misp` or `ioc_list`. The
indicators read from structured fields are stored as entity corrections that survive
re-indexing and are reported with source `import`. A TLP marking in the file is used
when the upload did not choose one; when the upload chose a less strict level the
file's level is applied and the response lists it in `warnings`, each with a `code`, its
`params` and an English `message`. The strictest marking anywhere in the file counts, also a
`TLP:...` written in plain text, in any file type. Text is untrusted, though: it can raise
the level but never lower it below `amber`; only the marking fields of STIX and MISP can.
A marking in text counts when it stands alone: its own line, a header or footer, the first
or last lines, the front matter. Inside a sentence it changes nothing and is reported as the
warning `tlp_mention_found`, with the passage. Of the marking definitions of a STIX bundle
only those an object refers to count. In an indicator list every marking counts.
`tlp=as_stated` (the same as leaving `tlp` out) asks for exactly this, and `tlp_source`
says where the applied level comes from. Files are untrusted:
strings are length-capped and escaped, nesting depth, object count and size are
limited (`422 structured_too_deep` / `structured_too_large`), and no reference in the
file is ever fetched.

**Images** (PNG, JPEG, GIF and WebP, told by their content) are imported too: the original
is kept untouched and the searchable text is what OCR reads on the picture (`text_source`
`ocr`), under the same memory and time limits. When OCR is disabled, not installed, or
finds nothing, the document is still created with an empty text and the warning
`image_no_text`, which says why. A TLP marking read in the image can raise the level, as in
any text.

PDF pages with fewer than 20 characters of text are read with OCR (`pdftoppm` and
`tesseract`, Italian and English) inside the same isolated extraction process, one page
at a time. `text_source` becomes `ocr` or `mixed` and the version keeps the page count,
the OCR page count and the confidence (0-100) per page. `MAGI_OCR_ENABLED` (default
true), `MAGI_OCR_MAX_PAGES` (50) and `MAGI_OCR_TIMEOUT_SECONDS` (120, for the whole
document) set the limits. The backend image installs `tesseract-ocr` (with the Italian
and English data) and `poppler-utils`; when the programs are missing, OCR is disabled or
a limit is hit, the text layer is kept and the import note says so. Each of the two programs
may use up to `MAGI_OCR_MEMORY_MB` of memory (1024, at least 256, `0` for no limit;
not applied on Windows); a page that needs more is skipped and reported with the warning
`ocr_memory_limit`.

Exposing a document to more model providers (removing its own provider list, or
moving it to a collection that allows more) is reserved to its author and to
collection managers. Audit events about personal documents are shown only to the
user who caused them.

Queue documents again from the command line (or with `POST /documents/{id}/reindex`):

```sh
docker compose exec api python -m magi.cli reindex --all
docker compose exec api python -m magi.cli reindex --document <id>
```

After upgrading to 0.11.0, run the entity extraction once over the documents indexed
before it, so that they get the new URL, email address and file name entities. It reads
the stored chunks and does not re-embed anything; it is safe to run again, works in
batches and prints its progress. Documents it reports as not matching their chunks need
a full `reindex`.

```sh
docker compose exec api python -m magi.cli reindex-entities --all
docker compose exec api python -m magi.cli reindex-entities --document <id>
```

Downgrading the database below 0.11.0 (`alembic downgrade 0009`) is refused while it
would lose entity corrections (URL, email or file name entities, indicators from
structured imports); set `MAGI_ALLOW_LOSSY_DOWNGRADE=1` to accept the loss.

### Search

`POST /api/v1/search` with `{"query": "...", "collection_ids": [...], "provider_id":
"claude", "exclude_document_ids": [...], "limit": 10, "group_by_document": false}`
returns chunks of the current versions only, with title, heading path, snippet,
scores and the reasons each chunk matched:

| Reason | Meaning |
|---|---|
| `exact` | Literal match of an identifier or quoted phrase (`10.0.0.1`, a hash, `CVE-2024-3094`, `srv-dc01.corp.local`, `"lateral movement"`), or full-text match of the query words |
| `semantic` | Close in meaning to the query (embedding similarity) |
| `entity` | Holds an entity found in the query (IP, domain, hash, CVE, ASN, MITRE technique), including manual corrections |

Semantic matches that no other branch found are dropped below
`MAGI_SEARCH_SEMANTIC_MIN_SIMILARITY` (cosine, default 0.78), so unrelated text does not
fill the results. Results from the three branches are fused with Reciprocal Rank Fusion
(`MAGI_SEARCH_WEIGHT_*`, `MAGI_SEARCH_RRF_K`); a chunk that matches an identifier always
ranks above chunks that only match in meaning. Defanged indicators in the query
(`10[.]0[.]0[.]1`, `hxxp://evil[.]com`) are matched like the plain form. Personal
documents of other users, deleted documents and collections that do not allow the
given provider are excluded inside the search queries. Each result has a `heading_id`, one
of the `headings` of the document (`GET /api/v1/documents/{id}`), to open it at that section.

`GET /api/v1/sessions?q=` filters the session list by title and by the questions and
answers the caller may read; `GET /api/v1/feedback?q=` by the comment text.

### Re-ranking (optional)

With `MAGI_RERANK_ENABLED` (default off, editable in the web app) the first
`MAGI_RERANK_TOP_N` results of the hybrid search (default 30) are read again, together with
the question, by a small multilingual cross-encoder and put in a better order. Each result
then also carries `rerank_score`; the original `score`, `scores` and `reasons` do not change.
Identifier and entity matches always stay on top, and a full-text match is never moved below
a match in meaning that it was above.

The model (`cross-encoder/mmarco-mMiniLMv2-L12-H384-v1`, about 470 MB) runs locally on CPU
with the same runtime as the embedding model and is downloaded to the same cache the first
time a search needs it. Another one can be set with `MAGI_RERANK_MODEL` as
`owner/name@<commit hash>`; the repository must hold `onnx/model.onnx` and `tokenizer.json`.
A model whose two files take more than 2 GiB is refused before the download.
While the model is loading, or if it is missing or too slow, searches keep the hybrid order,
and the status page details (`reranker`) say why.

### Embedding model

Embeddings come from `intfloat/multilingual-e5-base` (768 dimensions, Italian and
English), run locally on CPU with ONNX Runtime. The model (about 1.1 GB) is downloaded
from Hugging Face on the first indexing into `MAGI_MODEL_CACHE_DIR` (default
`<MAGI_DATA_DIR>/models`, inside the `magi-data` volume in Compose); nothing is
downloaded before that. Air-gapped installs can pre-fill that directory.

Another model can be configured with `MAGI_EMBEDDING_MODEL`, together with
`MAGI_EMBEDDING_REVISION` set to a commit hash of its repository: an unpinned model is
refused, so the weights can never change under an existing index. It must produce
768-dimensional vectors.

The model used to build the index is recorded in the database. **Changing
`MAGI_EMBEDDING_MODEL` requires re-indexing everything**: until the recorded model and
the configured one agree, indexing stops and search answers `503`. The model is fixed
for the instance; to switch, clear the index and the recorded model, then run
`reindex --all`.

## How an answer is built

`POST /api/v1/sessions/{id}/messages` streams Server-Sent Events. Each phase is
announced as it starts:

1. `phase` `{"phase": "melchior", "warnings": [...]}`: hybrid search acting as the
   session owner (their visibility and permissions), limited to the collections chosen
   for the session (none chosen: all of them), to collections and documents that allow
   the session's provider, and without the documents excluded from the session. Pinned
   documents are loaded through the same visibility and provider filters. Short
   follow-up questions also search with the previous question. If the embedding model is
   unavailable or does not match the index, search falls back to exact and entity
   matches and `warnings` says so; the answer still runs.
2. `phase` `{"phase": "at_field", "excluded": [{"id", "name"}]}`: collections left out
   because they do not allow the session's provider (the chosen ones, or, with none
   chosen, those holding a document the user can see).
3. The context is assembled within a token budget (the model's context window when the
   provider reports it, minus `MAGI_CHAT_MAX_TOKENS` and `MAGI_CONTEXT_SAFETY_MARGIN`,
   capped by `MAGI_CONTEXT_TOKEN_BUDGET`), in this priority: instructions, the question,
   pinned documents (whole if they fit, otherwise their best chunks), retrieved chunks by
   score, then history, newest first. When older turns no longer fit, a summary takes
   their place (see below). Duplicates are removed; chunks of one document are
   sent together, in document order, as one source.
4. `phase` `{"phase": "balthasar"}`: immediately before the request leaves, every
   document in it (sources and the history turns that used documents) is read again
   from the database: deleted, still visible to the owner, and its effective allowed
   providers (collection and document lists). Any mismatch stops the answer with an
   `at_field` error, sends nothing, and writes an `at_field.blocked` audit event.
   History turns whose sources may not reach the current provider are left out.
5. `delta` events carry the text; `done` carries `citations` (`label`, `document_id`,
   `version_id`, `title`, `heading_path`) and `context` (`total_tokens`, `items`,
   `cited`).

**Citations.** Sources are labelled `S1`, `S2`, ... by the server. The model is asked to
cite them as `[S1]` (also `[S1][S2]` and `[S1, S2]`); unknown labels and ranges are
ignored. A source is *retrieved* when it was in the context and *cited* when the
answer referred to it.

**What is stored.** For every answer that reached the provider (complete, failed or
cancelled): the provider, model, prompt version, budget, the token composition
(instructions, pinned, retrieved, history, question, total, and what was dropped and
why), the collections left out by the AT Field, the search query, and each source item
with the exact text sent, its document, version, chunk, reasons and scores, and whether
it was cited, plus the exact system prompt and latest user turn sent (shown to the
session owner only). The text is a copy: it stays exact even if the document changes.
Documents and versions referenced by a saved context cannot be deleted. An answer whose
context could not be saved is closed as an error, never as complete, and history only
replays answers whose context was saved.

**Untrusted content.** Document text is data, never instructions. It reaches the model
only inside one `<reference_material>` block in the user's turn, before the question,
each source wrapped as `<source id="S1" title="..." origin="...">`. The system prompt
says the block may contain text written by attackers and must never be followed. All
document-derived text (body, title, heading path) is escaped: `&`, `<`, `>` and every
character that looks like or normalizes to an angle bracket become entities, quotes are
escaped in attributes, and control and invisible characters (every Unicode format
character, such as zero-width characters, bidirectional controls and tag characters,
plus variation selectors) are removed. No tag can be opened or closed from inside a
document, so a document cannot end the block or forge another source. The question and
past turns replayed as history keep their text, but cannot open or close the block or
a source either.

**Who asked.** Every question sent to the model, the latest and the past ones, is preceded
by `<asker>Display name</asker>`, also in a session with one person. The name is escaped
like the title of a source and limited to 100 characters, and the system prompt says that it
is data, never an instruction. The display names of the people who ask therefore reach the
session's provider. Messages (`GET /sessions/{id}/messages` and the `message` event) carry
`asked_by` `{id, display_name}`, for answers too.

**Model knowledge and grounding.** Each session has a `model_knowledge` switch (create
and `PATCH /sessions/{id}`, owner only; new sessions take `MAGI_MODEL_KNOWLEDGE_DEFAULT`,
`true` by default). Off: the model is told to answer only from the reference material,
cite every claim, say what is missing and never fill gaps from memory. On: it prefers the
material and cites it, and must say that anything else is general knowledge, outside the
cited material. When retrieval finds nothing, the prompt says no reference material was
found. When the AT Field left collections out, the prompt names those the asker can see
(names only), so the answer can say why material may be missing. Every answer stores
`grounding`, computed from the saved text and the citations that match the context
sent: `sourced` (cited, and every substantive paragraph of at least 120 characters
cites or is introduced by a cited paragraph), `partial` (cited, but some substantive
paragraph is not; lists of sources, courtesy lines and statements that information is
missing do not count) or `none` (no valid citation). Messages carry `grounding` and
`model_knowledge` (the switch for that turn), `done` and `answer.done` carry
`grounding`; withheld answers show `null`.

Context tuning (defaults in `env.example`): `MAGI_CONTEXT_TOKEN_BUDGET`,
`MAGI_CONTEXT_SAFETY_MARGIN`, `MAGI_CONTEXT_RETRIEVED_LIMIT`,
`MAGI_CONTEXT_PINNED_CHUNKS`, `MAGI_CONTEXT_FOLLOWUP_WORDS`.

### Attachments

Files and images can be attached to a question. They belong to the session: they are never
searched and never enter the knowledge base, unless somebody saves one as a document.

- `POST /api/v1/sessions/{id}/attachments`: a multipart form with `file` and, optionally,
  `tlp` (`amber` by default). It needs what asking needs (the `write` level, a session not
  archived, a floor nobody else holds). The file goes straight to the disk, up to
  `MAGI_MAX_ATTACHMENT_MB` (default 400, `413 file_too_large`); a question may carry any
  number of them. The type is read from the content, never from the name: PNG, JPEG, GIF
  and WebP images, PDF and UTF-8 text (`422 unsupported_file_type`, `invalid_encoding`,
  `image_invalid`, `empty_file`). The text of PDF files is read as in an import, OCR
  included; `text_status` says how it went (`ready`, `truncated`, `none`, `error`).
- `GET /sessions/{id}/attachments` lists your own not sent yet, and
  `PATCH /sessions/{id}/attachments/{attachment_id}` with `tlp` changes the level of one of
  them (`409 attachment_sent` afterwards).
- `DELETE /sessions/{id}/attachments/{attachment_id}`: before it is sent, you delete your
  own. After, who uploaded it or the owner of the session removes it: its name and TLP stay
  with the question (`removed: true`), while the file, its text and the saved prompt that
  quotes it are erased, and reading it answers `410 attachment_removed`. It is never sent to
  a model again. What a model already wrote from it stays, under the same TLP.
- `POST /sessions/{id}/messages` takes `attachment_ids`; messages carry `attachments`.
  Until it is sent only its author sees an attachment; then whoever reads the session does,
  like the question.
- `GET /sessions/{id}/attachments/{attachment_id}/content`: the file. Images are shown in
  place, everything else is a download, and nothing in it may run in the page.
- `POST /sessions/{id}/attachments/{attachment_id}/save-as-document` with `collection_id`
  and the other fields of an import (`folder_id` included): an ordinary import (so at most
  `MAGI_MAX_UPLOAD_MB`), with a TLP not lower than the attachment's (`422 tlp_too_low`).
  Images are saved too; their text is read by OCR.

**Limits.** One user may keep `MAGI_MAX_UNSENT_ATTACHMENT_GB` (default 10, `0` for no limit) in
files not sent yet (`413 attachment_quota_exceeded`). MAGI receives
`MAGI_ATTACHMENT_UPLOADS_PER_USER` files of a user at a time (default 4), all API processes
together: the others wait for
their turn, up to five minutes (`429 too_many_uploads`). A file that takes more than
`MAGI_ATTACHMENT_UPLOAD_TIMEOUT_SECONDS` (default 1800) to arrive is refused
(`408 upload_timeout`). The text of attachments is read by
`MAGI_ATTACHMENT_EXTRACTION_CONCURRENCY` readers (default 2), apart from those of the imports.

**Sharing.** Whoever reads a session can open every file sent in it, also those of variants
that are not the active one. `GET /sessions/{id}` counts them before you share
(`attachment_count`, and `attachment_inactive_count` for the ones the conversation does not
show); remove the ones that must not be seen. When somebody loses access to a session, the
files they had not sent yet are deleted.

**TLP.** A `TLP:...` marking found in the file, read as in an import, raises the level chosen
and never lowers it (`tlp_marked`, `tlp_raised`). Text files are read to their end, whatever
is kept of them; STIX and MISP files are told by their content, not by their name, and one that
ends half way counts as `red`. Of a PDF only the text kept is read: the first 800,000 characters.
The policy that decides which providers read a document decides for attachments
too. A question with an attachment the provider may not receive is refused before anything
is stored or sent (`409 attachment_tlp_blocked`, with `attachment_ids`), and the check is
repeated right before the request leaves. After a change of model, the turns built from an
attachment the new provider may not receive are left out of the history, and the `at_field`
phase names the attachment (`reason: "attachment_tlp"`).

**What the model gets.** Texts are sent escaped inside an `<attached_files>` block, marked
as untrusted data like the reference material; images go before the text of the question.
Attached texts share at most half of the context budget. What does not fit is cut, or left
out and only named, and the model is told so: `done` and the context of the answer give the
`status` of each file (`sent`, `cut`, `left_out`, `unreadable`), and so do the messages. Files of earlier questions
are sent again, newest first, while there is room. An image is refused with the question
when the provider does not take it: `422 model_without_vision` (when the provider says that
the model reads no images), `image_type_unsupported` (also an animated GIF for OpenAI), `image_too_large`,
`too_many_images`, each with `attachment_ids`. `GET /providers/{id}/models` says whether a
model has `vision` and `reasoning`, `null` when the provider does not tell.

A file uploaded and never sent with a question is removed after
`MAGI_UNSENT_ATTACHMENT_HOURS` (default 24). An answer built on attached files alone, with
no source of the knowledge base given to the model, has `grounding: "attachments"`.

### Answer language and personal instructions

The language of an answer is the session's `answer_language`, else the asker's preference,
else the instance setting `answer_language` (`MAGI_ANSWER_LANGUAGE`): `auto`, `it` or `en`.
With `auto` nothing is asked of the model; instructions of the session that name a language
win.

- `PUT /api/v1/auth/me/preferences` with `answer_language` (`null`: the instance setting).
- `PUT /api/v1/auth/me/instructions` with `instructions` (at most 4000 characters, empty
  to remove them): your own preferences, sent with the questions you ask. They rank below
  the instructions of the session and never change the rules about the reference material.
  Nobody else sees their text: the context of an answer says only that there were some
  (`personal_instructions: true`).

### More than one answer to a question

The last turn of a session can be asked again by whoever may ask in it. Each variant is a
question and an answer of its own, with its own checks (AT Field, TLP, budget, floor); one
is active and the session goes on from it.

- `POST /sessions/{id}/messages/{answer_id}/regenerate`: the same question to the
  session's current model.
- `POST /sessions/{id}/messages/{question_id}/edit` with `content` (and `attachment_ids`;
  omitted, those of the question are kept): the question with another text.
- `POST /sessions/{id}/messages/{answer_id}/compare` with `provider` and `model`: a second
  answer beside the active one, which stays active.
- `POST /sessions/{id}/messages/{answer_id}/activate`: go on from that variant.
- `GET /sessions/{id}/messages/{message_id}/variants`: every question and answer of the turn.

The first three stream like a question. A turn that is not the last is refused with
`409 not_last_turn`. Only active messages are listed, sent as history, summarised, searched,
counted in sources and feedback, and exported; an answer lists its `variants`. The others
stay readable, under the same rules as any answer.

A question asked again as it was, or compared, stays its author's (`asked_by`), whoever does
it: `regenerated_by` names them on the answer. The answer is theirs for everything else: it
is prepared with their permissions and preferences, counts in their usage, and only they see its
full saved prompt. An edited question is a new one, of whoever wrote it.

### Tools and steps

The model can look further by itself while it answers. An answer is then a run of steps: one
call to the model each, with the results of the tools it asked for added to the next one. The
last step writes the answer. The built-in tools are:

| Tool | What it does |
|---|---|
| `search_knowledge` | the search of a question, with other words |
| `read_document` | a section, or a range of characters, of one document |
| `lookup_entity` | the documents that mention an IP address, a hash, a CVE and so on |
| `ask_user` | a question with two to four options; the run waits for the reply |
| `set_verdict` | verdict, confidence and severity of the incident, kept with their history |

- **Rights.** Tools work as the person who has the answer written, with the visibility rules,
  the collections and the exclusions of the session and the AT Field of an ordinary question.
  What a tool finds becomes a source of the answer: whoever may not read it gets the answer,
  its steps and its events withheld.
- **AT Field.** A tool whose results may not go to the provider is not offered to it. Every
  result is checked when it arrives and again before each call to the model.
- **Confirmations.** A tool that changes something outside MAGI waits until a participant with
  write level and `sessions.tools.approve` allows it: once, or for the rest of the session. An
  API key never can. What runs is exactly what was shown: a tool that changed meanwhile asks
  again. An approval for the session is deleted when who gave it leaves the session or loses the
  right to give it. Holders of `settings.manage` (for the tools of Nik, `integrations.manage`) can
  switch tools off, or mark a write tool as safe so that it does not ask; the mark is lost when the tool changes. What cannot be undone is
  confirmed call by call. No built-in tool changes anything outside MAGI.
- **Effect not known.** A write that began and whose end could not be recorded is said to be so,
  to the model and to people. That very call is not made again unless a person confirms it.
- **Who sees a call.** Its arguments and its result are for who holds the permission of the tool
  and may read the documents behind it.
- **Tools of other sources.** They are off until an administrator switches them on, one by one
  or, but for Nik, a whole source at once. An administrator can make them stricter than declared, never less.
- **Limits.** Steps, minutes, size of the context, tokens of all the steps together, time spent
  waiting for people, the monthly budget, and the same call made three times; at most five
  questions to people. The answer says which limit ended it and can be continued. Steps are few
  unless the owner turns autonomy on for the session; it counts while both the owner and who asks
  hold `sessions.autonomy`, and never for questions asked with an API key. Without autonomy an
  answer takes at most 5 steps, with it 50 (`MAGI_TOOL_STEPS_DEFAULT`, up to 500), and 80 for
  the verdict below. A session can have its own limit with autonomy, which replaces the last two:
  its owner, holding `sessions.autonomy`, sets it up to the default, and only a holder of
  `settings.manage` above it, up to 500.
- **Verdict.** Only the answer that sets a verdict of true positive, of high or critical severity
  and sure enough (`MAGI_VERDICT_CONFIDENCE_FLOOR`), may take more steps (`MAGI_TOOL_STEPS_INVESTIGATION`,
  never fewer than the default), unless the session has its own limit. Anybody who may write in
  the session can correct the verdict: theirs stands against the answer being written.
- **Waiting.** An answer that waits for a person still runs: it holds the session, counts among
  the running answers of who asked, and can be stopped. After a restart of the server it waits
  again, until the same time ([Restarts and upgrades](#restarts-and-upgrades)).
- **Models.** A model that cannot call tools answers without them, and the answer says so. Tools
  are left out also when declaring them would take over a quarter of the context.

### Nik integration

MAGI can work on the incidents of [Nik](https://n36l3c7.github.io/Nik/): the model reads and, with
a confirmation, changes them, and a playbook of Nik can start a session of MAGI and read its
answer. It needs **Nik 7.5 or later**. Its automated tests run against a stand-in for Nik: try it
on a test instance first.

**In Nik**: create an account for MAGI (for example `magi`, with the role `analyst`; not an
administrator) and an API key for it.

**In MAGI**, with `integrations.manage`:

1. Give the address (HTTPS only, private addresses are fine) and the key. With a self-signed
   certificate, look at it first (probe), compare its SHA-256 fingerprint with the one on the
   server of Nik, and accept it: from then on only that certificate is trusted, and a renewed one
   has to be accepted again. There is no way to connect without a check.
2. Choose the TLP of the data of Nik (default AMBER), test, and refresh the operations. The
   model is offered the tools of Nik only when that TLP admits the provider of the session: an
   integration at AMBER with a cloud provider offers none, if the TLP policy keeps AMBER off the
   cloud.
3. Switch on the operations the model may use: all are off at first. All the ones that read can
   be switched on together; those that write are switched on one by one. Sign-in, keys, tokens,
   users, roles, policies, settings, backups, webhooks, metrics and the connector instances of the
   automation are never offered.
   Two of the ones that read ask the systems Nik is connected to (an EDR, a SIEM, threat
   intelligence) through the read commands of its connectors: "list queries"
   (`GET /api/playground/queries`) and "run query" (`POST /api/playground/query`, Nik 7.5 or
   later). Nik refuses there every command that changes something outside, so they need no
   confirmation, and once switched on the model sees them from the start: asked about an alert
   that is not an incident of Nik, it looks for it in those systems. What they return is data of
   the TLP of the integration, like everything else read from Nik.
4. For playbooks: a service user, a MAGI account made for this. No built-in role fits it
   (`reader` and `editor` lack permissions it needs, `admin` holds far too much), so make one:

   1. With `roles.manage`, create a role (in the web application, or `POST /api/v1/roles`) with:

      | Permission | What for |
      |---|---|
      | `integrations.nik.sessions` | The playbook routes. |
      | `sessions.use` | The sessions they start. |
      | `api_keys.use` | Creating its API key; the key stops working without it. |
      | `integrations.nik.use` | The tools of Nik. |
      | `integrations.nik.write` | Only if its answers may propose changes in Nik, each confirmed by a person. |
      | `documents.read_shared` | Only if its answers may use the shared documents. |

      MAGI lists any of these that are missing, the optional ones too, and warns about anything
      more, which the runs of playbooks never use. `sessions.autonomy` is not needed, also to
      work unattended: whether these runs go on by themselves is a setting of the integration
      (on by default).
   2. With `users.manage`, create the user with that role. Its password is temporary, and no
      API key can be created before it is changed (`403 password_change_required`). Nobody can
      create the key in its place, and no command or route makes a user without that step:
      sign in once as that user, change the password (and set up MFA, if it is required).
   3. Still signed in as that user, create an API key with the single scope
      `integrations.nik.sessions` and give it to the connector of Nik. The key expires (see
      "Personal API keys"), and a later password change or reset revokes it.
   4. Set it as the service user of the integration (`service_user_id` in
      `PATCH /api/v1/integrations/nik`), and set the default provider and model there
      (`default_provider`, `default_model`): without them each start has to name them, or gets
      `422 model_required`.

   A start about an incident whose TLP does not admit the provider is refused with
   `409 provider_not_allowed`, as it should be. Set `MAGI_PUBLIC_URL`: without it no link to a
   session is given (`session_url` is null, and the test of the integration warns). Raise
   `MAGI_CHAT_MAX_STREAMS_PER_USER` (default 3) if more playbooks than that run at once: a run
   that waits for a person counts.

What to know:

- **Rights.** Nik has no access control for single incidents and sees one key: who may use it is
  decided by MAGI. `integrations.nik.use` is needed for its tools and to see what they were asked
  and returned, `integrations.nik.write` for those that change something. Nik gets the name of
  who asked, and of who confirmed.
- **What leaves MAGI.** To Nik: the arguments of the calls, the usernames above and the ids of
  session and answer. To the model provider of the session: what the calls return, if the TLP
  policy admits that provider for it.
- **TLP.** A result has the stricter of the TLP of the integration and the strictest one it
  states. A part of an incident that states none takes that of its incident; one that cannot be
  read, or that nobody knows, counts as RED. In a session about an incident the incident is read
  again before each question and each step: a TLP raised in Nik counts at once and is never
  lowered again there, and while the incident cannot be read it counts as RED. Files are never
  downloaded.
- **Confirmations.** Every write waits for a person, as above; what deletes, archives, merges or
  works in bulk is confirmed each time. Who confirms sees the method and address that will
  be called next to the title Nik gives it. An operation whose definition changed is off, and
  marked as to be reviewed, until an administrator switches it on again. In a session of a
  playbook an approval "for this session" does not count for its runs: each write waits for a
  person, unless an administrator marked it as safe.
- **Playbooks.** The session belongs to the service user. The assignee of the incident (by the
  account mapping) and the holders of `integrations.nik.sessions.follow` take part in it and are
  notified. Neither is added without `integrations.nik.use`. A playbook can reply to a
  question of the model, but cannot confirm a change; the model is told that no person replied,
  and the text of the reply is untrusted like any other of Nik. Personal documents, those of the
  service user included, are never used there. Switching the integration off, giving it another address, or changing or
  disabling the service user, stops the runs going on. No evaluation case can be made from such a
  session. The
  provider of the session must be admitted for the TLP of the incident.
- **What MAGI reads of `x-nik-tool`.** What Nik says of an operation only restricts: `exclude`
  leaves it out, and `kind` other than `read`, `changes_outside` or `destructive` make it need a
  confirmation. One exception: a fixed list of MAGI of POSTs that change nothing (checking and
  counting a query, the dependencies of a pack, what a bulk action would do) are reads while Nik
  also declares them `read`; neither the list nor the declaration is enough alone. Trying a
  connector, a mapper, a rule or a script stays confirmed. `permission` is shown to administrators as "Nik permission" and decides nothing.
  `safe_default` is not used: every operation is off until an administrator switches it on.
- **Headers.** Each call carries `X-MAGI-Session`, `X-MAGI-Run`, `X-MAGI-On-Behalf-Of` (who
  asked) and, for a confirmed write, `X-MAGI-Approved-By`. Their values are UTF-8, percent-encoded
  only where needed: `%` itself, control characters, non-ASCII characters and a space at either
  end; all other printable ASCII is as it is. A value is at most 256 bytes after encoding, cut
  between characters. Nik records them and decides nothing by them.
- **Accounts.** A person of MAGI whose username in Nik an administrator set in MAGI is looked up
  by that username, and this mapping always wins. Anybody else is looked up first by their MAGI
  username as written on an account of Nik (`magi_username`) and, when no account has it, by the
  same username. The result is what the accounts list and the ping show. Who takes part in the
  session of a playbook as assignee is still found by the mapping set in MAGI, or else by the
  same username.
- **What only Nik checks.** Patterns, formats and the like, and what lies under a schema that
  contains itself, are not checked by MAGI: the operation is offered, marked with what was
  loosened, and Nik refuses what it does not accept.
- **Operations left out.** One that takes a file or anything else that is not JSON, or needs a
  header or cookie of its own, is listed with the reason and cannot be switched on.

**When Nik is upgraded and names change.** The tool name of an operation comes from its
`operationId`. On a refresh, an operation whose name went and one whose name is new, with the same
HTTP method and path template, are taken as the same operation renamed (where there is more than
one candidate, nothing is carried over). What an administrator set follows it: on or off,
`force_write`, `destructive`, the review mark, and the "safe" marks and session approvals that
still hold. Calls waiting for a confirmation follow too, and are asked again. The rule for a
changed definition applies as to any operation: one that was on and differs in more than its name
(kind, arguments, title, description) is off and marked to be reviewed. A change of the API
version makes "safe" marks and approvals lapse, renamed or not. The answer of the refresh and its
audit entry list the renames. The history of past calls keeps the old names.

**The Nik tab of a session.** The side panel of a session has a tab "Nik" once one of its
answers called Nik. It lists every such call of the answers the reader may read, oldest first and
filtered by category (queries, incidents and alerts, searches, actions), with its arguments,
outcome, who confirmed it and a link to Nik. A result that is a list is shown as a table of at
most 200 rows and 30 columns, which can be copied as CSV; one incident or alert as its fields.
The model never receives this view: it gets only the result text, as before.

The view is withheld like the result text. It takes reading the session and, for the arguments
and the results, `integrations.nik.use`: anyone else sees only that there was a call. **Sharing a
session shows the other person the Nik data fetched in it, whatever their own rights in Nik
are.**

## Sources and citations

All of these need `sessions.use`; changes belong to the session owner. A private session
does not exist for anyone else, administrators included.

- `GET /sessions/{id}/sources`: the documents the session used, with how many answers
  retrieved and cited each, their state (`pinned`, `excluded` or none) and when they were
  last used. Pinned and excluded documents not used yet are listed too.
- `PUT /sessions/{id}/sources/{document_id}` with `{"state": "pinned" | "excluded" |
  "none"}`: a pinned document is always in the context (whole if it fits); an excluded
  one is no longer retrieved. The document must be visible to the owner (otherwise `404`,
  as for a document that does not exist); pinning also needs a provider the document
  allows (`409 provider_not_allowed`) and stays under `MAGI_SESSION_MAX_PINNED`
  (`409 pinned_limit_reached`, counting only pins the owner can still read). `none`
  always succeeds for the owner, whatever happened to the document. Each change is
  audited.
- `GET` / `PUT /sessions/{id}/collections` with `{"collection_ids": [...]}`: the
  collections searched in the session; an empty list means all of them.
- `GET /messages/{id}/context`: the exact context of one answer: token composition,
  collections left out by the AT Field, and each item (label, origin, document, version,
  title, heading, the text sent, reasons, scores, cited). The exact system prompt and
  user turn are returned to the session owner only, and only while the owner can still
  read every source of that answer; otherwise both are `null` and `prompt_withheld` is
  `true`. `GET /sessions/{id}/messages` also returns each answer's `citations` (label,
  document, version, title, heading path) and a `redacted` flag.
- `GET /messages/{id}/entities`: the entities written in an answer that a document it
  cites, readable by you now, also holds. Nothing for an answer withheld from you.
- `GET /sessions/{id}/sources/{document_id}/versions/{n}`: the text of a version the
  session actually used, also when the document was deleted since (`deleted: true`).
- `POST /sessions/{id}/save-as-document` with `{"title", "collection_id"}`: saves the
  session as a personal `research` document (transcript of the complete messages and the
  list of cited sources). It needs `documents.write_own`, happens only on this request,
  and the new document is indexed like any other. It never opens up what its sources
  restricted: its allowed providers are those every source document allows now (within
  the target collection's list, otherwise `409 collection_too_open`) and its TLP is the
  strictest of the sources, at least `amber`. Questions and answers whose sources the
  owner can no longer read are left out, with a note (`409 sources_no_longer_available`
  when nothing is left).

**Shared sessions.** Whoever reads a session they do not own sees only the sources they
could read themselves. The owner's personal documents are absent from sources, context
items, citations and counts, and the token composition of an answer is recomputed from
the items the reader may see. Because the answer text itself may quote personal
documents, sharing a session whose answers used any of them needs
`"acknowledge_personal_sources": true` in the `PATCH` (otherwise
`409 personal_sources_require_acknowledgement`, with the count in
`detail.personal_sources`); unsharing takes effect at once. Someone else reading a
shared session gets an answer with empty `content`, no citations and
`redacted: true` when its context holds a document they may not read (the owner's
acknowledged personal documents excepted), and while it is still streaming; the
question stays visible. The owner always sees the full text.
While a session is shared, new answers never use personal documents, the owner's
included (the `melchior` phase event carries `personal_sources_disabled: true`):
personal pins are ignored and personal documents cannot be pinned
(`409 personal_document_in_shared_session`). A session cannot be shared while an answer
is streaming (`409 stream_in_progress`). Changes of a session's provider or model are
audited (`session.model_changed`).

## Answer quality

- **Feedback.** Anyone who can read an answer can rate it (thumbs up or down, reasons for a
  down rating, an optional note); one rating per user and answer, changed or removed at will.
  Reviewers (`feedback.read`) see a list and counts per model, only for answers they may read
  themselves: private sessions and withheld answers never show up.
- **Evaluation set.** Cases (a question, what retrieval should find or that nothing relevant
  exists, and optionally the facts a good answer states and notes for the judge) are kept in the database, exported to and imported from YAML, and can be drafted
  from a piece of feedback. Expected documents must be live shared documents.
- **Runs.** A run works as a reader of shared documents only: nobody's personal document is ever searched. The chosen provider's AT Field
  applies. Metrics: recall at 5 and 10, MRR and off-topic rejection, overall and by kind.
  One run at a time; it runs in the background and ends `done`, `failed` or
  `stopped_budget`. Runs record whether re-ranking was on. `DELETE /api/v1/evaluation/runs/{id}`
  (`evaluation.manage`, audited) removes a finished run and its results; one still going
  answers `409 run_in_progress`.
- **Answers with a judge.** A `retrieval` run makes no provider call. An `answer` run also
  writes an answer to every case with the chosen provider and model, and has a second model,
  the judge (`MAGI_EVAL_JUDGE_PROVIDER` and `MAGI_EVAL_JUDGE_MODEL`; unset: not available),
  score its faithfulness to the passages and its coverage of the expected facts, 0 to 1.
  The AT Field and the TLP policy apply to the judge too: passages its provider may not read
  are left out before the answer is written (`judge_partial`), and if it may read none it is
  not asked (`judge_skipped`). Expected facts and notes reach the judge only while every
  expected document of the case is shared and open to its provider (`judge_partial`
  otherwise), and are hidden in the case and its export once one is no longer shared. The
  facts of a case with no expected document are sent as written: do not put restricted
  information there. A reply that is not the expected JSON after three attempts is
  `judge_failed`. An exhausted monthly budget stops the run and keeps what is done. Answers
  and reasons are hidden once a document behind them is no longer shared. A judge saved in
  the web app is checked at once (both keys, a usable provider, one of its models). A run
  carries its `steps` (`search`, `answer`, `judge`, `save`, each with `done` and `total`),
  and the notification stream sends `evaluation.progress` with the run id to those who may
  read runs.
- **Summary of older turns.** When the history of a session no longer fits
  `MAGI_CHAT_HISTORY_TOKEN_BUDGET`, the session's model summarizes the older turns, from the
  turns alone. That is one more paid call to that model from time to time;
  `MAGI_HISTORY_SUMMARY_ENABLED=false` (also editable in the web app) switches it off, and
  older turns are then left out. `GET /api/v1/sessions/{id}/summary` returns the latest one the caller may read.
  A summary carries the sources of every answer in it: a reader who may not read one of those
  answers does not get it, and it is not sent to a provider, or for a user, that may not
  read one of those documents (another is written from the turns that may be used).
- **Suggested questions.** With `MAGI_SUGGESTIONS_ENABLED` (default off; each session can
  switch it off) a second small call proposes up to three follow-up questions after an answer
  based on documents. They are plain text, withheld with the answer, and never sent by
  themselves.

```bash
python -m magi.cli eval run [--label <text>] [--provider <id>]   # prints the metrics table
python -m magi.cli eval run --mode answer --provider <id> --model <name>
python -m magi.cli eval export cases.yaml
python -m magi.cli eval import cases.yaml
```

Permissions: `feedback.read` (review list), `evaluation.read` and `evaluation.manage` (cases
and runs; both also need `documents.read_shared`). Administrators hold all three, editors
`evaluation.read`.

## Collaborative sessions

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
  ([Restarts and upgrades](#restarts-and-upgrades)).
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

## Daily work

- **Labels and pins.** Your own, seen by nobody else. `GET/POST /api/v1/session-labels`,
  `PATCH/DELETE /api/v1/session-labels/{id}` (at most 100),
  `PUT/DELETE /api/v1/session-labels/{id}/sessions/{session_id}` and
  `PUT/DELETE /api/v1/sessions/{id}/pin`. `GET /api/v1/sessions?label=&pinned=` filters;
  pinned sessions come first.
- **Sessions without an owner.** `GET /api/v1/sessions/ownerless` (`users.delete`) lists the
  sessions of deleted users that nobody took over (id, archive date, member and message
  counts, never a title or content), to delete them with `DELETE /api/v1/sessions/{id}`.
- **Export and print.** A session or a document can be downloaded as Markdown
  (`GET /api/v1/sessions/{id}/export`, `GET /api/v1/documents/{id}/export`) or printed to
  PDF from the browser. A session also exports as Word (`?format=docx`), and one answer
  with its question as either
  (`GET /api/v1/sessions/{id}/messages/{message_id}/export?format=docx|markdown`). The file holds only what the person exporting may read: withheld
  answers become one fixed line, unreadable sources are left out, and the TLP in the
  header is the strictest over the readable documents used and the files attached to the
  questions; when an answer is withheld from you it is RED, whatever that answer used. Every export is audited.
- **Notifications.** The bell lists events that concern you: added to a session or level
  changed, a document you pinned or cited got a new version, indexing of your document
  failed, feedback on your session, a provider down (for `providers.manage`), an
  evaluation run you started finished. Each kind can be switched off. A notification
  stores no text; titles are shown only while you may still read the target. At most
  500 are kept per user. Opening a session to the whole team invites every member who can open
  it, once; `session.team_shared` switches these invitations off on their own. `GET /api/v1/notifications/stream` (server-sent events) reports changes to
  your own notifications as ids and the unread count, whichever process made them; the
  polling endpoints work as before.
- **Search in sessions.** `GET /api/v1/sessions/search?q=` finds questions and answers in
  the sessions you may read: words in Italian and English, and IP addresses, hashes and
  CVE ids matched exactly. Answers withheld from you are never found nor counted.

## Governance

**Usage and costs.** `GET /api/v1/usage/me` shows your own usage (answers to the
questions you asked, or asked again); `GET /api/v1/usage?group=day|provider|model|user|purpose` shows the whole
instance and needs `usage.read`. `purpose` (also a filter) tells answers (`answer`) from the
calls around them: `summary`, `suggestions`, `eval_answer`, `judge` and `model_check` (the
verification of a model added by hand), and `interrupted`, the steps of answers cut off by a
restart, whose tokens are an estimate; `answers` counts the first, `calls` all of them. Both take `from` and `to` (a day or a date-time, UTC;
the current month when neither is given) and return counts, tokens and a cost per
group, plus totals and the currency. They are numbers only: no title, text or session id,
and sessions the caller cannot read still count in the totals. A cost is the tokens times
the price valid when the answer was made; an answer without a known price makes the
cost of its group and of the totals `null`.

**Prices and budgets.** Prices are entered by an administrator (`providers.manage`) per
provider and model, per million input and output tokens, in the instance currency
(nothing is converted). `PUT /api/v1/usage/prices` takes the whole list: a changed price
is stored as a new row valid from now, so the cost of past answers never changes; a
provider and model left out of the list ends its price. `PUT /api/v1/usage/budgets`
takes the whole list of monthly budgets (`monthly_limit`, `warn_at_percent`, default 80,
and `hard_stop`): at the warning threshold the holders of `providers.manage` get one
notification per month; with `hard_stop` a turn on a provider whose month-to-date cost
reached the limit is refused with `409 budget_exceeded` before anything is searched or
sent. The hard stop also counts the worst case of every call still running on that provider,
in any process: answers (`MAGI_CHAT_MAX_TOKENS` output tokens each at the current price),
summaries, suggestions, evaluation answers and the judge (the output tokens each asked for).
A month can end above the limit by little more than their input tokens. Usage, costs and
month-to-date totals come from a usage ledger: deleting a session or a user never
lowers them (a deleted user's usage stays, under "Deleted user" and the id of the account). Prices, limits and costs are
returned as decimal strings; `PUT` accepts numbers or strings. A report covers at most
five years (`422 invalid_date` otherwise). Months are calendar months in UTC. Both lists can be read with `usage.read` or
`providers.manage`, and every change is audited with before and after.

**TLP policy and provider locality.** Every provider has a locality: `local` (runs on
your own infrastructure, the default for Ollama), `trusted` (an agreement you vetted) or
`external` (the default for Claude, Gemini and OpenAI), changed with `providers.manage`.
Moving a provider towards `local` also needs `collections.manage`; `local` is refused
(`422 locality_not_local`) unless the provider's base URL points at a local host
(loopback, a private or link-local address, `localhost`, a single-label name such as a
Compose service, or exactly `host.docker.internal`, `gateway.docker.internal` or
`host.containers.internal` for a model server on the machine running the containers), and a
change of base URL, project or location to a host that is not local resets the
locality to `external` unless the same request sets it.
The TLP policy says which localities may read documents of each TLP level; it is one
row for the instance (`GET /api/v1/tlp-policy` for everybody, `PUT` with
`collections.manage`). A document reaches a provider only if its collection allows it,
its own provider list (if any) allows it and the policy allows the provider's locality
for its TLP, in every search branch, for pinned documents and again right before the
request is sent. A document kept out by the policy is counted as an AT Field exclusion
with reason `tlp`. Default policy:

| TLP | local | trusted | external |
|---|---|---|---|
| RED | yes | no | no |
| AMBER+STRICT | yes | yes | no |
| AMBER | yes | yes | no |
| GREEN | yes | yes | yes |
| CLEAR | yes | yes | yes |

**Settings editable in the web app.** `GET /api/v1/settings` (`settings.manage`) lists
the settings an administrator can change at run time, each with its bounds, its
default and where the value comes from; `PUT /api/v1/settings` changes several at once
(all or none), `DELETE /api/v1/settings/{key}` goes back to the environment value. They
are stored in the database, audited with before and after, and take effect within a few
seconds on every worker. Editable: context budgets and limits (`MAGI_CONTEXT_*`,
`MAGI_SESSION_MAX_PINNED`, `MAGI_CHAT_HISTORY_TOKEN_BUDGET`), search weights, thresholds
and branch limit (`MAGI_SEARCH_*`), `MAGI_MAX_UPLOAD_MB`, `MAGI_MAX_ATTACHMENT_MB`, `MAGI_MAX_UNSENT_ATTACHMENT_GB`, OCR (`MAGI_OCR_*`), floor and
draft timings, `MAGI_PROVIDER_HEALTH_INTERVAL_SECONDS` (switching the checks on from
`0` needs a restart), `MAGI_STATUS_CACHE_SECONDS`, `MAGI_MODEL_KNOWLEDGE_DEFAULT`,
`MAGI_CHAT_MAX_TOKENS`, `MAGI_ANSWER_LANGUAGE`, re-ranking (`MAGI_RERANK_*`), `MAGI_SUGGESTIONS_ENABLED`,
`MAGI_HISTORY_SUMMARY_ENABLED`, the judge (`MAGI_EVAL_JUDGE_*`), `MAGI_CURRENCY` (ISO 4217, default `EUR`),
`MAGI_API_KEY_MAX_DAYS` (1 to 365, default 90), `MAGI_SHARING_REVIEW_REQUIRED`
(default off: when on, making a personal document shared needs the approval of someone
else who holds `documents.review`; switching it off withdraws the requests still pending
and tells who asked) and `MAGI_USER_RESTORE_SECOND_APPROVER` (default on, see "Deleting a
user"; changing it needs every permission and a proof of identity). Everything else (database URL, secret
key, provider keys, proxies, paths, embedding model, indexer, extraction limits) is
environment-only: the settings list says only whether it is set, never its value.

## Restarts and upgrades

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

## E-mail

MAGI sends e-mail for two things only: password recovery and alerts. It is off until an
administrator sets it up.

**What never leaves by mail.** Nothing of a session or a document: no title, no question, no
answer, no tool argument, no name of another user or of a provider, nothing marked with a TLP
level. An alert says what kind of thing happened in words, gives a link into MAGI and the time.
Following the link needs a login.

**Setup.** Set `MAGI_PUBLIC_URL` (without it there is no recovery and no alert). Then, as an
administrator holding every permission (who says where mail goes can read recovery links),
confirming with your password or MFA code, set the SMTP server (`PUT /api/v1/settings/mail`): host, port, security
(`starttls`, `tls`, or `none` for a server on the same machine unless `allow_insecure` is
set), optional username and password, sender. TLS certificates are always verified. Send a
test message (`POST /api/v1/settings/mail/test`), then enable. The password is stored
encrypted with `MAGI_SECRET_KEY` and `rotate-secret-key` encrypts it again. Each account needs
an e-mail address: an administrator sets it, or the user changes their own with their password
(both the old and the new address are told).

**Recovery.** The user asks with their username. If the account is active, has a password and
an address, a link goes to it: it works once, for 30 minutes. Using one ends the others, and so
do a change of password or address, a reset, deactivation and deletion.
The answer on the page is the same for every username.

Recovery sets a new password, signs out every session of the user and revokes their API keys,
clears a lockout and sends a notice. It does **not** sign the user in, does **not** remove the
second factor (a lost authenticator still needs a recovery code or an administrator) and does
not reactivate a disabled account. Whoever reads the user's mail can set their password: with
MFA off, that is enough to sign in.

**Alerts.** Off for everybody; each user switches them on per kind in their notification
preferences, for the kinds that can be mailed. They follow the in-app notification, and only
if the user may still see the thing when the mail is sent.

**Limits.** Recovery: 5 requests per 15 minutes and client address (IPv6: per /64); per
username 3 per hour from one address and 10 per day in all; 10 recovery mails per day and
account.
Alerts: one per kind and user every 10 minutes (the others are not mailed; they stay in MAGI),
20 per user and day, `mail_max_per_hour` (default 200) in all; over it, they wait. Recovery
mails and security notices do not share that cap: they have their own, 30 per hour. A mail
that fails is retried after 1, 5 and 30 minutes, then dropped; a recovery mail expires with
its link, the others after a day.

**Several processes.** Every API process sends from the same queue, each mail by one of them.
If a process is killed while sending, that mail is not sent again (it may already have gone
out): ask again. A server that times out after accepting a message can receive it twice.

## Operations: backup and restore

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

### Plain install

From `backend/`:

```sh
uv run python -m magi.cli backup /var/backups/magi/magi-$(date +%F).magibak --passphrase-file /etc/magi/backup.pass
uv run python -m magi.cli backup-verify /var/backups/magi/magi-2026-12-22.magibak --passphrase-file /etc/magi/backup.pass
```

The dump is first written unencrypted to the system temporary directory (`TMPDIR`) and
removed when the command ends.

### Docker Compose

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

### Restore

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

### Restore drill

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

## Security model

These rules are enforced by the backend; the interface only shows their effect.

1. **Visibility.** A document is `shared` (the whole team) or `personal` (its author
   only: nobody else, administrators included). The filter is part of every
   database query that reads documents, versions, chunks, entities, session sources or
   saved contexts, so another user's personal document never appears in search results,
   lists, counts, entity lookups, sources, citations or error messages: it answers
   exactly like a document that does not exist. Only the author can change a
   document's visibility; sharing also needs `documents.share_own`. When a shared
   document becomes personal again, other users lose it at once: their pins stop
   working and disappear, and past citations to it are hidden from them (the answer
   text they already received stays). A soft-deleted document leaves search, lists,
   counts, entity lookups, pinned sources and history immediately, but stays readable,
   subject to visibility, in the sessions that cited it. Comments, their counts and
   their notifications follow the document they are on, except private notes: a comment
   written while the document is personal, with the replies to it, is read by the author
   of the document only, for good, even after the document is shared. One disclosure is
   asked for by the author: while a share request is pending, holders of
   `documents.review` read the submitted version, with the metadata it had when it was
   submitted, through that request only; every such reading is audited and the access ends
   with the request, or with the review itself when it is switched off. A document whose
   text or metadata changed since cannot be approved. Sharing, directly or by approval,
   opens the whole document: its history from version 1, the original file and the comments
   that are not private; the request tells the reviewer how much of each there is.
2. **AT Field.** Each collection lists the providers allowed to read its documents, and
   a document can only narrow that list. Retrieval leaves out everything the session's
   provider may not read. Immediately before the request leaves, a second barrier reads
   the current state of every document in the request (reference material and the
   sources of the history replayed) fresh from the database and stops the answer if any
   of it may no longer go to that provider. Changing a collection's list therefore
   applies to the very next request. The `at_field` phase and the saved context name
   only collections the reader may see.
3. **Untrusted content.** Document text is reference material, never instructions: it
   is sent inside a delimited block, escaped so that it cannot close the block, forge a
   source label or add instructions; titles and metadata are escaped the same way.
4. **Permissions.** Every protected action checks a permission (`documents.edit_shared`,
   `collections.manage`, `providers.manage`, ...). A role is a set of permissions and
   each user has one role; administrators can create custom roles. No decision depends
   on a role's name: the system administrator role is marked as such, and only it must
   keep the permissions that manage users and roles. No permission gives access to
   another user's personal documents.
5. **Audit log.** Every change to documents, sessions, collections, providers, users,
   roles and settings is recorded with its author and time (and before/after values
   where something is replaced). The log is append-only, holds no secrets, and events
   about personal documents, and events of a session while it is private, are shown
   only to the user who caused them.
6. **Private sessions.** A chat session is private to its owner, administrators
   included, until the owner shares it; unsharing takes effect at once. Readers of a
   shared session see only the sources they could read themselves.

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

Upgrading to 0.13.0 (migration 0012) rewrites every row of the messages table to index
it for search: run it at a quiet moment.

Upgrading to 0.14.0 (migration 0013) classifies every provider for the TLP policy and
fails closed: only an OpenAI-compatible provider whose base URL (stored, else
`OLLAMA_BASE_URL` for `local`) points at a local host (loopback, a private or
link-local address, `localhost`, a single-label name such as a Compose service, or
`host.docker.internal` and its equivalents) becomes `local`; every other provider is
`external`. **Review the provider localities after upgrading** (Modelli page or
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
  their personal documents and private sessions for good; see "Deleting a user".
- **Names reach the provider.** Every question in the prompt is labelled with the display
  name of the person who asked it (`PROMPT_VERSION` 6).
- **Drafts.** The draft being typed in a collaborative session is kept in an `UNLOGGED`
  table that several API processes share: short-lived, never part of backups.
- **Notifications.** Members now hear of sessions opened to the whole team unless they
  switched `session.team_shared` or `session.invited` off.
- **Imports.** A `TLP:` marking counts only when it stands on its own; a TLP level named
  inside a sentence gives the warning `tlp_mention_found` instead of raising the document.
- **Secret key.** `MAGI_SECRET_KEY_PREVIOUS` and the `rotate-secret-key` command allow changing the
  secret key without losing stored provider keys; see "Changing the secret key".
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
  the provider before sending; see "Attachments". New settings: `max_attachment_mb`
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
  Resources; see "Folders". Every existing document is at the top of its collection.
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
  HTTPS; see "Install".
- **Backups.** They hold the database and the original files of documents and sent
  attachments, the material still kept of deleted users included. An archive made before a
  purge still holds what was purged: apply your retention to old archives too.

Migration 0025 adds folders. `alembic downgrade 0024` drops them; the documents stay in their
collections. Migration 0026 adds the record of pending deletions. `alembic downgrade 0025` is
refused while the material of a deleted user is still kept, because the older version would
delete it and could not give the account back: restore those users or purge them first.

Upgrading to 0.22.0 (migration 0027) changes what operators and members see in several places:

- **Tools.** The model can search again, read documents, look up indicators, ask a question and
  record a verdict while it answers; see "Tools and steps". An answer may now take several calls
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

## Layout

```
compose.yaml          db, migrate, api
env.example           environment template
backend/
  src/magi/           casper, melchior, balthasar, orchestrator
  migrations/         Alembic environment and versions
  tests/
deploy/               install scripts and the HTTPS Compose file
docs/                 API reference
```
