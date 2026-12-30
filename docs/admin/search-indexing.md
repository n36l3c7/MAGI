# Search and indexing

## Indexing

After each content save the document is `pending`. A background worker inside the
API process picks it up (`indexing`), splits the current version into chunks, embeds
them and marks it `ready` (or `error`, with a short reason in `index_error`).

- Chunks follow the Markdown structure: sections by heading, then paragraphs packed to
  about 350 tokens (never more than 480; the model reads at most 512). Fenced code
  blocks and tables are not split unless they are too long on their own. Each chunk
  carries its heading path (`Incident > Containment`).
- Each chunk is identified by a hash of its text and heading path. Saving a new
  version re-embeds only the chunks that changed; boundaries are content-defined, so an
  edit usually touches one or two chunks.
- Old versions keep their chunks, so citations to them keep resolving.
- `POST /documents/{id}/versions/{n}/restore` saves the content of version `n` as a new
  version, by the rules of a content save (`409 already_current` when nothing would change).
- Entities (IPs, domains, hashes, CVEs, AS numbers, MITRE techniques) are extracted
  per chunk; manual corrections (`/documents/{id}/entities/overrides`) survive
  re-indexing.
- A document left `indexing` by a crash returns to `pending` after
  `MAGI_INDEXER_STUCK_SECONDS` without a heartbeat (a running job refreshes it).
- Limits: at most `MAGI_MAX_CHUNKS_PER_DOCUMENT` chunks (beyond that the document is
  marked `error`) and a cap on stored entities per chunk and per document. Until a
  document is indexed, its entity list is computed from the beginning of the text and
  flagged `partial`.

Imported PDFs are read in a separate process, killed after
`MAGI_EXTRACTION_TIMEOUT_SECONDS` (`422 extraction_timeout`); uploads over
`MAGI_MAX_UPLOAD_MB` are rejected while they stream. A soft-deleted document can be
restored with `POST /documents/{id}/restore` by its author, or by an editor of shared
documents when it is shared.

Queue documents again from the command line (or with `POST /documents/{id}/reindex`):

```sh
docker compose exec api python -m magi.cli reindex --all
docker compose exec api python -m magi.cli reindex --document <id>
```

After upgrading to 0.11.0, run the entity extraction once over the documents indexed
before it, so that they get the new URL, email address and file name entities. It reads
the stored chunks and does not re-embed anything; it is safe to run again, works in
batches and prints its progress. Documents it reports as not matching their chunks need
a full `reindex`.

```sh
docker compose exec api python -m magi.cli reindex-entities --all
docker compose exec api python -m magi.cli reindex-entities --document <id>
```

Downgrading the database below 0.11.0 (`alembic downgrade 0009`) is refused while it
would lose entity corrections (URL, email or file name entities, indicators from
structured imports); set `MAGI_ALLOW_LOSSY_DOWNGRADE=1` to accept the loss.

## Re-ranking (optional)

With `MAGI_RERANK_ENABLED` (default off, editable in the web app) the first
`MAGI_RERANK_TOP_N` results of the hybrid search (default 30) are read again, together with
the question, by a small multilingual cross-encoder and put in a better order. Each result
then also carries `rerank_score`; the original `score`, `scores` and `reasons` do not change.
Identifier and entity matches always stay on top, and a full-text match is never moved below
a match in meaning that it was above.

The model (`cross-encoder/mmarco-mMiniLMv2-L12-H384-v1`, about 470 MB) runs locally on CPU
with the same runtime as the embedding model and is downloaded to the same cache the first
time a search needs it. Another one can be set with `MAGI_RERANK_MODEL` as
`owner/name@<commit hash>`; the repository must hold `onnx/model.onnx` and `tokenizer.json`.
A model whose two files take more than 2 GiB is refused before the download.
While the model is loading, or if it is missing or too slow, searches keep the hybrid order,
and the status page details (`reranker`) say why.

## Embedding model

Embeddings come from `intfloat/multilingual-e5-base` (768 dimensions, Italian and
English), run locally on CPU with ONNX Runtime. The model (about 1.1 GB) is downloaded
from Hugging Face on the first indexing into `MAGI_MODEL_CACHE_DIR` (default
`<MAGI_DATA_DIR>/models`, inside the `magi-data` volume in Compose); nothing is
downloaded before that. Air-gapped installs can pre-fill that directory.

Another model can be configured with `MAGI_EMBEDDING_MODEL`, together with
`MAGI_EMBEDDING_REVISION` set to a commit hash of its repository: an unpinned model is
refused, so the weights can never change under an existing index. It must produce
768-dimensional vectors.

The model used to build the index is recorded in the database. **Changing
`MAGI_EMBEDDING_MODEL` requires re-indexing everything**: until the recorded model and
the configured one agree, indexing stops and search answers `503`. The model is fixed
for the instance; to switch, clear the index and the recorded model, then run
`reindex --all`.
