# Notifications and e-mail

## Notifications

- **Notifications.** The bell lists events that concern you: added to a session or level
  changed, a document you pinned or cited got a new version, indexing of your document
  failed, feedback on your session, a provider down (for `providers.manage`), an
  evaluation run you started finished. Each kind can be switched off. A notification
  stores no text; titles are shown only while you may still read the target. At most
  500 are kept per user. Opening a session to the whole team invites every member who can open
  it, once; `session.team_shared` switches these invitations off on their own. `GET /api/v1/notifications/stream` (server-sent events) reports changes to
  your own notifications as ids and the unread count, whichever process made them; the
  polling endpoints work as before.

## E-mail

E-mail is off until an administrator [sets it up](../admin/email.md).

**Recovery.** The user asks with their username. If the account is active, has a password and
an address, a link goes to it: it works once, for 30 minutes. Using one ends the others, and so
do a change of password or address, a reset, deactivation and deletion.
The answer on the page is the same for every username.

Recovery sets a new password, signs out every session of the user and revokes their API keys,
clears a lockout and sends a notice. It does **not** sign the user in, does **not** remove the
second factor (a lost authenticator still needs a recovery code or an administrator) and does
not reactivate a disabled account. Whoever reads the user's mail can set their password: with
MFA off, that is enough to sign in.

**Alerts.** Off for everybody; each user switches them on per kind in their notification
preferences, for the kinds that can be mailed. They follow the in-app notification, and only
if the user may still see the thing when the mail is sent.
