# Sessions and models

A session is a chat with the model chosen for it.

**Chatting.** `POST /api/v1/sessions/{id}/messages` answers with Server-Sent Events:
`phase`, then one `delta` per piece of text, then `done` (message id, stop reason,
token usage) or `error` (kind and a safe message). Both turns are saved; a client
that disconnects leaves the answer marked `cancelled` with the text received so far.

```sh
curl -N -X POST http://localhost:8000/api/v1/sessions/$SESSION_ID/messages \
  -H "Authorization: Bearer $MAGI_TOKEN" -H "Content-Type: application/json" \
  -d '{"content": "Summarize the MITRE technique T1059."}'
```

Reasoning levels and what each provider is asked for are described under
[Model providers](../admin/providers.md); tools under [Tools and autonomous answers](tools.md).

## Attachments

Files and images can be attached to a question. They belong to the session: they are never
searched and never enter the knowledge base, unless somebody saves one as a document.

- `POST /api/v1/sessions/{id}/attachments`: a multipart form with `file` and, optionally,
  `tlp` (`amber` by default). It needs what asking needs (the `write` level, a session not
  archived, a floor nobody else holds). The file goes straight to the disk, up to
  `MAGI_MAX_ATTACHMENT_MB` (default 400, `413 file_too_large`); a question may carry any
  number of them. The type is read from the content, never from the name: PNG, JPEG, GIF
  and WebP images, PDF and UTF-8 text (`422 unsupported_file_type`, `invalid_encoding`,
  `image_invalid`, `empty_file`). The text of PDF files is read as in an import, OCR
  included; `text_status` says how it went (`ready`, `truncated`, `none`, `error`).
- `GET /sessions/{id}/attachments` lists your own not sent yet, and
  `PATCH /sessions/{id}/attachments/{attachment_id}` with `tlp` changes the level of one of
  them (`409 attachment_sent` afterwards).
- `DELETE /sessions/{id}/attachments/{attachment_id}`: before it is sent, you delete your
  own. After, who uploaded it or the owner of the session removes it: its name and TLP stay
  with the question (`removed: true`), while the file, its text and the saved prompt that
  quotes it are erased, and reading it answers `410 attachment_removed`. It is never sent to
  a model again. What a model already wrote from it stays, under the same TLP.
- `POST /sessions/{id}/messages` takes `attachment_ids`; messages carry `attachments`.
  Until it is sent only its author sees an attachment; then whoever reads the session does,
  like the question.
- `GET /sessions/{id}/attachments/{attachment_id}/content`: the file. Images are shown in
  place, everything else is a download, and nothing in it may run in the page.
- `POST /sessions/{id}/attachments/{attachment_id}/save-as-document` with `collection_id`
  and the other fields of an import (`folder_id` included): an ordinary import (so at most
  `MAGI_MAX_UPLOAD_MB`), with a TLP not lower than the attachment's (`422 tlp_too_low`).
  Images are saved too; their text is read by OCR.

**Limits.** One user may keep `MAGI_MAX_UNSENT_ATTACHMENT_GB` (default 10, `0` for no limit) in
files not sent yet (`413 attachment_quota_exceeded`). MAGI receives
`MAGI_ATTACHMENT_UPLOADS_PER_USER` files of a user at a time (default 4), all API processes
together: the others wait for
their turn, up to five minutes (`429 too_many_uploads`). A file that takes more than
`MAGI_ATTACHMENT_UPLOAD_TIMEOUT_SECONDS` (default 1800) to arrive is refused
(`408 upload_timeout`). The text of attachments is read by
`MAGI_ATTACHMENT_EXTRACTION_CONCURRENCY` readers (default 2), apart from those of the imports.

**Sharing.** Whoever reads a session can open every file sent in it, also those of variants
that are not the active one. `GET /sessions/{id}` counts them before you share
(`attachment_count`, and `attachment_inactive_count` for the ones the conversation does not
show); remove the ones that must not be seen. When somebody loses access to a session, the
files they had not sent yet are deleted.

**TLP.** A `TLP:...` marking found in the file, read as in an import, raises the level chosen
and never lowers it (`tlp_marked`, `tlp_raised`). Text files are read to their end, whatever
is kept of them; STIX and MISP files are told by their content, not by their name, and one that
ends half way counts as `red`. Of a PDF only the text kept is read: the first 800,000 characters.
The policy that decides which providers read a document decides for attachments
too. A question with an attachment the provider may not receive is refused before anything
is stored or sent (`409 attachment_tlp_blocked`, with `attachment_ids`), and the check is
repeated right before the request leaves. After a change of model, the turns built from an
attachment the new provider may not receive are left out of the history, and the `at_field`
phase names the attachment (`reason: "attachment_tlp"`).

**What the model gets.** Texts are sent escaped inside an `<attached_files>` block, marked
as untrusted data like the reference material; images go before the text of the question.
Attached texts share at most half of the context budget. What does not fit is cut, or left
out and only named, and the model is told so: `done` and the context of the answer give the
`status` of each file (`sent`, `cut`, `left_out`, `unreadable`), and so do the messages. Files of earlier questions
are sent again, newest first, while there is room. An image is refused with the question
when the provider does not take it: `422 model_without_vision` (when the provider says that
the model reads no images), `image_type_unsupported` (also an animated GIF for OpenAI), `image_too_large`,
`too_many_images`, each with `attachment_ids`. `GET /providers/{id}/models` says whether a
model has `vision` and `reasoning`, `null` when the provider does not tell.

A file uploaded and never sent with a question is removed after
`MAGI_UNSENT_ATTACHMENT_HOURS` (default 24). An answer built on attached files alone, with
no source of the knowledge base given to the model, has `grounding: "attachments"`.

## Answer language and personal instructions

The language of an answer is the session's `answer_language`, else the asker's preference,
else the instance setting `answer_language` (`MAGI_ANSWER_LANGUAGE`): `auto`, `it` or `en`.
With `auto` nothing is asked of the model; instructions of the session that name a language
win.

- `PUT /api/v1/auth/me/preferences` with `answer_language` (`null`: the instance setting).
- `PUT /api/v1/auth/me/instructions` with `instructions` (at most 4000 characters, empty
  to remove them): your own preferences, sent with the questions you ask. They rank below
  the instructions of the session and never change the rules about the reference material.
  Nobody else sees their text: the context of an answer says only that there were some
  (`personal_instructions: true`).

## More than one answer to a question

The last turn of a session can be asked again by whoever may ask in it. Each variant is a
question and an answer of its own, with its own checks (AT Field, TLP, budget, floor); one
is active and the session goes on from it.

- `POST /sessions/{id}/messages/{answer_id}/regenerate`: the same question to the
  session's current model.
- `POST /sessions/{id}/messages/{question_id}/edit` with `content` (and `attachment_ids`;
  omitted, those of the question are kept): the question with another text.
- `POST /sessions/{id}/messages/{answer_id}/compare` with `provider` and `model`: a second
  answer beside the active one, which stays active.
- `POST /sessions/{id}/messages/{answer_id}/activate`: go on from that variant.
- `GET /sessions/{id}/messages/{message_id}/variants`: every question and answer of the turn.

The first three stream like a question. A turn that is not the last is refused with
`409 not_last_turn`. Only active messages are listed, sent as history, summarised, searched,
counted in sources and feedback, and exported; an answer lists its `variants`. The others
stay readable, under the same rules as any answer.

A question asked again as it was, or compared, stays its author's (`asked_by`), whoever does
it: `regenerated_by` names them on the answer. The answer is theirs for everything else: it
is prepared with their permissions and preferences, counts in their usage, and only they see its
full saved prompt. An edited question is a new one, of whoever wrote it.
