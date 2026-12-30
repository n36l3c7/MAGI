# What MAGI is

MAGI is a knowledge and LLM engine for a cybersecurity team. It stores manuals,
runbooks, incident reports and research, retrieves the relevant material for each
question and hands it to the model chosen for the session. It has three modules,
Casper (HTTP interface), Melchior (knowledge and search) and Balthasar (model
providers), plus an orchestrator that runs the request pipeline.

MAGI is for a security team that keeps manuals, runbooks, descriptions of technologies,
incident reports and research, and wants answers that show where they came from.

| Module | Role |
|---|---|
| **Casper** | Interface: HTTP API, authentication, sessions, streaming, permissions |
| **Melchior** | Knowledge: ingest, chunking, embeddings, hybrid search, entities, versions |
| **Balthasar** | Models: provider adapters, model choice, AT Field |

An orchestrator runs each request: search, filter, context, generation, saving.

- Ask in a chat (web application) or through the [API](../api.md).
- Every answer shows [which documents it used](../guide/sources.md).
- Documents are shared with the team or personal; a collection says which model providers may
  read it (the [AT Field](../admin/security.md)).
- Indicators (IP addresses, domains, hashes, CVEs, AS numbers, MITRE techniques) are extracted
  and searchable.
- It can work on the incidents of [Nik](../guide/nik.md).

## Next

1. [Install](install.md)
2. [Create the first administrator](first-administrator.md)
3. [Connect a model provider](model-provider.md)
4. [Your first session](first-session.md)
