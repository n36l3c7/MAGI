# First administrator

The quickest way is the web page: while MAGI has no user, the first visit to the web
application asks you to create the administrator (see [Install](install.md)).

Nobody can self-register. While MAGI has no user, the web application asks the first visitor
to create the administrator. The administrator then creates the other accounts.

The command line does the same, and remains the way to add an administrator when the web page
is not an option (it prompts for the password, or reads `MAGI_ADMIN_PASSWORD`):

```sh
docker compose exec api python -m magi.cli create-admin --username admin   # or: podman compose
```

With the backend running on the host, use `uv run python -m magi.cli ...` from `backend/`, for this
and every other `magi.cli` command.

To unlock an account or reset a password from the command line, see
[Users, roles and permissions](../admin/users.md).
