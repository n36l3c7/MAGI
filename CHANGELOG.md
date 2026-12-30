# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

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
