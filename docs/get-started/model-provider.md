# Connect a model provider

MAGI talks to a model through a provider: `claude` (Anthropic API), `local` (any
OpenAI-compatible server, Ollama by default), `openai` or `gemini` (Vertex AI). The shortest ways:

- **Claude:** set `ANTHROPIC_API_KEY=<your key>` in `.env` and recreate the containers, or send the
  key through the API as a user holding `providers.manage`.
- **Local model:** install [Ollama](https://ollama.com), run `ollama pull <model>`. Containers
  reach it on the host through `host.docker.internal`.

A provider also has to be allowed by the collections whose documents it should read. Keys,
other providers, health checks and model capabilities are in
[Model providers](../admin/providers.md).
