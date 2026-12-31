# Sources and citations

All of these need `sessions.use`; changes belong to the session owner. A private session
does not exist for anyone else, administrators included.

- `GET /sessions/{id}/sources`: the documents the session used, with how many answers
  retrieved and cited each, their state (`pinned`, `excluded` or none) and when they were
  last used. Pinned and excluded documents not used yet are listed too.
- `PUT /sessions/{id}/sources/{document_id}` with `{"state": "pinned" | "excluded" |
  "none"}`: a pinned document is always in the context (whole if it fits); an excluded
  one is no longer retrieved. The document must be visible to the owner (otherwise `404`,
  as for a document that does not exist); pinning also needs a provider the document
  allows (`409 provider_not_allowed`) and stays under `MAGI_SESSION_MAX_PINNED`
  (`409 pinned_limit_reached`, counting only pins the owner can still read). `none`
  always succeeds for the owner, whatever happened to the document. Each change is
  audited.
- `GET` / `PUT /sessions/{id}/collections` with `{"collection_ids": [...]}`: the
  collections searched in the session; an empty list means all of them.
- `GET /sessions/{sid}/messages/{mid}/context`: the exact context of one answer: token composition,
  collections left out by the AT Field, and each item (label, origin, document, version,
  title, heading, the text sent, reasons, scores, cited). The exact system prompt and
  user turn are returned to the session owner only, and only while the owner can still
  read every source of that answer; otherwise both are `null` and `prompt_withheld` is
  `true`. `GET /sessions/{id}/messages` also returns each answer's `citations` (label,
  document, version, title, heading path) and a `redacted` flag.
- `GET /sessions/{sid}/messages/{mid}/entities`: the entities written in an answer that a document it
  cites, readable by you now, also holds. Nothing for an answer withheld from you.
- `GET /sessions/{id}/sources/{document_id}/versions/{n}`: the text of a version the
  session actually used, also when the document was deleted since (`deleted: true`).
- `POST /sessions/{id}/save-as-document` with `{"title", "collection_id"}`: saves the
  session as a personal `research` document (transcript of the complete messages and the
  list of cited sources). It needs `documents.write_own`, happens only on this request,
  and the new document is indexed like any other. It never opens up what its sources
  restricted: its allowed providers are those every source document allows now (within
  the target collection's list, otherwise `409 collection_too_open`) and its TLP is the
  strictest of the sources, at least `amber`. Questions and answers whose sources the
  owner can no longer read are left out, with a note (`409 sources_no_longer_available`
  when nothing is left).

**Shared sessions.** Whoever reads a session they do not own sees only the sources they
could read themselves. The owner's personal documents are absent from sources, context
items, citations and counts, and the token composition of an answer is recomputed from
the items the reader may see. Because the answer text itself may quote personal
documents, sharing a session whose answers used any of them needs
`"acknowledge_personal_sources": true` in the `PATCH` (otherwise
`409 personal_sources_require_acknowledgement`, with the count in
`detail.personal_sources`); unsharing takes effect at once. Someone else reading a
shared session gets an answer with empty `content`, no citations and
`redacted: true` when its context holds a document they may not read (the owner's
acknowledged personal documents excepted), and while it is still streaming; the
question stays visible. The owner always sees the full text.
While a session is shared, new answers never use personal documents, the owner's
included (the `melchior` phase event carries `personal_sources_disabled: true`):
personal pins are ignored and personal documents cannot be pinned
(`409 personal_document_in_shared_session`). A session cannot be shared while an answer
is streaming (`409 stream_in_progress`). Changes of a session's provider or model are
audited (`session.model_changed`).
