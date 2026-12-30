# The web application

`docker compose up` also starts the web application at <http://127.0.0.1:8080>
(`MAGI_WEB_BIND` and `MAGI_WEB_PORT` change the address). It is a single-page
application served by nginx, which forwards `/api` and `/health` to the API
container, so the browser talks to one origin only.

- Sign in with a local account. A temporary password must be changed at first
  sign-in, and MFA enrolment is requested when the administrator requires it.
- **Sessions**: chat with the chosen model. While an answer arrives the three
  phases (Melchior, AT Field, Balthasar) are shown; each answer lists the sources
  it cites and the exact context that was sent.
- **Resources**: collections, document table, search, Markdown editor, versions
  with comparison, entities, import of PDF and text files, trash.
- **Entities**: every indicator found in the documents (IP addresses, domains, hashes,
  CVE, ASN, MITRE techniques, URLs, email addresses, file names) has a page with the
  documents that hold it, the indicators it appears with and the sessions that cited
  those documents. A document page lists the documents related to it by shared
  indicators, rarest first. Only documents you can read are counted.
- **Status**: the three modules around one verdict, with the details described under
  [Status page](../admin/status.md). "Console
  view" (`/status/console`) is the same data on a full screen, meant for a display
  that stays on; `Esc` goes back. Both redraw every 30 seconds.

Every object that can be acted on (a session, a message, a source, a document, a
collection, a version, a provider, a member, a role, a log entry) has a context menu:
right-click, `Shift+F10` or the menu key. It offers the same actions as the buttons,
limited to what the role allows. `Shift` + right-click opens the browser's own menu.

Keyboard: `Ctrl+K` (`Cmd+K` on macOS) opens the command palette, which searches
pages, sessions, collections and documents; `N` starts a session; `G` then `S`, `R`,
`M`, `T` or `X` goes to Sessions, Resources, Models, Team or Status; `/` focuses the
search field of the page; `?` lists every shortcut available where you are.

The interface is in English; Italian can be chosen as the interface language.
