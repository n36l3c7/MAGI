---
title: Home
hide:
  - navigation
  - toc
---

# Answers that show their sources

MAGI is a self-hosted knowledge and LLM engine for a cybersecurity team. It stores manuals,
runbooks, incident reports and research, retrieves the relevant material for each question and
hands it to the model chosen for the session, in a chat or through an API.

[Install in three steps](get-started/install.md){ .md-button .md-button--primary }
[Open the guide](guide/index.md){ .md-button }

<div class="grid cards" markdown>

-   **Casper: interface**

    ---

    HTTP API, accounts with multi-factor sign-in, sessions, streaming and permissions.

-   **Melchior: knowledge**

    ---

    Import, versions, extracted indicators and hybrid search over your documents.

-   **Balthasar: models**

    ---

    Claude, Gemini, OpenAI and local models, with the AT Field deciding who may read what.

</div>

## Install

```sh
git clone https://github.com/n36l3c7/MAGI.git magi && cd magi
./init.sh                        # Windows: .\init.ps1
podman compose up -d --build     # or: docker compose up -d --build
```

Then open <http://localhost:8080> and [create the first administrator](get-started/first-administrator.md).

## Where to go

- [Get started](get-started/index.md): install, first sign-in, first session.
- [Guide](guide/index.md): for the people who use MAGI.
- [Administration](admin/index.md): for the people who run it.
- [Reference](reference/index.md): API, permissions, development.
