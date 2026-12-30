# Model providers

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
audit log. To change `MAGI_SECRET_KEY` see [Changing the secret key](security.md#changing-the-secret-key).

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
