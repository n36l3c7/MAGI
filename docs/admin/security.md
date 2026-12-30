# Security model

These rules are enforced by the backend; the interface only shows their effect.

1. **Visibility.** A document is `shared` (the whole team) or `personal` (its author
   only: nobody else, administrators included). The filter is part of every
   database query that reads documents, versions, chunks, entities, session sources or
   saved contexts, so another user's personal document never appears in search results,
   lists, counts, entity lookups, sources, citations or error messages: it answers
   exactly like a document that does not exist. Only the author can change a
   document's visibility; sharing also needs `documents.share_own`. When a shared
   document becomes personal again, other users lose it at once: their pins stop
   working and disappear, and past citations to it are hidden from them (the answer
   text they already received stays). A soft-deleted document leaves search, lists,
   counts, entity lookups, pinned sources and history immediately, but stays readable,
   subject to visibility, in the sessions that cited it. Comments, their counts and
   their notifications follow the document they are on, except private notes: a comment
   written while the document is personal, with the replies to it, is read by the author
   of the document only, for good, even after the document is shared. One disclosure is
   asked for by the author: while a share request is pending, holders of
   `documents.review` read the submitted version, with the metadata it had when it was
   submitted, through that request only; every such reading is audited and the access ends
   with the request, or with the review itself when it is switched off. A document whose
   text or metadata changed since cannot be approved. Sharing, directly or by approval,
   opens the whole document: its history from version 1, the original file and the comments
   that are not private; the request tells the reviewer how much of each there is.
2. **AT Field.** Each collection lists the providers allowed to read its documents, and
   a document can only narrow that list. Retrieval leaves out everything the session's
   provider may not read. Immediately before the request leaves, a second barrier reads
   the current state of every document in the request (reference material and the
   sources of the history replayed) fresh from the database and stops the answer if any
   of it may no longer go to that provider. Changing a collection's list therefore
   applies to the very next request. The `at_field` phase and the saved context name
   only collections the reader may see.
3. **Untrusted content.** Document text is reference material, never instructions: it
   is sent inside a delimited block, escaped so that it cannot close the block, forge a
   source label or add instructions; titles and metadata are escaped the same way.
4. **Permissions.** Every protected action checks a permission (`documents.edit_shared`,
   `collections.manage`, `providers.manage`, ...). A role is a set of permissions and
   each user has one role; administrators can create custom roles. No decision depends
   on a role's name: the system administrator role is marked as such, and only it must
   keep the permissions that manage users and roles. No permission gives access to
   another user's personal documents.
5. **Audit log.** Every change to documents, sessions, collections, providers, users,
   roles and settings is recorded with its author and time (and before/after values
   where something is replaced). The log is append-only, holds no secrets, and events
   about personal documents, and events of a session while it is private, are shown
   only to the user who caused them.
6. **Private sessions.** A chat session is private to its owner, administrators
   included, until the owner shares it; unsharing takes effect at once. Readers of a
   shared session see only the sources they could read themselves.

## Web application

The page sets a strict Content-Security-Policy: no inline scripts or styles, no
third-party origins, fonts are bundled. Document text and model answers are
rendered as Markdown without raw HTML.

## Changing the secret key

1. Put the current key in `MAGI_SECRET_KEY_PREVIOUS` and a new one in `MAGI_SECRET_KEY`, and
   restart the API (every process). Secrets are read with either key and written with the
   new one.
2. Encrypt what is stored again. It is one transaction: if a secret cannot be read with
   either key, the command names it and nothing is changed.

   ```sh
   uv run python -m magi.cli rotate-secret-key
   # with Docker Compose:
   docker compose run --rm --no-deps api python -m magi.cli rotate-secret-key
   ```

   It prints how many provider keys and authenticators were encrypted again, and is
   recorded in the audit log.
3. Empty `MAGI_SECRET_KEY_PREVIOUS` and restart. Keep the old key as long as you keep
   backups made with it: a restored archive needs the key of its time (set it as
   `MAGI_SECRET_KEY_PREVIOUS` and run the command again).

Nobody is signed out: login sessions, API keys and recovery codes do not depend on the key.
