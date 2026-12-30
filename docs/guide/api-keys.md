# Personal API keys

A personal API key lets a script or a tool call the API as you. Keys are managed in the
web application (user menu, **API keys**) or under `/api/v1/api-keys`, with a login
session. Creating a key needs the `api_keys.use` permission (held by the predefined
roles); listing and revoking your own keys does not. Send the key in
the `Authorization` header; the value below is a placeholder:

```sh
curl -H "Authorization: Bearer magi_<id>_<secret>" http://127.0.0.1:8000/api/v1/sessions
```

The whole key is shown once, when it is created; only a hash of the secret is stored.
`magi_<id>` stays visible and identifies the key in the list and in the audit log.

**What a key can do.** The scopes of a key are fixed when it is created: the ones you
choose, or all the permissions you hold then that a key may carry. A permission you gain
later is never added to an existing key. A request made with a key has those scopes,
narrowed to what its owner still holds at that moment. It never carries `users.manage`, `users.delete`,
`roles.manage`, `providers.manage`,
`settings.manage`, `collections.manage`, `audit.read`,
`documents.review`, `comments.moderate`, `sessions.autonomy`, `sessions.tools.approve` or
`integrations.manage`.

**What a key cannot call**, whatever its scopes (`403 not_allowed_with_api_key`):
everything under `/auth` (login, passwords, MFA), `/api-keys`, another user's keys,
password reset, MFA reset and deletion under `/users`, and the draft and floor of a collaborative
session. Asking questions and reading the live stream of a session are allowed.

**Lifetime.**

- Every key expires: you choose the days, up to `api_key_max_days`
  (`MAGI_API_KEY_MAX_DAYS`, default 90, also editable in the web app). The owner is
  notified before a key expires.
- A user can have at most 10 active keys.
- Creating a key asks you to confirm who you are: a fresh code of the authenticator app
  when MFA applies to you (enabled, or required for your role; recovery codes are not
  accepted), your current password otherwise. Repeated wrong attempts lock the account.
- The owner can revoke a key, and so can an administrator with `users.manage` who holds
  every permission of the owner's role (otherwise `403 insufficient_privilege`).
  Revocation is immediate.
- **Changing or resetting the password, resetting MFA and deactivating the account revoke
  all of the user's keys permanently:** they have to be created again.
- A key stops working while the owner's role lacks `api_keys.use`. It is also refused
  while the owner has a password to change or MFA to enrol.

**Failed attempts.** After 20 failed attempts in a minute from one address, further
failing key authentications from that address answer `429 too_many_requests` with
`Retry-After`; requests with a valid key are not affected. The count is kept in the
database, for all API processes together. Behind a reverse proxy set the trusted proxies
(see [Behind a reverse proxy](../admin/network.md#behind-a-reverse-proxy); `MAGI_TRUSTED_PROXIES` for a proxy
that reaches the API directly), otherwise all clients share the proxy's address and one
limit.
