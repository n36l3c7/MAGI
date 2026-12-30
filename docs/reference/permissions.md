# Permissions

The backend checks permissions, never role names. A role is a set of these; each user has
one role. The default roles are `reader`, `editor` and `admin`, and an administrator can create
custom ones. `users.manage` and `roles.manage` can never be removed from the `admin` role.
The last column says whether a [personal API key](../guide/api-keys.md) may carry the permission.

| Permission | Allows | reader | editor | admin | API key |
|---|---|---|---|---|---|
| `sessions.use` | Create and use chat sessions | yes | yes | yes | yes |
| `sessions.collaborate` | Ask questions in sessions shared with write access | yes | yes | yes | yes |
| `sessions.autonomy` | Let the answers of own sessions go on by themselves for more steps |  | yes | yes |  |
| `sessions.tools.approve` | Confirm tool calls that change something, where they can write |  | yes | yes |  |
| `documents.read_shared` | Read shared documents | yes | yes | yes | yes |
| `documents.write_own` | Create and edit own documents | yes | yes | yes | yes |
| `documents.edit_shared` | Edit shared documents |  | yes | yes | yes |
| `documents.share_own` | Make own documents shared |  | yes | yes | yes |
| `entities.edit` | Correct extracted entities |  | yes | yes | yes |
| `collections.manage` | Manage collections |  |  | yes |  |
| `providers.manage` | Manage model providers |  |  | yes |  |
| `users.manage` | Manage users |  |  | yes |  |
| `users.delete` | Delete users with their personal documents and private sessions |  |  | yes |  |
| `roles.manage` | Manage roles |  |  | yes |  |
| `audit.read` | Read the audit log |  |  | yes |  |
| `settings.manage` | Manage instance security settings |  |  | yes |  |
| `feedback.read` | Review feedback left on answers |  |  | yes | yes |
| `evaluation.read` | Read evaluation cases and runs |  | yes | yes | yes |
| `evaluation.manage` | Manage evaluation cases and start evaluation runs |  |  | yes | yes |
| `usage.read` | Read usage and costs of every user and provider |  |  | yes | yes |
| `api_keys.use` | Create and use personal API keys | yes | yes | yes | yes |
| `comments.write` | Comment on documents they can read | yes | yes | yes | yes |
| `comments.moderate` | Delete and resolve anyone's comments on documents they can read |  |  | yes |  |
| `documents.review` | Decide requests to share a document, reading the submitted version |  |  | yes |  |
| `templates.manage` | Create and edit session templates shared with the team |  | yes | yes | yes |
| `integrations.manage` | Connect other systems and choose which of their operations are tools |  |  | yes |  |
| `integrations.nik.use` | Let answers read from Nik, and see what they read there |  | yes | yes | yes |
| `integrations.nik.write` | Let answers change something in Nik, each time after a confirmation |  |  | yes | yes |
| `integrations.nik.sessions` | Start and follow sessions from a Nik playbook, with an API key |  |  | yes | yes |
| `integrations.nik.sessions.follow` | Take part in every session a Nik playbook starts |  |  | yes | yes |
