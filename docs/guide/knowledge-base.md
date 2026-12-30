# Knowledge base and resources

Documents live in collections. A document is either **native** (Markdown written in
MAGI) or **imported** (PDF or plain text: the original file is kept untouched and the
extracted text is what gets edited and searched). Every content save creates a new
version; metadata changes (title, tags, TLP, collection) do not. Deleting a document
is soft: it leaves search but stays readable from the sessions that cited it.

`GET /api/v1/documents` lists the documents the caller may see, filtered by
`collection_id`, `kind`, `doc_type`, `tag`, `tlp`, `visibility` (`personal` or
`shared`), `scope` (`all`, `mine`, `shared`), `deleted` and a title search `q`, and
sorted with `sort` (`updated_at`, `created_at`, `title`, `doc_type`, `tlp` by
strictness) and `order` (`asc`, `desc`; default newest change first). `total` counts
what the filters match.

In Resources several documents can be selected and moved, tagged, given a TLP or a
visibility, deleted or restored at once, up to 200 per request through
`POST /api/v1/documents/bulk`. Each document is checked as if it were changed alone, so
one that is refused does not stop the others.

## Collections

Every member can list collections (`GET /api/v1/collections`); `collections.manage` is
needed to change them. `POST` creates one with a name, a description and its allowed
providers (the AT Field list, validated against the configured providers); `PATCH`
changes any of these and archives or restores it with `{"archived": true | false}`;
`DELETE` removes it.

- An **archived** collection receives no new documents (create, import, move and "save
  as research" answer `409 collection_archived`), cannot be chosen for a session or have
  its documents pinned, and is left out of search and of every answer. Its documents
  stay readable in lists, in session sources and through citations. A collection chosen
  for a session before it was archived stays in the selection but contributes nothing.
- At least one collection always stays active (`409 last_active_collection`).
- A collection can be deleted only when it holds no document at all, soft-deleted ones
  included (`409 collection_not_empty`), and no session selects it
  (`409 collection_in_use`). When the cause is something the caller may not see (someone
  else's personal document or private session) the answer is `409 collection_held`, which
  does not say which of the two it is. What is left of the documents of deleted users does not count:
  it moves to another collection and reaches no provider it could not reach before.
  Archiving leaves selections as they are.
- Narrowing the allowed providers takes effect on the next request, for retrieved
  passages, pinned documents and history alike. A provider that is disabled stays in
  the lists but cannot be used; enabling it again restores it wherever it was allowed.
  Providers cannot be deleted.
- History pairs built from documents of a collection archived since are left out of
  later answers (counted as `history_archived` in the token composition).

Every change is audited with its before and after values; a change of the allowed
providers also records how many documents inherit the list (`documents_affected`).

## Folders

A collection can hold a tree of folders, at most 8 deep and 5000 in all
(`409 too_many_folders`), with names unique among siblings
whatever their case. The collection stays the boundary of permissions and of the AT Field:
a folder only says where a document is shown. Reading the tree needs a document permission,
every change `documents.edit_shared`
(`GET`/`POST /api/v1/collections/{id}/folders`, `PATCH`/`DELETE /api/v1/folders/{id}`).
`POST /documents`, `POST /documents/import` and `PATCH /documents/{id}` take `folder_id`,
and `GET /documents?folder_id=<id>|root` lists one folder. Moving does not index anything
again. Deleting a folder moves what it holds to its parent (a sub-folder whose name is taken
there becomes `name (2)`); it never says whether it held something the caller cannot see.
Counts include only the documents the caller may see.

## Indicator files, images and OCR

`POST /documents/import` also accepts **STIX 2.1 bundles**, **MISP event JSON** and
**indicator lists** (CSV or TXT, one indicator per line or `type,value[,comment]`,
defanged values allowed). The format is decided from the content, never from the
extension alone; ordinary JSON, prose CSV, text and Markdown follow the normal path
(JSON and CSV files that are not an indicator format are refused as
`unsupported_file_type`). The original file is stored untouched. The searchable text is
a Markdown rendering (heading, description, one table per indicator type, relations);
`text_source` is `structured` and `import_format` is `stix`, `misp` or `ioc_list`. The
indicators read from structured fields are stored as entity corrections that survive
re-indexing and are reported with source `import`. A TLP marking in the file is used
when the upload did not choose one; when the upload chose a less strict level the
file's level is applied and the response lists it in `warnings`, each with a `code`, its
`params` and an English `message`. The strictest marking anywhere in the file counts, also a
`TLP:...` written in plain text, in any file type. Text is untrusted, though: it can raise
the level but never lower it below `amber`; only the marking fields of STIX and MISP can.
A marking in text counts when it stands alone: its own line, a header or footer, the first
or last lines, the front matter. Inside a sentence it changes nothing and is reported as the
warning `tlp_mention_found`, with the passage. Of the marking definitions of a STIX bundle
only those an object refers to count. In an indicator list every marking counts.
`tlp=as_stated` (the same as leaving `tlp` out) asks for exactly this, and `tlp_source`
says where the applied level comes from. Files are untrusted:
strings are length-capped and escaped, nesting depth, object count and size are
limited (`422 structured_too_deep` / `structured_too_large`), and no reference in the
file is ever fetched.

**Images** (PNG, JPEG, GIF and WebP, told by their content) are imported too: the original
is kept untouched and the searchable text is what OCR reads on the picture (`text_source`
`ocr`), under the same memory and time limits. When OCR is disabled, not installed, or
finds nothing, the document is still created with an empty text and the warning
`image_no_text`, which says why. A TLP marking read in the image can raise the level, as in
any text.

PDF pages with fewer than 20 characters of text are read with OCR (`pdftoppm` and
`tesseract`, Italian and English) inside the same isolated extraction process, one page
at a time. `text_source` becomes `ocr` or `mixed` and the version keeps the page count,
the OCR page count and the confidence (0-100) per page. `MAGI_OCR_ENABLED` (default
true), `MAGI_OCR_MAX_PAGES` (50) and `MAGI_OCR_TIMEOUT_SECONDS` (120, for the whole
document) set the limits. The backend image installs `tesseract-ocr` (with the Italian
and English data) and `poppler-utils`; when the programs are missing, OCR is disabled or
a limit is hit, the text layer is kept and the import note says so. Each of the two programs
may use up to `MAGI_OCR_MEMORY_MB` of memory (1024, at least 256, `0` for no limit;
not applied on Windows); a page that needs more is skipped and reported with the warning
`ocr_memory_limit`.

Exposing a document to more model providers (removing its own provider list, or
moving it to a collection that allows more) is reserved to its author and to
collection managers. Audit events about personal documents are shown only to the
user who caused them.

## Search

`POST /api/v1/search` with `{"query": "...", "collection_ids": [...], "provider_id":
"claude", "exclude_document_ids": [...], "limit": 10, "group_by_document": false}`
returns chunks of the current versions only, with title, heading path, snippet,
scores and the reasons each chunk matched:

| Reason | Meaning |
|---|---|
| `exact` | Literal match of an identifier or quoted phrase (`10.0.0.1`, a hash, `CVE-2024-3094`, `srv-dc01.corp.local`, `"lateral movement"`), or full-text match of the query words |
| `semantic` | Close in meaning to the query (embedding similarity) |
| `entity` | Holds an entity found in the query (IP, domain, hash, CVE, ASN, MITRE technique), including manual corrections |

Semantic matches that no other branch found are dropped below
`MAGI_SEARCH_SEMANTIC_MIN_SIMILARITY` (cosine, default 0.78), so unrelated text does not
fill the results. Results from the three branches are fused with Reciprocal Rank Fusion
(`MAGI_SEARCH_WEIGHT_*`, `MAGI_SEARCH_RRF_K`); a chunk that matches an identifier always
ranks above chunks that only match in meaning. Defanged indicators in the query
(`10[.]0[.]0[.]1`, `hxxp://evil[.]com`) are matched like the plain form. Personal
documents of other users, deleted documents and collections that do not allow the
given provider are excluded inside the search queries. Each result has a `heading_id`, one
of the `headings` of the document (`GET /api/v1/documents/{id}`), to open it at that section.

`GET /api/v1/sessions?q=` filters the session list by title and by the questions and
answers the caller may read; `GET /api/v1/feedback?q=` by the comment text.

How documents are indexed, re-ranked and embedded is described under
[Search and indexing](../admin/search-indexing.md).
