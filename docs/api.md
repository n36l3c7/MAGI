# MAGI HTTP API

The reference of what the API does today. Request and response schemas are in the OpenAPI
document served at `/openapi.json` (interactive page at `/docs`).

## Conventions

### Prefix and versioning

Every route lives under `/api/v1`, except the two health probes under `/health`. The version
of the application is in `GET /health`.

### Authentication

- **Cookie** (the web application): `POST /api/v1/auth/login` with `{"username", "password",
  "transport": "cookie"}` sets the `magi_session` cookie (`HttpOnly`, `SameSite=Strict`,
  `Secure` outside development).
- **Bearer token:** with the other transport the login answers `token`, to send as
  `Authorization: Bearer <token>`.
- **Personal API key:** `Authorization: Bearer magi_<id>_<secret>`. A key has its own scopes,
  narrowed to what its owner holds, and never carries `users.manage`, `users.delete`,
  `roles.manage`, `providers.manage`, `settings.manage`, `collections.manage`, `audit.read`,
  `sessions.autonomy`, `sessions.tools.approve`, `integrations.manage`, `documents.review` or
  `comments.moderate`. Some routes refuse any key (`403 not_allowed_with_api_key`): the "Key" column.

A login may answer a `state` other than `full`: with `mfa_pending` only
`/auth/mfa/verify` and logout work; while a password change or an MFA enrolment is required
only the `/auth` routes do (`403` with the reason as `code`).

### CSRF

A request authenticated by the cookie that is not `GET`, `HEAD` or `OPTIONS` must carry the
header `X-MAGI-CSRF: 1` (`403 csrf_header_required`). Bearer requests do not need it.

### Bodies

JSON, except uploads (`multipart/form-data`) and the YAML import of evaluation cases. Unknown
fields in a JSON body are refused. `PATCH` changes only the fields sent.

### Ids, dates, numbers

- Ids are UUIDs. Providers have a short text id (`claude`, `local`); a model id is free text
  and may contain `/`.
- Date-times are ISO 8601 with a time zone, in UTC. The filters `from`, `to` and `since` take
  a date (`2026-12-01`, the whole day) or a date-time, both ends included
  (`422 invalid_date`).
- Money amounts are decimal strings.

### Pagination

Long lists take `limit` (default 50, at most 200) and `offset`, and answer
`{"items": [...], "total", "limit", "offset"}`. Exceptions:

- other defaults or maxima: notifications (20, at most 100), session search (20, at most 50),
  status history (100, at most 500), related documents (10, at most 50), mentionable users
  (20, at most 20);
- `items` and `total` without `limit` and `offset` in the answer: feedback, session search,
  entity search, notifications (plus `unread`), evaluation runs (plus `judge`), status history
  (no `offset` either);
- `limit` (default 200, at most 500) and `offset`, answered with `items` and `total`: API
  keys, evaluation cases;
- not paginated, an object with `items`: folder tree (at most 5000 folders in a collection,
  `409 too_many_folders`), usage, prices, budgets, document entities, answer entities;
- not paginated, a bare array: collections, providers, models, members, labels, sources,
  unsent attachments, turn variants, entity types, feedback summary.

### Errors

`{"detail": {"code": "...", "message": "..."}}`: `code` is stable and meant for programs,
`message` is English text. Some codes add fields to `detail` (`holder_id` for `floor_taken`,
`attachment_ids` for attachment refusals, `personal_sources` when sharing needs an
acknowledgement, `last` for a provider test made too soon).

- A request that does not match the schema answers `422` with `detail` as a list of
  `{"type", "loc", "msg"}`; submitted values are never echoed.
- An unknown path or method answers `{"detail": "Not Found"}` (or `"Method Not Allowed"`).
- `401 not_authenticated`, `403 permission_denied`. Something the caller may not see answers
  `404`, like something that does not exist.

### Status codes

`200` for reads and changes, `201` when a resource is created, `202` for work started in the
background (evaluation runs, reindex), `204` for changes with nothing to return. Asking a
question answers `200` with a stream.

### Rate limits

| Limit | Answer |
|---|---|
| 5 wrong passwords or codes lock the account for 15 minutes | the usual refusal of a login |
| Password recovery: 5 requests per 15 minutes and address; per username 3 per hour from one address and 10 per day from anywhere; 10 recovery mails per day and account. An IPv6 address counts as its /64 | `429 too_many_requests`, `Retry-After` for the address; the usual `202`, and nothing sent, for the others |
| `recovery/check` and `recovery/complete`: 20 per 15 minutes and address, each counting both | `429 too_many_requests`, `Retry-After` |
| Test e-mail: 5 per 10 minutes and administrator | `429 too_many_requests`, `Retry-After` |
| 20 failed API key authentications per minute and address | `429 too_many_requests`, `Retry-After` |
| Answers streaming at once per user (`MAGI_CHAT_MAX_STREAMS_PER_USER`, 3) | `429 too_many_streams` |
| Live streams per user and process (`MAGI_LIVE_MAX_STREAMS_PER_USER`, 12) | `429 too_many_live_streams` |
| Drafts sent too often | `429` |
| Uploads of attachments waiting at once | `429 too_many_uploads` |
| Provider test within 5 seconds of the last | `429 too_many_requests`, `Retry-After` |
| Playbook routes of Nik: 240 requests a minute per key, of which 20 that start or ask | `429 too_many_requests`, `Retry-After` |
| Upload size (`max_upload_mb`, `max_attachment_mb`) | `413 file_too_large` |

The counters are kept in memory, per API process.

### Server-Sent Events

Frames are `event: <name>` and one `data:` line of JSON; comment lines keep the connection
alive. Errors before the stream starts are ordinary HTTP errors. A client that reconnects gets
the current state again; there is no `Last-Event-ID` replay.

| Route | Events |
|---|---|
| `POST .../messages`, `.../regenerate`, `.../edit`, `.../compare`, `.../continue` | `phase`, `delta`, `reset`, `step`, `tool_call`, `tool_result`, `confirmation_wanted`, `confirmation_decided`, `question`, `question_answered`, `verdict`, `limit`, `done`, `error` |
| `GET /api/v1/sessions/{session_id}/events` | `presence`, `floor`, `draft`, `session`, `message`, `answer.started`, `answer.phase`, `answer.delta`, `answer.reset`, `answer.step`, `answer.tool_call`, `answer.tool_result`, `answer.confirmation_wanted`, `answer.confirmation_decided`, `answer.question`, `answer.question_answered`, `answer.verdict`, `answer.limit`, `answer.snapshot`, `answer.withheld`, `answer.suggestions`, `answer.error`, `answer.done`, `revoked` |
| `GET /api/v1/notifications/stream` | `notifications.sync`, `notifications.created`, `notifications.read`, `notifications.deleted`, `evaluation.progress`, `revoked` |

An answer that uses tools is a run of steps, one model call each. `reset` starts the text
again: what the last step writes is the answer. The events about calls carry the call as
`.../steps` shows it to that reader, without its result; a run that waits for a person keeps
its stream open. `verdict` says with `current` whether that verdict stands. A confirmation may
be wanted twice for one call: the tool changed after the first.

Closing the connection of an asking request does not stop the answer: use `.../stop`. A stream
that ends without `done` or `error` says nothing of the answer: the server may be restarting, and
the answer goes on afterwards. Read it from the live channel or from `.../messages`.

## Stability

Until 1.0.0 routes and shapes may change between minor versions. From 1.0.0 on, routes under
`/api/v1` change only compatibly: new routes, new optional parameters and new response fields
may appear, and clients must ignore fields, events and error codes they do not know. Anything
incompatible goes under a new prefix.

## Routes

Paths are complete. Permission: the one the route checks; the finer rules (whose document,
whose session, which level) are checked on top. "signed in" is any account with a full
session; "read" is `documents.read_shared` or `documents.write_own`; "edit" is
`documents.write_own` (own documents) or `documents.edit_shared` (shared ones). "Key" says
whether a personal API key may call the route (its scopes still apply).


### Health

| Method | Path | Permission | Key | What it does |
|---|---|---|---|---|
| GET | `/health` | public | - | Liveness and version. |
| GET | `/health/ready` | public | - | Readiness: 200, or 503 while the database is unreachable. |

### Authentication

| Method | Path | Permission | Key | What it does |
|---|---|---|---|---|
| GET | `/api/v1/auth/bootstrap` | public | no | First run: `{"needed": true}` while there is no user at all (disabled and deleted accounts count). |
| POST | `/api/v1/auth/bootstrap` | public | no | First run: `{"username", "display_name", "password"}` creates the administrator (`201 {"username"}`), signing nobody in. `409 already_set_up` once any user exists; `403 host_not_allowed` when the `Host` is not `localhost`, an IP address or the host of `MAGI_PUBLIC_URL` (DNS rebinding); `400 password_policy`. |
| POST | `/api/v1/auth/login` | public | no | Sign in with username and password. |
| POST | `/api/v1/auth/mfa/verify` | pending MFA | no | Complete a login with a code or a recovery code. |
| POST | `/api/v1/auth/logout` | login session | no | End the current login session. |
| PATCH | `/api/v1/auth/me` | signed in | no | Change one's e-mail address: `{"email", "current_password"}`. |
| POST | `/api/v1/auth/recovery` | public | no | Ask for a password recovery link by e-mail. |
| POST | `/api/v1/auth/recovery/check` | public | no | Whether a recovery link still works. |
| POST | `/api/v1/auth/recovery/complete` | public | no | Set a new password with a recovery link. |
| GET | `/api/v1/auth/me` | signed in (restricted too) | no | The caller, their permissions and restrictions, and the instance settings the application needs (steps of an answer included). `nik_origin`: `scheme://host[:port]` of the Nik in use, null when there is none or the login is restricted. |
| PUT | `/api/v1/auth/me/instructions` | signed in | no | Set one's personal instructions. |
| PUT | `/api/v1/auth/me/preferences` | signed in | no | Set one's preferences. |
| POST | `/api/v1/auth/password` | signed in (restricted too) | no | Change one's password. |
| POST | `/api/v1/auth/mfa/enroll` | signed in (restricted too) | no | Start a TOTP enrolment. |
| POST | `/api/v1/auth/mfa/confirm` | signed in (restricted too) | no | Confirm the enrolment; returns recovery codes. |
| POST | `/api/v1/auth/mfa/disable` | signed in (restricted too) | no | Switch TOTP off. |
| POST | `/api/v1/auth/mfa/recovery-codes` | signed in (restricted too) | no | New recovery codes. |

#### E-mail address and password recovery

`PATCH /api/v1/auth/me` with `{"email": "a@example.org" | null, "current_password": "..."}`,
both required (`null` removes the address). It answers the user as in `GET /auth/me`
(`user`). `400 invalid_password` (counts toward the lockout), `401 not_authenticated` if the login was ended meanwhile, `422` for a bad address. When
the address changes, the old and the new one are sent a notice and pending recovery links stop
working; the same happens when an administrator changes it.

An administrator does not change their own address or reset their own password through
`/users`: `PATCH /api/v1/users/{own id}` with another `email`, and
`POST /api/v1/users/{own id}/reset-password`, answer `403 use_your_profile` (use
`PATCH /auth/me` and `POST /auth/password`).

`POST /api/v1/auth/recovery` with `{"username": "..."}` (1 to 320 characters) always answers
`202 {"accepted": true}`, whether or not the account exists, is active, has an address, or
mail is set up. `429 too_many_requests` only for the client address.

The link in the mail is `<MAGI_PUBLIC_URL>/recover#token=<token>`: the web application reads
the token from the fragment and sends it in a body. It works once, for 30 minutes. A later
request does not end it; using any link of the account ends all of them, as do a change of
password or address, a password reset, deactivation, deletion and restore.

`POST /api/v1/auth/recovery/check` with `{"token": "..."}` answers `200 {"valid": true}`, or
`400 recovery_invalid` (one code for unknown, used, ended, expired, and an account that is
disabled).

`POST /api/v1/auth/recovery/complete` with `{"token": "...", "new_password": "..."}` answers
`204`. `400 recovery_invalid`; `400 password_policy` (the link stays usable). The password is
set, every login session and API key of the user is revoked, the lockout is cleared, MFA stays
as it is and nobody is signed in: the user signs in next.

### API keys

| Method | Path | Permission | Key | What it does |
|---|---|---|---|---|
| GET | `/api/v1/api-keys` | signed in | no | One's own keys and the limits of new ones. |
| POST | `/api/v1/api-keys` | api_keys.use | no | Create a key; the only answer that holds it. |
| DELETE | `/api/v1/api-keys/{key_id}` | signed in | no | Revoke one's own key. |

### Users

| Method | Path | Permission | Key | What it does |
|---|---|---|---|---|
| GET | `/api/v1/users` | users.manage | no | List users. |
| POST | `/api/v1/users` | users.manage | no | Create a user with a temporary password (body: password or MFA code too, for a role that manages users). |
| GET | `/api/v1/users/{user_id}` | users.manage | no | One user. |
| PATCH | `/api/v1/users/{user_id}` | users.manage | no | Change name, role, state. |
| DELETE | `/api/v1/users/{user_id}` | users.delete | no | Delete an account (body: password or MFA code). |
| GET | `/api/v1/users/{user_id}/deletion-preview` | users.delete | no | What a deletion keeps and ends. |
| POST | `/api/v1/users/{user_id}/reset-password` | users.manage | no | Set a temporary password (body: password or MFA code too, over who manages users). |
| POST | `/api/v1/users/{user_id}/reset-mfa` | users.manage | no | Remove the second factor (body: password or MFA code, over who manages users). |
| GET | `/api/v1/users/{user_id}/api-keys` | users.manage | no | A user's keys. |
| DELETE | `/api/v1/users/{user_id}/api-keys/{key_id}` | users.manage | no | Revoke a user's key. |
| GET | `/api/v1/users/deletions` | users.manage | no | Deleted users whose material is still kept. |
| GET | `/api/v1/users/deletions/{user_id}/items` | users.manage | no | Titles, sizes and dates of what is kept (within one's own permissions). |
| POST | `/api/v1/users/deletions/{user_id}/restore` | users.manage | no | Ask to give the account back (body: password or MFA code). |
| DELETE | `/api/v1/users/deletions/{user_id}/restore-request` | users.manage | no | Withdraw one's own request. |
| POST | `/api/v1/users/deletions/{user_id}/restore-request/approve` | users.manage | no | Restore it; another person than who asked (body: password or MFA code too). |
| POST | `/api/v1/users/deletions/{user_id}/restore-request/reject` | users.manage | no | Refuse the request; another person than who asked (body: password or MFA code too). |
| DELETE | `/api/v1/users/deletions/{user_id}` | users.manage | no | Purge now (body: password or MFA code). |

**Proof of identity over who manages users.** These need the caller's `current_password`, or
`mfa_code` when MFA applies to them, in the body beside the rest, when the role involved holds
`users.manage`:

- `POST /users` (the role given);
- `PATCH /users/{id}`: a `role_id` that makes the user hold it, who did not; `is_active: true`
  for a disabled user who holds it; a new `email` for one who does (`null` needs none);
- `POST /users/{id}/reset-password` and `POST /users/{id}/reset-mfa` (the role of the user; the
  body of `reset-mfa` is otherwise optional);
- `POST /roles` with it, and `PATCH /roles/{id}` when the role gains it.

`403` `invalid_password`
(missing or wrong; a wrong one counts toward the lockout), `mfa_code_required`,
`invalid_mfa_code`. Over anybody else nothing changes, and a proof sent is ignored. A code is
used up also when the request then fails for another reason.

#### Restoring a deleted user

Every route here needs a login, `users.manage` and every permission of the deleted user's role
and of the role asked for (`403 insufficient_privilege`); an API key gets `403
not_allowed_with_api_key`. All but the withdrawal take `current_password`, or `mfa_code` when MFA
applies to the caller (`403` `invalid_password`, `mfa_code_required`, `invalid_mfa_code`).

1. `POST /users/deletions/{id}/restore` with optional `username` and `role_id`. It answers `202`
   `{"request": {...}, "second_approver_available": true}`. False means that nobody else could
   approve now. With `user_restore_second_approver` off it restores at once and answers `200`
   `{"user": {...}, "temporary_password": "..."}`.
2. A different person sends `request_id` (the request they were shown) to
   `.../restore-request/approve`: `200` with `user` and `temporary_password`, this once and only
   to them; or to `.../restore-request/reject`, with an optional `reason` (at most 500): `204`.
   Who asked may instead `DELETE .../restore-request`: `204`.

A request expires after 72 hours, or with the kept material if that comes first.

| Status | Code | When |
|---|---|---|
| 403 | `second_person_needed` | Who asked tries to approve or reject. |
| 403 | `not_your_request` | Somebody else, who could decide on it, tries to withdraw. |
| 404 | `restore_request_not_found` | No request is waiting (decided, withdrawn, expired), or the caller may not know. |
| 404 | `user_deletion_not_found` | Already restored or purged. |
| 409 | `restore_request_pending` | There is one already. |
| 409 | `restore_request_changed` | `request_id` is not the one waiting. |
| 409 | `restore_request_expired` | Too late; it is closed now. |
| 409 | `restore_request_void` | Who asked lost the right to, or the role was deleted; it is closed now. |
| 409 | `username_taken` | Withdraw, and ask with another `username`. |

`GET /users/deletions` adds to each entry `restore_needs_approval`, `second_approver_available`,
`restore_request` (with `mine` and `may_decide`) and `restore_rejection` (the last one, with its
reason). The last three are `null` for a user the caller could not restore.

Before, `restore` took the new `password` and answered the user. A `password` is now refused with
`422`.

### Roles

| Method | Path | Permission | Key | What it does |
|---|---|---|---|---|
| GET | `/api/v1/permissions` | roles.manage | no | Every permission. |
| GET | `/api/v1/roles` | roles.manage or users.manage | no | Roles (brief without roles.manage). |
| POST | `/api/v1/roles` | roles.manage | no | Create a role (body: password or MFA code too, if it holds `users.manage`). |
| GET | `/api/v1/roles/{role_id}` | roles.manage | no | One role. |
| PATCH | `/api/v1/roles/{role_id}` | roles.manage | no | Change a role (body: password or MFA code too, if it gains `users.manage`). |
| DELETE | `/api/v1/roles/{role_id}` | roles.manage | no | Delete a role. |

### Settings and policy

| Method | Path | Permission | Key | What it does |
|---|---|---|---|---|
| GET | `/api/v1/settings/security` | settings.manage | no | Security settings (MFA requirement). |
| PUT | `/api/v1/settings/security` | settings.manage | no | Change them. |
| GET | `/api/v1/settings` | settings.manage | no | Instance settings. |
| PUT | `/api/v1/settings` | settings.manage | no | Change settings, all or nothing. |
| DELETE | `/api/v1/settings/{key}` | settings.manage | no | Back to the environment value. |
| GET | `/api/v1/settings/mail` | settings.manage | no | The SMTP server. |
| PUT | `/api/v1/settings/mail` | settings.manage | no | Change it (only the fields sent). |
| DELETE | `/api/v1/settings/mail/password` | settings.manage | no | Forget the SMTP password (`204`). |
| POST | `/api/v1/settings/mail/test` | settings.manage | no | Send a test message now. |
| GET | `/api/v1/tlp-policy` | signed in | yes | Which providers read which TLP level. |
| PUT | `/api/v1/tlp-policy` | collections.manage | no | Change the policy. |

`user_restore_second_approver` (default `true`: restoring a deleted user takes two people) is
guarded like the mail server below. A `PUT /api/v1/settings` that writes it, or
`DELETE /api/v1/settings/user_restore_second_approver`, needs every permission there is (`403
insufficient_privilege`) and the caller's `current_password` or `mfa_code` in the body, beside
the settings. Sent unchanged when it is already stored, it needs only `settings.manage`. A
change is notified to every other holder of `users.manage` (`user_restore.rule_changed`).

#### E-mail settings

`GET` and `PUT /api/v1/settings/mail` answer:

```json
{"enabled": false, "host": "", "port": 587, "security": "starttls", "allow_insecure": false,
 "username": null, "has_password": false, "from_address": "", "from_name": "MAGI",
 "timeout_seconds": 15, "public_url_set": false, "recovery_available": false}
```

`recovery_available` is true when mail is enabled with a host and a sender and
`MAGI_PUBLIC_URL` is set.

Whoever decides where mail goes can read a recovery link. So a `PUT` that changes `enabled`,
`host`, `port`, `security`, `allow_insecure`, `username`, `from_address` or sends `password`,
`DELETE /password` and `POST /test` need both:

- every permission there is, as to reset anybody's password: else `403 insufficient_privilege`;
- a fresh proof of identity, in the body: `mfa_code` (the caller's TOTP code) when MFA applies
  to them, `current_password` (the caller's own) otherwise, as for deleting a user. `403`
  `invalid_password` (missing or wrong; counts toward the lockout), `mfa_code_required`,
  `invalid_mfa_code`. A TOTP code is accepted once: ask for a new one for each request.

`DELETE /password` therefore takes a JSON body, `{"current_password"}` or `{"mfa_code"}`.
`from_name`, `timeout_seconds`, or guarded fields sent unchanged need only `settings.manage`.

`PUT` takes any of `enabled`, `host` (at most 253), `port` (1 to 65535), `security`
(`starttls`, `tls`, `none`), `allow_insecure`, `username` (`null` or `""` removes it),
`password` (write-only, 1 to 1024), `from_address` (plain ASCII address), `from_name` (at most
100), `timeout_seconds` (1 to 120). Values with control characters are refused. Errors, all
`422`:

- `insecure_not_allowed`: `none` towards a host that is not `localhost` or a loopback address,
  without `allow_insecure`;
- `mail_incomplete`: enabled without `host` or `from_address`;
- `password_required`: `host`, `port` or `security` changed while a password is stored, and
  none was sent;
- `null_not_allowed`: `null` for anything but `username`;
- a schema error (list form) for a bad value.

`POST /api/v1/settings/mail/test` with `{"to": "a@example.org", "current_password": "..."}`
(or `mfa_code`) sends a fixed message with the
stored settings, enabled or not, and answers `200`:

```json
{"ok": false, "recovery_available": false,
 "checks": [{"name": "connect", "ok": true, "error": null, "reply": null},
            {"name": "auth", "ok": false, "error": "auth_failed", "reply": "535 ..."}]}
```

`name` is `connect`, `tls`, `auth` or `send`. Only the stages tried are listed (`tls` not with
`none`, `auth` not without a username), the failed one last. `error`: `connect_failed`,
`timeout`, `tls_certificate`, `tls_failed`, `starttls_unsupported`, `auth_failed`,
`auth_unsupported`, `sender_refused`, `recipient_refused`, `message_refused`, `send_failed`.
`connect_failed` covers refused, silent and not an SMTP server alike; `timeout` is only for a
later stage. `reply` is the text of a valid SMTP reply (else `null`), cut at 200 characters:
untrusted, show it as text. Errors:
`409 mail_not_configured` (no host or sender), `409 password_unreadable` (the secret key
changed: enter it again), `422 invalid_address`, `429 too_many_requests`.

The instance setting `mail_max_per_hour` (group `system`, 1 to 5000, default 200) is in
`/api/v1/settings` like the others.

### Sessions

| Method | Path | Permission | Key | What it does |
|---|---|---|---|---|
| GET | `/api/v1/sessions` | sessions.use | yes | Sessions the caller may read, each with the verdict that stands (null when its answer is withheld from the caller) and, when it is about one, the `incident` (`number`, `severity`, `tlp`, `web_url`). |
| POST | `/api/v1/sessions` | sessions.use | yes | Create a session. |
| GET | `/api/v1/sessions/ownerless` | users.delete | no | Sessions of deleted users nobody took over (no content). |
| GET | `/api/v1/sessions/search` | sessions.use | yes | Search questions and answers. |
| GET | `/api/v1/sessions/{session_id}` | sessions.use | yes | One session, with its verdict like the list. Like the list, `step_limit` (the session's own, null for none) and `step_allowance` (the steps the next autonomous answer may take). |
| PATCH | `/api/v1/sessions/{session_id}` | sessions.use | yes | Change title, model, sharing, archive, autonomy (turning it on needs sessions.autonomy), `step_limit` (2 to 500 or null; needs sessions.autonomy; above the instance's `tool_steps_default` also settings.manage, else `403 step_limit_above_default`). |
| DELETE | `/api/v1/sessions/{session_id}` | sessions.use | yes | Delete (owner; ownerless ones need users.delete). |
| GET | `/api/v1/sessions/{session_id}/members` | sessions.use | yes | Members. |
| PUT | `/api/v1/sessions/{session_id}/members/{user_id}` | sessions.use | yes | Invite or change a level (owner). |
| DELETE | `/api/v1/sessions/{session_id}/members/{user_id}` | sessions.use | yes | Remove a member, or leave. |
| GET | `/api/v1/sessions/{session_id}/member-candidates` | sessions.use | yes | Users that can be invited (owner). |
| GET | `/api/v1/sessions/{session_id}/collections` | sessions.use | yes | Collections chosen for the session. |
| PUT | `/api/v1/sessions/{session_id}/collections` | sessions.use | yes | Choose them. |
| GET | `/api/v1/sessions/{session_id}/summary` | sessions.use | yes | Latest summary of older turns. |

### Labels, pins and templates

| Method | Path | Permission | Key | What it does |
|---|---|---|---|---|
| GET | `/api/v1/session-labels` | sessions.use | yes | One's labels. |
| POST | `/api/v1/session-labels` | sessions.use | yes | Create a label. |
| PATCH | `/api/v1/session-labels/{label_id}` | sessions.use | yes | Change a label. |
| DELETE | `/api/v1/session-labels/{label_id}` | sessions.use | yes | Delete a label. |
| PUT | `/api/v1/session-labels/{label_id}/sessions/{session_id}` | sessions.use | yes | Label a session. |
| DELETE | `/api/v1/session-labels/{label_id}/sessions/{session_id}` | sessions.use | yes | Remove the label from a session. |
| PUT | `/api/v1/sessions/{session_id}/pin` | sessions.use | yes | Pin a session. |
| DELETE | `/api/v1/sessions/{session_id}/pin` | sessions.use | yes | Unpin it. |
| GET | `/api/v1/session-templates` | sessions.use or templates.manage | yes | One's own and the shared templates. |
| POST | `/api/v1/session-templates` | sessions.use or templates.manage | yes | Create a template. |
| GET | `/api/v1/session-templates/{template_id}` | sessions.use or templates.manage | yes | One template. |
| PATCH | `/api/v1/session-templates/{template_id}` | sessions.use or templates.manage | yes | Change it. |
| DELETE | `/api/v1/session-templates/{template_id}` | sessions.use or templates.manage | yes | Delete it. |

### Messages

| Method | Path | Permission | Key | What it does |
|---|---|---|---|---|
| GET | `/api/v1/sessions/{session_id}/messages` | sessions.use | yes | Questions and answers. `resumed_at`: when the answer last went on after a restart. |
| POST | `/api/v1/sessions/{session_id}/messages` | sessions.use | yes | Ask; the answer streams (SSE). |
| GET | `/api/v1/sessions/{session_id}/messages/{message_id}/variants` | sessions.use | yes | Every variant of a turn. |
| POST | `/api/v1/sessions/{session_id}/messages/{message_id}/regenerate` | sessions.use | yes | Answer again (SSE). |
| POST | `/api/v1/sessions/{session_id}/messages/{message_id}/edit` | sessions.use | yes | Ask the last question again, edited (SSE). |
| POST | `/api/v1/sessions/{session_id}/messages/{message_id}/compare` | sessions.use | yes | Ask another model too (SSE). |
| POST | `/api/v1/sessions/{session_id}/messages/{message_id}/activate` | sessions.use | yes | Continue from a variant. |
| POST | `/api/v1/sessions/{session_id}/messages/{message_id}/stop` | sessions.use | yes | Stop a running answer. |
| POST | `/api/v1/sessions/{session_id}/messages/{message_id}/continue` | sessions.use | yes | Go on from the last answer (SSE): one a limit ended, with a new question; one a restart interrupted (`error_kind` `interrupted`), as the same answer, from its steps, for who asked it. For anybody else, or when it cannot be resumed, its question is asked again. `409 nothing_to_continue` otherwise. |
| GET | `/api/v1/sessions/{session_id}/messages/{message_id}/steps` | sessions.use | yes | Steps of an answer, with its tool calls and results. `interrupted`: the step was cut off by a restart, and the next one makes it again. |
| GET | `/api/v1/sessions/{session_id}/messages/{message_id}/steps/{step}/context` | sessions.use | yes | What the model was sent for one step. |
| PUT | `/api/v1/sessions/{session_id}/messages/{message_id}/feedback` | sessions.use | yes | Rate an answer. |
| DELETE | `/api/v1/sessions/{session_id}/messages/{message_id}/feedback` | sessions.use | yes | Withdraw the rating. |
| GET | `/api/v1/messages/{message_id}/context` | sessions.use | yes | The context an answer was built from. |
| GET | `/api/v1/messages/{message_id}/entities` | sessions.use | yes | Entities of an answer found in its sources. |

### Tools

| Method | Path | Permission | Key | What it does |
|---|---|---|---|---|
| GET | `/api/v1/tool-calls/pending` | sessions.use | yes | Calls that wait for the caller: confirmations and questions. |
| GET | `/api/v1/sessions/{session_id}/nik-activity` | sessions.use | yes | Every call to Nik of the session, oldest first (paginated). |
| POST | `/api/v1/sessions/{session_id}/tool-calls/{call_id}/decision` | sessions.tools.approve | no | Allow a write call once or for the session, or refuse it. A destructive one only once (`422 destructive_tool`). |
| POST | `/api/v1/sessions/{session_id}/tool-calls/{call_id}/answer` | sessions.use | yes | Reply to a question of the model. |
| GET | `/api/v1/sessions/{session_id}/tool-approvals` | sessions.use | yes | Tools approved for the session. |
| DELETE | `/api/v1/sessions/{session_id}/tool-approvals/{tool}` | sessions.use | no | Ask again before each call (write level). |
| GET | `/api/v1/sessions/{session_id}/verdict` | sessions.use | yes | Verdict of the session and its history, of the model and of people. |
| PUT | `/api/v1/sessions/{session_id}/verdict` | sessions.use | no | Set or correct the verdict (write level). |
| GET | `/api/v1/tools` | settings.manage | no | Every tool but those of Nik, its source, and how it is set. |
| PATCH | `/api/v1/tools/{name}` | settings.manage; for the tools of Nik integrations.manage | no | Enable a tool, mark a write tool as safe, or make it stricter than declared. |
| PATCH | `/api/v1/tools/sources/{source}` | settings.manage | no | Enable or disable every tool a source offers now. Not for `nik` (`404 source_not_found`). |

The arguments and the result of a call are shown only to who holds the permission of its tool
and may read every document behind it: `withheld` otherwise. A withheld call can not be decided
(`403 tool_call_withheld`). Each document of a call comes with the `version` that was read (`id`
and `number`), null when it is not known. `effect_unknown` is the status of a write that began and whose end
is not known: it is never made again without a person.

A call also says its `source` (`nik`, `builtin` or another source; null: there is no such tool)
and, for Nik, its `operation` (`method`, `path`) and `result_view`: the result structured, for
people only, never given to the model. `result_view` is null wherever `result` is, and is one of

- `{"kind": "table", "columns": [str], "rows": [[str]], "total", "shown"}`: at most 30 columns,
  200 rows and 500 characters in a cell; `total` counts the rows of the answer;
- `{"kind": "record", "fields": [{"name", "value"}]}`: one object, flattened one level, at most
  60 fields;
- `{"kind": "text", "text"}`: at most 4000 characters.

A view is at most 64 KiB. It is content of Nik: show it as text.

`.../nik-activity` is for whoever may read the session (`404 session_not_found` otherwise) and
lists the calls of the answers they may read. Each item has `call_id`, `message_id`, `step`,
`ordinal`, `time`, `tool`, `title`, `category` (`query`, `incident`, `search`, `action`: any
write, `other`), `status`, `withheld`, `arguments`, `summary`, `decision`, `decision_note`,
`decided_by`, `decided_at`, `error`, `at_field_blocked`, `tlp`, `web_url`, `operation`,
`truncated` and `result_view`. A withheld item has no arguments, summary, address or result.
The `tool_result` events tell when to read it again.

### Nik integration

Set by administrators signed in to MAGI. The API key of Nik is written and never returned:
answers say `has_api_key`.

MAGI calls Nik (7.5 or later) with `X-MAGI-Session`, `X-MAGI-Run`, `X-MAGI-On-Behalf-Of` and,
for a confirmed write, `X-MAGI-Approved-By`. Their values are UTF-8 with `%XX` for `%`, control
characters, non-ASCII characters and a space at either end only, at most 256 bytes after
encoding, cut between characters. For the playbook routes, an optional field of a body sent as
an empty or blank text is the same as a field left out.

| Method | Path | Permission | Key | What it does |
|---|---|---|---|---|
| GET | `/api/v1/integrations/nik` | integrations.manage | no | Settings, state of the catalogue, last test. `null`: never set up. |
| PATCH | `/api/v1/integrations/nik` | integrations.manage | no | Create or change it. Switching it off, another service user or another `base_url` stops the runs going on. Another `base_url` needs `api_key` again, leaves the sessions so far without a link to their incident (which counts as `red`) and forgets the pinned certificate and the operations. |
| DELETE | `/api/v1/integrations/nik` | integrations.manage | no | Forget the key, the operations and the accounts, and stop the runs going on. Sessions stay. |
| POST | `/api/v1/integrations/nik/probe` | integrations.manage | no | The certificate the address shows, to be compared and accepted. Nothing is sent or accepted. |
| POST | `/api/v1/integrations/nik/test` | integrations.manage | no | Connection, health, account behind the key, API description. Without `MAGI_PUBLIC_URL` the check `public_url` is added, `ok` with the warning `public_url_not_set`. |
| POST | `/api/v1/integrations/nik/refresh` | integrations.manage | no | Read the API description again (`502` with a code when it fails). `needs_review`: operations switched off because their definition changed. |
| GET | `/api/v1/integrations/nik/service-user-candidates` | integrations.manage | no | Active users of MAGI, with the permissions each lacks for playbooks. Nik is not asked. |
| GET | `/api/v1/integrations/nik/operations` | integrations.manage | no | Operations of Nik as tools, by tag and then by name, as Nik declares them and as they are set; `nik_permission` lists what Nik says its key needs. Filters `tag`, `kind`, `enabled`, `available`, `needs_review`, `q`. |
| PATCH | `/api/v1/integrations/nik/operations/{name}` | integrations.manage | no | Switch one on or off. |
| POST | `/api/v1/integrations/nik/operations/bulk` | integrations.manage | no | Switch many off (by `tag`, by `kind`, or all), or on those that read (`kind: "read"`, a `tag` narrows). What writes is switched on one by one. |
| GET | `/api/v1/integrations/nik/accounts` | integrations.manage | no | People of MAGI, their name in Nik and whether it exists there, asked now for the page shown. `user_id` checks one. |
| PUT | `/api/v1/integrations/nik/accounts/{user_id}` | integrations.manage | no | Set the name in Nik by hand; `null` goes back to the username. |

Called by the playbooks of Nik, only with an API key of the service user of the integration that
has the scope `integrations.nik.sessions` (the only one it needs). Any other caller gets `403`
(`api_key_required`, `not_the_service_user`).

| Method | Path | Permission | Key | What it does |
|---|---|---|---|---|
| GET | `/api/v1/integrations/nik/ping` | integrations.nik.sessions | only | Version, the user of the key, their account in Nik and `public_url_set`. |
| POST | `/api/v1/integrations/nik/sessions` | integrations.nik.sessions | only | Start a session about an incident with its first question. Answers at once. |
| POST | `/api/v1/integrations/nik/sessions/{session_id}/questions` | integrations.nik.sessions | only | Ask again in a session a playbook started. |
| GET | `/api/v1/integrations/nik/runs/{run_id}` | integrations.nik.sessions | only | State, answer, verdict and what the run waits for. |
| POST | `/api/v1/integrations/nik/runs/{run_id}/stop` | integrations.nik.sessions | only | Stop it. Returns the run as it is: one whose process is gone stays `running`, with nothing more made of it, until it is closed as `stopped`. `409 stop_failed`: it still runs. |
| POST | `/api/v1/integrations/nik/runs/{run_id}/answer` | integrations.nik.sessions | only | Reply to a question of the model: `option` (an index) or `text`. The model is told that no person replied. A confirmation is never given here. |

The service user (`service_user_id` in the `PATCH`) holds `integrations.nik.sessions`,
`sessions.use`, `api_keys.use` (to own the key) and, for the tools of Nik, `integrations.nik.use`;
see the [Nik integration guide](admin/nik-integration.md). A start that names no `provider` and `model`
uses `default_provider` and `default_model` of the integration, `422 model_required` when there
are none; `409 provider_not_allowed` when the TLP of the incident does not admit the provider;
`422 model_without_tools` when the model does not call tools.
The tools of Nik are offered to the model only when the TLP of the integration admits its
provider. `session_url` is null when `MAGI_PUBLIC_URL` is not set.

`playbook_run_id` with `playbook_step_id` make a request the same one: a retry returns the run
that exists (`created: false`), and another question with the same two is `409 request_conflict`.
A `429` (`too_many_streams` too: the service user has as many answers running as a user may) can
be repeated as it is. `status` of a run is `running`, `waiting`, `done`, `failed` or `stopped`;
`withheld: true` replaces an answer made from material the service user may no longer read. `tlp`
of a run is the strictest of the incident and of what the answer was built from.

The TLP of a session about an incident is at least that of the incident, which is read again
before each question and each step. It is only ever raised, also by the `tlp` a playbook sends;
while the incident cannot be read it counts as `red`. An export, a document
saved from the session and the `tlp` of a run have the one the incident has at that moment. A call to Nik carries `http` (`method`,
`path`), the request that is really made, wherever a call is shown.

### Attachments

| Method | Path | Permission | Key | What it does |
|---|---|---|---|---|
| POST | `/api/v1/sessions/{session_id}/attachments` | sessions.use | yes | Upload a file (multipart). |
| GET | `/api/v1/sessions/{session_id}/attachments` | sessions.use | yes | One's files not sent yet. |
| PATCH | `/api/v1/sessions/{session_id}/attachments/{attachment_id}` | sessions.use | yes | Set the TLP before sending. |
| DELETE | `/api/v1/sessions/{session_id}/attachments/{attachment_id}` | sessions.use | yes | Delete or remove a file. |
| GET | `/api/v1/sessions/{session_id}/attachments/{attachment_id}/content` | sessions.use | yes | The file. |
| POST | `/api/v1/sessions/{session_id}/attachments/{attachment_id}/save-as-document` | sessions.use and documents.write_own | yes | Import the file as a document. |

### Sources

| Method | Path | Permission | Key | What it does |
|---|---|---|---|---|
| GET | `/api/v1/sessions/{session_id}/sources` | sessions.use | yes | Documents used in the session. |
| PUT | `/api/v1/sessions/{session_id}/sources/{document_id}` | sessions.use | yes | Pin or exclude a document. |
| GET | `/api/v1/sessions/{session_id}/sources/{document_id}/versions/{number}` | sessions.use | yes | The version that was used. |
| POST | `/api/v1/sessions/{session_id}/save-as-document` | sessions.use and documents.write_own | yes | Save the session as a research document. |

### Live

| Method | Path | Permission | Key | What it does |
|---|---|---|---|---|
| GET | `/api/v1/sessions/{session_id}/events` | sessions.use | yes | Live events of a session (SSE). |
| PUT | `/api/v1/sessions/{session_id}/draft` | sessions.use | no | Publish the draft and hold the floor. |
| DELETE | `/api/v1/sessions/{session_id}/draft` | sessions.use | no | Drop the draft, release the floor. |
| POST | `/api/v1/sessions/{session_id}/floor/take` | sessions.use | no | The owner takes the floor. |

### Notifications

| Method | Path | Permission | Key | What it does |
|---|---|---|---|---|
| GET | `/api/v1/notifications` | signed in | yes | One's notifications. |
| GET | `/api/v1/notifications/stream` | signed in | yes | Changes of one's notifications (SSE). |
| GET | `/api/v1/notifications/preferences` | signed in | yes | Notification switches. |
| PUT | `/api/v1/notifications/preferences` | signed in | no | Change them. |
| GET | `/api/v1/notifications/preferences/email` | signed in | yes | E-mail switches. |
| PUT | `/api/v1/notifications/preferences/email` | signed in | no | Change them. |
| POST | `/api/v1/notifications/read-all` | signed in | no | Mark all read. |
| POST | `/api/v1/notifications/{notification_id}/read` | signed in | no | Mark one read. |
| DELETE | `/api/v1/notifications/{notification_id}` | signed in | no | Delete one. |

#### E-mail switches

Both routes answer one entry for every notification kind, plus `mail_enabled`:

```json
{"session.invited": {"email": false, "email_available": true},
 "comment.reply": {"email": false, "email_available": false},
 "mail_enabled": true}
```

`mail_enabled` is true when mail is enabled with a host and a sender and `MAGI_PUBLIC_URL`
is set, that is when alert mails can go out.

`email_available` is true for `run.confirmation_wanted`, `run.answer_wanted`,
`session.invited`, `api_key.expiring`, `document.review_due`, `share_request.created`,
`provider.down`, `budget.warning`, `user_restore.requested`,
`user_restore.rule_changed`. `email` is false until switched on.

`PUT` takes a partial map of kind to boolean, for instance `{"session.invited": true}`; nothing
changes on `422 unknown_kind` or `422 email_not_available` (`true` for a kind that is not
mailed). The switches of `/notifications/preferences` are separate and unchanged: an e-mail
goes out only for a notification that is also received in the application.

`user_restore.rule_changed` is a security notice, always received in the application: its
switch reads `true`, and `false` in `PUT /notifications/preferences` answers `422
notification_always_on` and changes nothing.

### Collections and folders

| Method | Path | Permission | Key | What it does |
|---|---|---|---|---|
| GET | `/api/v1/collections` | sessions.use or a document permission | yes | Collections. |
| POST | `/api/v1/collections` | collections.manage | no | Create a collection. |
| PATCH | `/api/v1/collections/{collection_id}` | collections.manage | no | Change or archive it. |
| DELETE | `/api/v1/collections/{collection_id}` | collections.manage | no | Delete an empty one. |
| GET | `/api/v1/collections/{collection_id}/folders` | sessions.use or a document permission | yes | Its folder tree. |
| POST | `/api/v1/collections/{collection_id}/folders` | documents.edit_shared | yes | Create a folder. |
| PATCH | `/api/v1/folders/{folder_id}` | documents.edit_shared | yes | Rename or move a folder. |
| DELETE | `/api/v1/folders/{folder_id}` | documents.edit_shared | yes | Delete it; its content goes to the parent. |

### Documents

| Method | Path | Permission | Key | What it does |
|---|---|---|---|---|
| GET | `/api/v1/documents` | read | yes | List documents. |
| POST | `/api/v1/documents` | documents.write_own | yes | Create a Markdown document. |
| POST | `/api/v1/documents/import` | documents.write_own | yes | Import a file (multipart). |
| POST | `/api/v1/documents/bulk` | edit | yes | One action on up to 200 documents. |
| GET | `/api/v1/documents/review-counts` | read | yes | How many are due for review. |
| GET | `/api/v1/documents/{doc_id}` | read | yes | One document with its text. |
| PATCH | `/api/v1/documents/{doc_id}` | edit | yes | Change metadata. |
| DELETE | `/api/v1/documents/{doc_id}` | edit | yes | Move to the trash. |
| POST | `/api/v1/documents/{doc_id}/restore` | edit | yes | Take it out of the trash. |
| PUT | `/api/v1/documents/{doc_id}/content` | edit | yes | Save the text as a new version. |
| POST | `/api/v1/documents/{doc_id}/reviewed` | edit | yes | Record a review. |
| POST | `/api/v1/documents/{doc_id}/reindex` | edit | yes | Index it again. |
| GET | `/api/v1/documents/{doc_id}/original` | read | yes | The imported file. |
| GET | `/api/v1/documents/{doc_id}/versions` | read | yes | Versions. |
| GET | `/api/v1/documents/{doc_id}/versions/{number}` | read | yes | One version. |
| POST | `/api/v1/documents/{doc_id}/versions/{number}/restore` | edit | yes | Save an earlier version as new. |
| GET | `/api/v1/documents/{doc_id}/related` | read | yes | Documents sharing entities. |

`POST /documents/bulk` takes `{"ids": [...], "action": ...}` with 1 to 200 distinct ids.
The actions and their fields: `move` (`collection_id`, `folder_id`, at least one; a null
folder is the top of the collection), `tag` (`add`, `remove`, at least one not empty),
`set_tlp` (`tlp`), `set_visibility` (`visibility`), `delete` and `restore` (none). Each
document is handled as its own route would handle it, in its own transaction, so one that
fails stays as it was and the others go on. A destination that does not exist is refused
before anything changes (`422 collection_not_found`, `folder_not_found`). The answer is
`{"results": [{"id", "status", "code", "message"}], "done", "failed"}` in the order of
`ids`. `status` is `done`, `unchanged`, `refused` (a document the caller sees, with the code
of the single route, or `update_failed`) or `not_found` (`document_not_found`: it does not
exist, or the caller cannot see it); `code` and `message` are there for the last two. The
audit events of one request share a `bulk_id` in their details. The
caller's rights are checked again before each document: once the request would no longer be
accepted, the remaining ones are `refused` with that code (`permission_denied`,
`not_authenticated`).

### Comments and sharing

| Method | Path | Permission | Key | What it does |
|---|---|---|---|---|
| GET | `/api/v1/documents/{doc_id}/comments` | read | yes | Comment threads. |
| POST | `/api/v1/documents/{doc_id}/comments` | comments.write | yes | Comment. |
| GET | `/api/v1/documents/{doc_id}/mentionable` | comments.write | yes | Users that can be mentioned. |
| PATCH | `/api/v1/comments/{comment_id}` | comments.write | yes | Edit one's comment. |
| DELETE | `/api/v1/comments/{comment_id}` | comments.write or comments.moderate | yes | Delete a comment. |
| POST | `/api/v1/comments/{comment_id}/resolve` | comment or edit permission | yes | Resolve a thread. |
| POST | `/api/v1/comments/{comment_id}/reopen` | comment or edit permission | yes | Reopen it. |
| POST | `/api/v1/documents/{doc_id}/share-requests` | documents.share_own | yes | Ask to share a personal document. |
| GET | `/api/v1/share-requests` | documents.share_own or documents.review | yes | Requests. |
| GET | `/api/v1/share-requests/{request_id}` | documents.share_own or documents.review | yes | One request. |
| POST | `/api/v1/share-requests/{request_id}/approve` | documents.review | yes | Approve. |
| POST | `/api/v1/share-requests/{request_id}/reject` | documents.review | yes | Reject. |
| POST | `/api/v1/share-requests/{request_id}/withdraw` | documents.share_own or documents.write_own | yes | Withdraw. |

### Search and entities

| Method | Path | Permission | Key | What it does |
|---|---|---|---|---|
| POST | `/api/v1/search` | read | yes | Hybrid search. |
| GET | `/api/v1/entities` | read | yes | Documents holding an entity. |
| GET | `/api/v1/entities/types` | read | yes | Entity counts per type. |
| GET | `/api/v1/entities/search` | read | yes | Find entities. |
| GET | `/api/v1/entities/{type}/detail` | read | yes | One entity. |
| GET | `/api/v1/documents/{doc_id}/entities` | read | yes | Entities of a document. |
| POST | `/api/v1/documents/{doc_id}/entities/overrides` | entities.edit | yes | Add or remove one by hand. |
| DELETE | `/api/v1/documents/{doc_id}/entities/overrides` | entities.edit | yes | Clear a correction. |

### Exports

| Method | Path | Permission | Key | What it does |
|---|---|---|---|---|
| GET | `/api/v1/sessions/{session_id}/export` | sessions.use | yes | A session as Markdown or DOCX. |
| GET | `/api/v1/sessions/{session_id}/messages/{message_id}/export` | sessions.use | yes | One answer. |
| GET | `/api/v1/sessions/{session_id}/export/meta` | sessions.use | yes | TLP banner for printing. |
| GET | `/api/v1/documents/{doc_id}/export` | documents.read_shared or documents.write_own | yes | A document as Markdown. |

### Providers

| Method | Path | Permission | Key | What it does |
|---|---|---|---|---|
| GET | `/api/v1/providers` | sessions.use | yes | Providers. |
| PATCH | `/api/v1/providers/{provider_id}` | providers.manage | no | Configure a provider. |
| POST | `/api/v1/providers/{provider_id}/test` | providers.manage | no | Check it now. |
| GET | `/api/v1/providers/{provider_id}/models` | sessions.use | yes | Its models. |
| POST | `/api/v1/providers/{provider_id}/models` | providers.manage | no | Add a model by hand. |
| PATCH | `/api/v1/providers/{provider_id}/models/{model_id}` | providers.manage | no | Override name or capabilities. |
| DELETE | `/api/v1/providers/{provider_id}/models/{model_id}` | providers.manage | no | Remove a model added by hand. |

A model has `vision`, `reasoning` and `tools` (`null`: not declared), and `*_override` for each
when an administrator set it. A session's `reasoning` is `off`, `low`, `medium` or `high`
(`on` is accepted as `high`); above `off` it needs a model that reasons
(`422 model_without_reasoning`). An answer whose model does not call tools has
`tools: "unsupported"`.

### Feedback and evaluation

| Method | Path | Permission | Key | What it does |
|---|---|---|---|---|
| GET | `/api/v1/feedback` | feedback.read | yes | Ratings. |
| GET | `/api/v1/feedback/summary` | feedback.read | yes | Counts per model. |
| GET | `/api/v1/evaluation/cases` | evaluation.read and documents.read_shared | yes | Cases. |
| GET | `/api/v1/evaluation/cases/export` | evaluation.read and documents.read_shared | yes | Cases as YAML. |
| GET | `/api/v1/evaluation/cases/{case_id}` | evaluation.read and documents.read_shared | yes | One case. |
| POST | `/api/v1/evaluation/cases` | evaluation.manage and documents.read_shared | yes | Create a case. |
| POST | `/api/v1/evaluation/cases/import` | evaluation.manage and documents.read_shared | yes | Import YAML (raw body). |
| POST | `/api/v1/evaluation/cases/from-feedback` | evaluation.manage and documents.read_shared | yes | Draft a case from feedback. `409 incident_session` for an answer of a session about an incident. |
| PATCH | `/api/v1/evaluation/cases/{case_id}` | evaluation.manage and documents.read_shared | yes | Change a case. |
| DELETE | `/api/v1/evaluation/cases/{case_id}` | evaluation.manage and documents.read_shared | yes | Delete a case. |
| POST | `/api/v1/evaluation/runs` | evaluation.manage and documents.read_shared | yes | Start a run (202). |
| GET | `/api/v1/evaluation/runs` | evaluation.read and documents.read_shared | yes | Runs. |
| GET | `/api/v1/evaluation/runs/{run_id}` | evaluation.read and documents.read_shared | yes | One run. |
| DELETE | `/api/v1/evaluation/runs/{run_id}` | evaluation.manage and documents.read_shared | yes | Delete a finished run. |

### Usage, audit and status

| Method | Path | Permission | Key | What it does |
|---|---|---|---|---|
| GET | `/api/v1/usage/me` | signed in | yes | One's own usage. |
| GET | `/api/v1/usage` | usage.read | yes | Usage of the instance. |
| GET | `/api/v1/usage/prices` | usage.read or providers.manage | yes | Price list. |
| PUT | `/api/v1/usage/prices` | providers.manage | no | Replace it. |
| GET | `/api/v1/usage/budgets` | usage.read or providers.manage | yes | Budgets. |
| PUT | `/api/v1/usage/budgets` | providers.manage | no | Replace them. |
| GET | `/api/v1/audit` | audit.read | no | The activity log. |
| GET | `/api/v1/audit/actions` | audit.read | no | Values of its filters. |
| GET | `/api/v1/status` | signed in | yes | State of the modules. |
| GET | `/api/v1/status/history` | providers.manage or settings.manage | no | Past changes of state. |
