# Users, roles and permissions

Every user has one role and a role is a set of permissions: see the
[permissions list](../reference/permissions.md). The first account is described under
[First administrator](../get-started/first-administrator.md).

## Recovering access from the command line

Two more commands help when nobody with the right permissions can log in. Both are
recorded in the audit log with the actor `cli`:

```sh
# Clear the failed-login counter and the 15-minute lockout
uv run python -m magi.cli unlock --username alice

# Set a temporary password (prompted, or MAGI_ADMIN_PASSWORD); the user must change
# it at next login and all of the user's sessions are signed out
uv run python -m magi.cli reset-password --username alice
```

## Sessions without an owner

- **Sessions without an owner.** `GET /api/v1/sessions/ownerless` (`users.delete`) lists the
  sessions of deleted users that nobody took over (id, archive date, member and message
  counts, never a title or content), to delete them with `DELETE /api/v1/sessions/{id}`.
