# Governance

Some actions need a second person or a fresh confirmation: making a personal document shared
when sharing review is on ([Configuration](configuration.md)), a tool call that changes something
([Tools](../guide/tools.md)), and restoring a deleted user. Proof of identity is asked for the
actions described below.

## Usage, budgets and TLP policy

**Usage and costs.** `GET /api/v1/usage/me` shows your own usage (answers to the
questions you asked, or asked again); `GET /api/v1/usage?group=day|provider|model|user|purpose` shows the whole
instance and needs `usage.read`. `purpose` (also a filter) tells answers (`answer`) from the
calls around them: `summary`, `suggestions`, `eval_answer`, `judge` and `model_check` (the
verification of a model added by hand), and `interrupted`, the steps of answers cut off by a
restart, whose tokens are an estimate; `answers` counts the first, `calls` all of them. Both take `from` and `to` (a day or a date-time, UTC;
the current month when neither is given) and return counts, tokens and a cost per
group, plus totals and the currency. They are numbers only: no title, text or session id,
and sessions the caller cannot read still count in the totals. A cost is the tokens times
the price valid when the answer was made; an answer without a known price makes the
cost of its group and of the totals `null`.

**Prices and budgets.** Prices are entered by an administrator (`providers.manage`) per
provider and model, per million input and output tokens, in the instance currency
(nothing is converted). `PUT /api/v1/usage/prices` takes the whole list: a changed price
is stored as a new row valid from now, so the cost of past answers never changes; a
provider and model left out of the list ends its price. `PUT /api/v1/usage/budgets`
takes the whole list of monthly budgets (`monthly_limit`, `warn_at_percent`, default 80,
and `hard_stop`): at the warning threshold the holders of `providers.manage` get one
notification per month; with `hard_stop` a turn on a provider whose month-to-date cost
reached the limit is refused with `409 budget_exceeded` before anything is searched or
sent. The hard stop also counts the worst case of every call still running on that provider,
in any process: answers (`MAGI_CHAT_MAX_TOKENS` output tokens each at the current price),
summaries, suggestions, evaluation answers and the judge (the output tokens each asked for).
A month can end above the limit by little more than their input tokens. Usage, costs and
month-to-date totals come from a usage ledger: deleting a session or a user never
lowers them (a deleted user's usage stays, under "Deleted user" and the id of the account). Prices, limits and costs are
returned as decimal strings; `PUT` accepts numbers or strings. A report covers at most
five years (`422 invalid_date` otherwise). Months are calendar months in UTC. Both lists can be read with `usage.read` or
`providers.manage`, and every change is audited with before and after.

**TLP policy and provider locality.** Every provider has a locality: `local` (runs on
your own infrastructure, the default for Ollama), `trusted` (an agreement you vetted) or
`external` (the default for Claude, Gemini and OpenAI), changed with `providers.manage`.
Moving a provider towards `local` also needs `collections.manage`; `local` is refused
(`422 locality_not_local`) unless the provider's base URL points at a local host
(loopback, a private or link-local address, `localhost`, a single-label name such as a
Compose service, or exactly `host.docker.internal`, `gateway.docker.internal` or
`host.containers.internal` for a model server on the machine running the containers), and a
change of base URL, project or location to a host that is not local resets the
locality to `external` unless the same request sets it.
The TLP policy says which localities may read documents of each TLP level; it is one
row for the instance (`GET /api/v1/tlp-policy` for everybody, `PUT` with
`collections.manage`). A document reaches a provider only if its collection allows it,
its own provider list (if any) allows it and the policy allows the provider's locality
for its TLP, in every search branch, for pinned documents and again right before the
request is sent. A document kept out by the policy is counted as an AT Field exclusion
with reason `tlp`. Default policy:

| TLP | local | trusted | external |
|---|---|---|---|
| RED | yes | no | no |
| AMBER+STRICT | yes | yes | no |
| AMBER | yes | yes | no |
| GREEN | yes | yes | yes |
| CLEAR | yes | yes | yes |

## Deleting a user

`POST /api/v1/users/{id}/delete` (permission `users.delete`, administrators only, never with an
API key; a role with `users.delete` must also hold `users.manage`, else
`422 delete_requires_manage`) deletes an account for good. It asks who is deleting for a code of their
authenticator app when MFA applies to them, for their password otherwise. Nobody can
delete themselves, the last account able to manage users and roles, or somebody who holds
permissions they lack.

- **Gone at once:** password, MFA, login sessions, API keys, places in other people's
  sessions with the feedback and the unsent attachments left there, drafts and pending
  requests to share a document. The name no longer shows anywhere in the application.
- **Kept for `MAGI_DELETED_USER_DAYS` (30), then purged for good:** personal documents
  (their files and the ones in the trash included), private notes, private sessions with
  their attachments, personal templates, personal instructions, session labels and pins,
  notifications and preferences. Nobody can read any of it: it never shows in search,
  lists, citations, counts, suggestions or exports. With `0` it goes with the deletion.
- **Kept, as written by "Deleted user":** shared documents, shared sessions, shared
  templates, comments on shared documents, questions asked in other people's sessions
  (with their attachments). The
  audit log and the usage ledger keep the id; audit events recorded before the deletion
  keep the username they were written with, because the log cannot be changed.
- When an answer that stays was built on a personal document, that document leaves an empty
  row behind (no title, text or file) that nobody can open: it keeps the answer withheld
  from whoever it was withheld from.
- **Shared sessions** pass to the named participant with write access who has been in them
  longest, by itself: they are notified, and the session says when it happened
  (`owner_transferred_at`). Nobody reads more than before because of it: the new owner keeps
  reading the earlier answers as the participant they were. Answers built on **personal
  documents of the deleted owner** are withheld from everybody from then on, the new owner
  included, whatever the deleted owner had accepted when sharing. The new owner's own
  personal documents are disclosed only after they accept it themselves. An answer that was
  being written at that moment is shown to the session like any other (its sources and saved
  prompt stay hidden from whoever may not read them). With no such participant (only readers, or shared with the team alone) the session is
  archived: its readers keep it (without the answers built on the deleted owner's personal
  documents), and a holder of `users.delete` may delete it
  (`DELETE /api/v1/sessions/{id}`), which gives no right to read it. It is deleted when its
  last reader is.
- The name is also removed from the saved prompts, and the summaries of the sessions where
  the user asked are made again without it. It stays in the audit events mentioned above,
  and wherever somebody, or a model, wrote it in a text.
- A running answer of the user is stopped first. If somebody reactivates the account before
  the rest is deleted, nothing more is (`409 account_reactivated`).
- Files are removed from the disk after the deletion. One that cannot be removed, or that a
  running backup needs, is tried again at start-up and every hour. The same sweep clears
  whatever of a deleted user a request under way may have left.

`GET /api/v1/users/{id}/deletion-preview` says beforehand what stays and which logins and
keys end, and for how many days the rest is kept (`retention_days`). How many personal
documents, private sessions or notes there are is **not** shown there.

While the material is kept, a holder of `users.manage` (never with an API key) can:

- list the pending deletions (`GET /api/v1/users/deletions`) and what each one holds
  (`GET /api/v1/users/deletions/{id}/items`: kind, title, size and dates, never a content
  or a download; every look is audited);
- **ask to restore** the account (`POST /api/v1/users/deletions/{id}/restore`), with another
  username if the old one was taken. **Another person** approves or rejects within 72 hours,
  both confirming who they are; who asked can withdraw. The second factor, API keys, logins,
  places in other people's sessions and sessions that passed to somebody else do not come
  back; a shared session nobody took over comes back archived;
- **purge** it at once (`POST /api/v1/users/deletions/{id}/purge`), confirming who they are as
  for a deletion.

A restore takes two people because it ends with a password to somebody else's private
sessions, notes and documents. The server generates that temporary password at the approval
and shows it once, to the approver only: who asks never sees it, and who approves cannot start
the restore. The user must change it at the first login. Rights are read again at the approval:
if who asked was deactivated, deleted or lost a permission, the request is void. A purge gives
nobody access to anything, so one person is enough.

With a single administrator nobody can approve, and MAGI does not make an exception by itself:
create a second one, or switch `MAGI_USER_RESTORE_SECOND_APPROVER` off (default on; also under
Status, Settings). Switched off, one person restores at once and receives the password.
Changing it in the application needs every permission and a confirmation of identity, is
audited, and is notified to everybody else who holds `users.manage`.

The rule protects against a single stolen session and a single mistake, not against a
determined manager acting under two names. Anybody who holds `users.manage` and every
permission of the role involved, not only a full administrator, can create a second account or
take one over, and approve with it. Every way to that takes a proof of identity (one's
password, or a code where MFA applies) and is audited: creating a role with `users.manage` or
adding it to one; creating a user with such a role or giving it to somebody; and, for somebody
who has it, reactivating the account, changing its e-mail address, resetting its password or
its MFA. Whoever approves knows the password until the user changes
it, and whoever runs the host sets the environment.

Asking, deciding and purging also need every permission of the deleted account's role
(`403 insufficient_privilege`). Deactivating (`is_active: false`) remains the simple
reversible choice.
