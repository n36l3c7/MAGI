# Repository layout

```
compose.yaml          db, migrate, api, web
env.example           environment template
init.sh, init.ps1     create .env with random secrets
backend/
  src/magi/           casper, melchior, balthasar, orchestrator, integrations, backup, status
  migrations/         Alembic environment and versions
  tests/
frontend/             web application (TypeScript, served by nginx)
deploy/               install scripts and the HTTPS Compose file
docs/                 this documentation site (mkdocs.yml at the root)
```
