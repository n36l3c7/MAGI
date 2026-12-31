# Nik integration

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
      [Personal API keys](../guide/api-keys.md)), and a later password change or reset revokes it.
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
  marked as to be reviewed, until an administrator switches it on again (see "What an approval is
  for" below). In a session of a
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

**What an approval is for.** MAGI keeps a SHA-256 of everything Nik publishes of an operation: its
method and path, the operation itself, the parameters of its path and every schema it refers to,
directly or not. Only `operationId`, `tags` and `responses` are left out. Whatever else changes, also
in a part MAGI does not show or check (a pattern, a field deep in a large body, the end of a long
text), makes it another definition: the operation goes off to be reviewed, and "safe" marks,
approvals of sessions and calls not started yet no longer hold. An operation with too much behind it
to be hashed, or that refers to something outside the API description (another address, an anchor, a
schema that is not there), cannot be switched on: a change of that would go unseen.

The list of operations gives that hash as `definition`, for each operation and for all of them
together. Whoever switches an operation on, or makes it less strict (`safe: true`,
`force_write: false`, `destructive: false`), sends back the one that was shown, so that nothing is
allowed that nobody looked at: `PATCH /api/v1/integrations/nik/operations/{name}` and
`PATCH /api/v1/tools/{name}` take that of the operation,
`POST /api/v1/integrations/nik/operations/bulk` that of the whole list. If Nik changed it meanwhile
the answer is `409 operation_changed` and nothing is written; for the bulk route a change of any
operation is enough. Switching off, or making stricter, needs no `definition`.

*Upgrading MAGI from 0.30 or earlier.* Those versions compared only what MAGI shows of an operation.
At the first refresh after the upgrade, the operations of which nothing was cut or left out stay as
they are, with their "safe" marks and approvals; the others that were on (those marked "validated by
Nik", and those with texts or arguments that were cut) go off once, to be reviewed. The audit entry of
the refresh lists each one under `reviewed`, with the reason: `not_compared` for these, `changed` for
a definition that changed. Between the upgrade and that refresh "safe" marks and approvals of
sessions do not count: the calls ask for a confirmation. Refresh the operations right after the
upgrade.

**When Nik is upgraded and names change.** The tool name of an operation comes from its
`operationId`. On a refresh, an operation whose name went and one whose name is new, with the same
HTTP method and path template, are taken as the same operation renamed (where there is more than
one candidate, nothing is carried over). What an administrator set follows it: on or off,
`force_write`, `destructive`, the review mark, and the "safe" marks and session approvals that
still hold. Calls waiting for a confirmation follow too, and are asked again. The rule for a
changed definition applies as to any operation: one that was on and differs in more than its name
(anything its `definition` covers) is off and marked to be reviewed. A change of the API
version makes "safe" marks and approvals lapse, renamed or not. The answer of the refresh and its
audit entry list the renames. The history of past calls keeps the old names.

**For who writes the playbook block.** `GET /api/v1/integrations/nik/runs/{run_id}`, and the `stop`
and `answer` routes of a run, return its `status`, one of a closed set:

| `status` | Meaning |
|---|---|
| `running` | It is going on. |
| `waiting` | It waits for one of `pending`: a person who confirms, or a reply. |
| `done` | It ended, and `answer` holds the answer (unless `withheld`). |
| `failed` | It ended with an error, named in `error`. |
| `stopped` | Somebody stopped it. |

Ask again until it is `done`, `failed` or `stopped`. A new value would be a breaking change of the
API, and is not added within a major version.

Codes of the errors (`detail.code`) of the Nik routes:

| Code | Status | Meaning |
|---|---|---|
| `integration_disabled` | 409 | The integration is off, or was changed while the session was being started. |
| `run_not_found` | 404 | No playbook of this integration started a run with this id. |
| `no_question` | 409 | No question of the run, or not the one named, waits for a reply; or more than one does and `call_id` does not say which. |
| `already_asked` | 409 | The question of this run and step was already asked by another request. |
| `operation_changed` | 409 | For administrators: Nik changed the operation after it was shown. Nothing was written: read the list again. |
| `definition_required` | 422 | For administrators: switching on, or making less strict, without the `definition` that was shown. |

A retry with the same `playbook_run_id` and `playbook_step_id` is the same request when it asks the
same; an optional field left out and one sent with its default value are the same.

The Nik tab of a session is described under [Working with Nik](../guide/nik.md).
