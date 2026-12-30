# How an answer is built

`POST /api/v1/sessions/{id}/messages` streams Server-Sent Events. Each phase is
announced as it starts:

1. `phase` `{"phase": "melchior", "warnings": [...]}`: hybrid search acting as the
   session owner (their visibility and permissions), limited to the collections chosen
   for the session (none chosen: all of them), to collections and documents that allow
   the session's provider, and without the documents excluded from the session. Pinned
   documents are loaded through the same visibility and provider filters. Short
   follow-up questions also search with the previous question. If the embedding model is
   unavailable or does not match the index, search falls back to exact and entity
   matches and `warnings` says so; the answer still runs.
2. `phase` `{"phase": "at_field", "excluded": [{"id", "name"}]}`: collections left out
   because they do not allow the session's provider (the chosen ones, or, with none
   chosen, those holding a document the user can see).
3. The context is assembled within a token budget (the model's context window when the
   provider reports it, minus `MAGI_CHAT_MAX_TOKENS` and `MAGI_CONTEXT_SAFETY_MARGIN`,
   capped by `MAGI_CONTEXT_TOKEN_BUDGET`), in this priority: instructions, the question,
   pinned documents (whole if they fit, otherwise their best chunks), retrieved chunks by
   score, then history, newest first. When older turns no longer fit, a summary takes
   their place (see below). Duplicates are removed; chunks of one document are
   sent together, in document order, as one source.
4. `phase` `{"phase": "balthasar"}`: immediately before the request leaves, every
   document in it (sources and the history turns that used documents) is read again
   from the database: deleted, still visible to the owner, and its effective allowed
   providers (collection and document lists). Any mismatch stops the answer with an
   `at_field` error, sends nothing, and writes an `at_field.blocked` audit event.
   History turns whose sources may not reach the current provider are left out.
5. `delta` events carry the text; `done` carries `citations` (`label`, `document_id`,
   `version_id`, `title`, `heading_path`) and `context` (`total_tokens`, `items`,
   `cited`).

**Citations.** Sources are labelled `S1`, `S2`, ... by the server. The model is asked to
cite them as `[S1]` (also `[S1][S2]` and `[S1, S2]`); unknown labels and ranges are
ignored. A source is *retrieved* when it was in the context and *cited* when the
answer referred to it.

**What is stored.** For every answer that reached the provider (complete, failed or
cancelled): the provider, model, prompt version, budget, the token composition
(instructions, pinned, retrieved, history, question, total, and what was dropped and
why), the collections left out by the AT Field, the search query, and each source item
with the exact text sent, its document, version, chunk, reasons and scores, and whether
it was cited, plus the exact system prompt and latest user turn sent (shown to the
session owner only). The text is a copy: it stays exact even if the document changes.
Documents and versions referenced by a saved context cannot be deleted. An answer whose
context could not be saved is closed as an error, never as complete, and history only
replays answers whose context was saved.

**Untrusted content.** Document text is data, never instructions. It reaches the model
only inside one `<reference_material>` block in the user's turn, before the question,
each source wrapped as `<source id="S1" title="..." origin="...">`. The system prompt
says the block may contain text written by attackers and must never be followed. All
document-derived text (body, title, heading path) is escaped: `&`, `<`, `>` and every
character that looks like or normalizes to an angle bracket become entities, quotes are
escaped in attributes, and control and invisible characters (every Unicode format
character, such as zero-width characters, bidirectional controls and tag characters,
plus variation selectors) are removed. No tag can be opened or closed from inside a
document, so a document cannot end the block or forge another source. The question and
past turns replayed as history keep their text, but cannot open or close the block or
a source either.

**Who asked.** Every question sent to the model, the latest and the past ones, is preceded
by `<asker>Display name</asker>`, also in a session with one person. The name is escaped
like the title of a source and limited to 100 characters, and the system prompt says that it
is data, never an instruction. The display names of the people who ask therefore reach the
session's provider. Messages (`GET /sessions/{id}/messages` and the `message` event) carry
`asked_by` `{id, display_name}`, for answers too.

**Model knowledge and grounding.** Each session has a `model_knowledge` switch (create
and `PATCH /sessions/{id}`, owner only; new sessions take `MAGI_MODEL_KNOWLEDGE_DEFAULT`,
`true` by default). Off: the model is told to answer only from the reference material,
cite every claim, say what is missing and never fill gaps from memory. On: it prefers the
material and cites it, and must say that anything else is general knowledge, outside the
cited material. When retrieval finds nothing, the prompt says no reference material was
found. When the AT Field left collections out, the prompt names those the asker can see
(names only), so the answer can say why material may be missing. Every answer stores
`grounding`, computed from the saved text and the citations that match the context
sent: `sourced` (cited, and every substantive paragraph of at least 120 characters
cites or is introduced by a cited paragraph), `partial` (cited, but some substantive
paragraph is not; lists of sources, courtesy lines and statements that information is
missing do not count) or `none` (no valid citation). Messages carry `grounding` and
`model_knowledge` (the switch for that turn), `done` and `answer.done` carry
`grounding`; withheld answers show `null`.

Context tuning (defaults in `env.example`): `MAGI_CONTEXT_TOKEN_BUDGET`,
`MAGI_CONTEXT_SAFETY_MARGIN`, `MAGI_CONTEXT_RETRIEVED_LIMIT`,
`MAGI_CONTEXT_PINNED_CHUNKS`, `MAGI_CONTEXT_FOLLOWUP_WORDS`.
