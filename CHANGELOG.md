# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.0.1] - 2027-01-02

### Changed

- The documentation and the install scripts now show Docker first and Podman as the
  alternative.

### Added

- A right-click menu where an object had actions and no menu: the title of the open session, an
  answer while it arrives, the full-screen image, the header of a document, of a collection and
  of an entity, the handles that resize the side bars, the user button, tags, label filters,
  people to share with, removed entities and the mail password. The menus open with Shift+F10
  and the Menu key too.
- Actions that were buttons only are now also in the menu of their object: expand a code block,
  show the result of a step, wrap a Nik command, copy the command of a Nik result, retry an
  attachment and set its TLP, pick a version to compare, open a collection, remove the Nik key.

### Fixed

- Right click did nothing, and hid the browser's own menu, on an object whose menu had no
  action for the person (for example without the permission to manage it). The browser's menu
  now shows there, so selected text can be copied.
- After the host restarted, the database container stayed down while the API and the web
  container came back, so the application showed "Loading" for ever. The database now has the
  same restart rule as the other two.
- When Compose recreated or restarted the API alone, the web container kept its old address
  and answered 502 until it was restarted by hand. It now restarts with the API.

## [1.0.0] - 2026-12-31

The first stable version. It is 1.0.0-rc.1 with nothing changed: the release candidate was
installed over 0.29.0 on a running instance, the Nik catalogue was refreshed and an alert was
analysed through Nik from start to verdict.

From this version the API under `/api/v1` keeps its paths, fields, documented error codes and
documented stream events until a 2.0.0. Upgrading from 0.20.0 or later is supported; read
[Upgrading to 1.0.0](https://n36l3c7.github.io/MAGI/admin/upgrades/#upgrading-to-100) first.

## [1.0.0-rc.1] - 2026-12-31

The API under `/api/v1` is frozen from 1.0.0: paths, fields, documented error codes and
documented stream events stay compatible until a 2.0.0. This release makes the last
incompatible changes; the web application is updated with them, so they matter only to who
calls the API with a key. See [Stability](https://n36l3c7.github.io/MAGI/api/#stability).

### Changed

- **Breaking: lists answer `{"items": [...], "total": n}` instead of a bare array**: collections,
  providers, provider models, session labels, entity types, feedback summary, tools, session
  members, attachments, sources, tool approvals, message variants, activating a variant, and
  changing the tools of a source.
- **Breaking: no `DELETE` takes a body.** `DELETE /users/{id}` is `POST /users/{id}/delete`,
  `DELETE /users/deletions/{id}` is `POST /users/deletions/{id}/purge`,
  `DELETE /settings/mail/password` is `POST /settings/mail/password/clear` and
  `DELETE /settings/{key}` is `POST /settings/{key}/reset`.
- **Breaking: settings that merge use `PATCH`, not `PUT`**: `/settings`, `/settings/mail`,
  `/notifications/preferences` and `/notifications/preferences/email`. `/settings` takes
  `{"settings": {...}}` with the proof of identity beside it.
- **Breaking: a wrong proof of identity while signed in answers 403** (`invalid_password`,
  `invalid_mfa_code`) on every route, where some answered 400. A bad provider credential answers
  422 `invalid_provider_credentials`.
- **Breaking: stream events** `error` and `answer.error` carry `code` and `message`; the event
  `limit` is `limit_reached`; in `done`, `steps` is `step_count`.
- **Breaking: e-mail preferences** are `{"mail_enabled": ..., "kinds": {...}}`.
- **Breaking: sign-in and password requests refuse unknown fields** (422).
- **Breaking: old aliases are gone.** Changing a session no longer accepts `visibility` (use
  `team_access`), and `reasoning` accepts only `off`, `low`, `medium` or `high`.
- **Breaking: the context and the entities of a message** are under
  `/sessions/{id}/messages/{id}/context` and `.../entities`; tool calls no longer carry
  `operation` (read `http`).
- The OpenAPI document is served at `/api/v1/openapi.json`, with every error answer declared and
  stable operation names.
- After upgrading, refresh the Nik integration once: operations whose definition was never
  compared in full go back to review, and until the refresh calls ask for confirmation.

### Added

- A restore is safe by itself: answers that were under way wait for the person who asked,
  unsent mail is discarded, password recovery links stop working, and writes that were approved
  ask again. `--keep-pending` keeps them, for moving a stopped instance to another host.
- MAGI does not start while a restore is unfinished, and says which command completes it.
- Upgrading from 0.20.0 or later is tested at every change.
- Every error code is documented with its status, and the API is compared at every change with
  the version that was frozen.
- A licence: PolyForm Shield 1.0.0.

### Security

- An approval given to a Nik operation no longer survives a change of its definition that the
  summary did not show: the whole definition is compared, and enabling or loosening an operation
  is refused when it changed since the administrator saw it.
- The OpenAPI document is served only to signed-in callers.
- Wrong MFA codes given to disable MFA or renew recovery codes count toward the account lockout.
- A restore refuses to run while MAGI is still connected to the database, and postpones by seven
  days the permanent deletion of users whose retention ended while the archive was stored.

## [0.30.0] - 2026-12-30

### Added

- A documentation site at <https://n36l3c7.github.io/MAGI/>: get started, guide, administration,
  reference and this changelog.
- A release procedure, and tags for versions 0.21.0 to 0.24.0.

### Changed

- The README is one page: what MAGI is, the three-step install and links to the site.

## [0.29.0] - 2026-12-30

### Changed

- **Breaking: restoring a deleted user no longer takes a password from who asks, and takes two
  people.** The temporary password is made at the approval and shown to the approver only.
- **Breaking: creating or taking over an account that manages users asks for proof of identity.**
- **Breaking: the reasoning of a session is a level** (off, low, medium or high), translated for
  each provider.

### Added

- A model says whether it takes tools and an administrator can override it; a Nik analysis
  started on a model without tools is refused with a clear answer.

### Fixed

- A page title that appears late no longer takes focus from what you are using.

## [0.28.0] - 2026-12-30

### Added

- Side panels are wider and can be resized, and a result opens full size.
- An answer in progress survives a restart of the server.
- E-mail for password recovery and alerts, once an administrator sets up an SMTP server.

### Changed

- Limits on API keys, Nik playbooks, provider tests and uploads hold across several processes.

### Security

- Changing where mail goes needs every permission and a fresh proof of identity; a password
  recovery link works once, for thirty minutes, and keeps the second factor.

## [0.27.0] - 2026-12-30

### Added

- The Nik integration follows Nik 7.5, and the Nik tab shows the command of a query and times as
  dates.

### Fixed

- The result of a Nik query is shown as a table.
- What was switched on follows a Nik operation that is renamed.
- No link to a session is given to Nik without `MAGI_PUBLIC_URL`.

### Security

- A cell copied as CSV from the Nik section is cleaned of tabs and line breaks before the check
  for formulas.

## [0.26.0] - 2026-12-30

### Added

- The interface is in English, and Italian can be chosen. Old Italian page addresses redirect.
- Several documents can be selected and changed at once in Resources.
- What MAGI does through Nik has a section of its own in the chat.
- A session can have its own limit of steps.

### Changed

- An answer with autonomy may take 50 steps by default.

## [0.25.0] - 2026-12-30

### Added

- Install in three steps: `init.sh` or `init.ps1`, then `compose up`.
- The first administrator is created from the web while MAGI has no user.

## [0.24.0] - 2026-12-29

### Added

- Nik's two read queries (list the read commands, run one) are tools shown to the model from the
  start.

## [0.23.0] - 2026-12-23

### Added

- Integration with Nik: a tool catalogue built from its API, sessions started by playbooks and
  account mapping.

### Security

- Hardened Nik integration: the TLP of an incident is read live, replies of playbooks are
  untrusted, the service key is scoped, and a loosened tool has to be reviewed.
- Sessions are detached when the Nik address changes.

## [0.22.0] - 2026-12-23

### Added

- Tools in a session: the model can search, read documents, ask a question and record a verdict
  while it answers, with confirmations and limits.

## [0.21.0] - 2026-12-23

### Added

- Nested folders in Resources, a visual Markdown editor and import of images.
- Personal material of deleted users is kept for 30 days, and shared sessions pass to another
  owner by themselves.
- Install scripts for Linux and Windows with self-signed HTTPS, and an API reference.

### Fixed

- Models that refuse to switch thinking off are remembered, saving a refused request per answer.

## [0.20.0] - 2026-12-23

### Added

- Attachments and images in questions.
- Several answers to a question, compared side by side.
- Models added by hand, answer language, personal instructions and reasoning.
- Labels and pins for sessions, and export to Word.

### Fixed

- Pasted image previews are shown, thinking is switched off when reasoning is off, and the
  sidebar no longer overflows.

## [0.19.0] - 2026-12-22

### Added

- Permanent deletion of users, with hand-over of their shared sessions.
- Rotation of the secret key.
- Live sessions and notifications shared by several API processes.
- Each question shows who asked it, and late joiners see the running answer.

### Changed

- A TLP marking in an imported file is read more strictly.

## [0.18.0] - 2026-12-22

### Added

- Comments on documents, review before sharing, session templates and review dates.

## [0.17.0] - 2026-12-22

### Added

- Answer evaluation scored by a judge model, with comparison of runs.
- Optional re-ranking of search results and suggested follow-up questions.
- A rolling summary of older turns in long sessions.

## [0.16.0] - 2026-12-22

### Added

- Restore of an earlier version of a document, live notifications and status history.
- Entity links in answers.

### Changed

- **Breaking for API clients: import warnings are objects with a code, not plain strings.**

### Security

- A TLP marking written in the text of an imported file is read, and limits apply to OCR.

## [0.15.0] - 2026-12-22

### Added

- Personal API keys with scopes.
- Commands to back up, verify and restore the instance.

### Changed

- New visual language and rebuilt console view.

## [0.14.0] - 2026-12-22

### Added

- TLP policy and provider locality.
- Usage and costs, budgets and settings editable in the web application.

## [0.13.0] - 2026-12-21

### Added

- Markdown export and print pages, in-app notifications and search in past sessions.

## [0.12.0] - 2026-12-21

### Added

- A switch for the model's own knowledge, with grounding labels on answers.
- Feedback on answers and evaluation runs.

## [0.11.0] - 2026-12-21

### Added

- Pages for indicators, related documents, import of indicator formats and OCR.

### Changed

- Pages use the full width, and the console view shows the same detail as the status page.

## [0.10.0] - 2026-12-21

### Added

- A new design with context menus, keyboard shortcuts and a command palette.
- The status page as a deliberation board, with a console view.

## [0.9.0] - 2026-12-21

### Added

- Collaborative sessions shared at read or write level, with live drafts and presence.

### Security

- Each question searches with the permissions of who asks, and an answer is withheld from anyone
  who cannot read a document behind it.

## [0.8.1] - 2026-12-21

### Added

- Trusted proxy settings (`MAGI_TRUSTED_PROXIES`, `MAGI_WEB_TRUSTED_PROXIES`) for the client
  address.

## [0.8.0] - 2026-12-21

### Added

- OpenAI and Gemini providers, recorded health checks and a system status endpoint.
- Models, Team and Status pages.

### Changed

- Reasoning written by a model is removed from its answers.

## [0.7.0] - 2026-12-21

### Added

- The web application, with sign-in, sessions and resources, served by nginx.

## [0.6.0] - 2026-12-21

### Added

- Archiving of collections.

### Security

- Visibility, AT Field, audit and private session rules are enforced everywhere.

## [0.5.0] - 2026-12-21

### Added

- Answers built from your documents, with citations.
- Sources of a session, the context of each answer and "save as research".

## [0.4.0] - 2026-12-21

### Added

- The knowledge base: collections, import, versions, extracted indicators and hybrid search with
  local embeddings.

## [0.3.0] - 2026-12-20

### Added

- Model providers: Claude and OpenAI-compatible servers, with encrypted keys.
- Chat with streaming answers, saved turn by turn.

## [0.2.0] - 2026-12-20

### Added

- Local accounts with multi-factor sign-in, roles and permissions, and the audit log.

## [0.1.0] - 2026-12-20

### Added

- The first backend with health endpoints, the database and a Docker Compose stack.
