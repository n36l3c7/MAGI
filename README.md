# MAGI

MAGI is a self-hosted knowledge and LLM engine for a cybersecurity team. It stores manuals,
runbooks, incident reports and research, retrieves the relevant material for each question and
hands it to the model chosen for the session. It has three modules, Casper (interface),
Melchior (knowledge and search) and Balthasar (model providers), plus an orchestrator that runs
the request pipeline.

**Documentation: <https://n36l3c7.github.io/MAGI/>**

## Features

- Chat with your documents, with citations and the exact context of every answer.
- Hybrid search: exact matches, meaning and indicators (IP, domain, hash, CVE, MITRE).
- Claude, Gemini, OpenAI and local models, chosen per session.
- AT Field and TLP policy: each collection says which providers may read it.
- Personal and shared documents, private and collaborative sessions.
- Tools and autonomous answers, with confirmation before anything is changed.
- Integration with [Nik](https://n36l3c7.github.io/Nik/) for incident work.
- Local accounts with MFA, roles and permissions, append-only audit log, encrypted backups.

## Install

You need git and Docker or Podman (with Compose).

```sh
git clone https://github.com/n36l3c7/MAGI.git magi && cd magi
./init.sh                              # Windows: .\init.ps1
docker compose up -d --build           # or: podman compose up -d --build
```

Then open <http://localhost:8080> on the same machine. The first administrator is created from
the web: the first visit asks for it, and it is possible only while MAGI has no user. Until that
account exists, whoever reaches the address first becomes the administrator, so create it before
you expose MAGI to a network.

This serves plain HTTP on the loopback address only. To open MAGI from other machines, use HTTPS
as described in [Install](https://n36l3c7.github.io/MAGI/get-started/install/#https).

## Documentation

- [Get started](https://n36l3c7.github.io/MAGI/get-started/)
- [Configuration](https://n36l3c7.github.io/MAGI/admin/configuration/)
- [Backup and restore](https://n36l3c7.github.io/MAGI/admin/backup/)
- [Security model](https://n36l3c7.github.io/MAGI/admin/security/)
- [API](https://n36l3c7.github.io/MAGI/api/)

## Development

Backend checks, from `backend/`:

```sh
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest
```

Web application checks, from `frontend/`: `npm run lint`, `npm run typecheck`,
`npm run test`, `npm run build`. See
[Development](https://n36l3c7.github.io/MAGI/reference/development/).

## Releases

Changes are listed in the [changelog](CHANGELOG.md).

## Licence

[PolyForm Shield 1.0.0](LICENSE): you may use, change and share MAGI for free, in a company
too, but not to offer a product or service that competes with it.
