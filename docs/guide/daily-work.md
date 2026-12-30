# Daily work

- **Labels and pins.** Your own, seen by nobody else. `GET/POST /api/v1/session-labels`,
  `PATCH/DELETE /api/v1/session-labels/{id}` (at most 100),
  `PUT/DELETE /api/v1/session-labels/{id}/sessions/{session_id}` and
  `PUT/DELETE /api/v1/sessions/{id}/pin`. `GET /api/v1/sessions?label=&pinned=` filters;
  pinned sessions come first.
- **Export and print.** A session or a document can be downloaded as Markdown
  (`GET /api/v1/sessions/{id}/export`, `GET /api/v1/documents/{id}/export`) or printed to
  PDF from the browser. A session also exports as Word (`?format=docx`), and one answer
  with its question as either
  (`GET /api/v1/sessions/{id}/messages/{message_id}/export?format=docx|markdown`). The file holds only what the person exporting may read: withheld
  answers become one fixed line, unreadable sources are left out, and the TLP in the
  header is the strictest over the readable documents used and the files attached to the
  questions; when an answer is withheld from you it is RED, whatever that answer used. Every export is audited.
- **Search in sessions.** `GET /api/v1/sessions/search?q=` finds questions and answers in
  the sessions you may read: words in Italian and English, and IP addresses, hashes and
  CVE ids matched exactly. Answers withheld from you are never found nor counted.
