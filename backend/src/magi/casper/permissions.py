"""Permission catalogue.

The backend checks permissions, never role names. Roles are named sets of the
permissions listed here.
"""

from collections.abc import Iterable
from typing import Final

SESSIONS_USE: Final = "sessions.use"
SESSIONS_COLLABORATE: Final = "sessions.collaborate"
SESSIONS_AUTONOMY: Final = "sessions.autonomy"
SESSIONS_TOOLS_APPROVE: Final = "sessions.tools.approve"
DOCUMENTS_READ_SHARED: Final = "documents.read_shared"
DOCUMENTS_WRITE_OWN: Final = "documents.write_own"
DOCUMENTS_EDIT_SHARED: Final = "documents.edit_shared"
DOCUMENTS_SHARE_OWN: Final = "documents.share_own"
ENTITIES_EDIT: Final = "entities.edit"
COLLECTIONS_MANAGE: Final = "collections.manage"
PROVIDERS_MANAGE: Final = "providers.manage"
USERS_MANAGE: Final = "users.manage"
USERS_DELETE: Final = "users.delete"
ROLES_MANAGE: Final = "roles.manage"
AUDIT_READ: Final = "audit.read"
SETTINGS_MANAGE: Final = "settings.manage"
FEEDBACK_READ: Final = "feedback.read"
EVALUATION_READ: Final = "evaluation.read"
EVALUATION_MANAGE: Final = "evaluation.manage"
USAGE_READ: Final = "usage.read"
API_KEYS_USE: Final = "api_keys.use"
COMMENTS_WRITE: Final = "comments.write"
COMMENTS_MODERATE: Final = "comments.moderate"
DOCUMENTS_REVIEW: Final = "documents.review"
TEMPLATES_MANAGE: Final = "templates.manage"
INTEGRATIONS_MANAGE: Final = "integrations.manage"
NIK_USE: Final = "integrations.nik.use"
NIK_WRITE: Final = "integrations.nik.write"
NIK_SESSIONS: Final = "integrations.nik.sessions"
NIK_SESSIONS_FOLLOW: Final = "integrations.nik.sessions.follow"

PERMISSIONS: Final[dict[str, str]] = {
    SESSIONS_USE: "Create and use chat sessions",
    SESSIONS_COLLABORATE: "Ask questions in sessions shared with write access",
    SESSIONS_AUTONOMY: "Let the answers of own sessions go on by themselves for more steps",
    SESSIONS_TOOLS_APPROVE: "Confirm tool calls that change something, where they can write",
    DOCUMENTS_READ_SHARED: "Read shared documents",
    DOCUMENTS_WRITE_OWN: "Create and edit own documents",
    DOCUMENTS_EDIT_SHARED: "Edit shared documents",
    DOCUMENTS_SHARE_OWN: "Make own documents shared",
    ENTITIES_EDIT: "Correct extracted entities",
    COLLECTIONS_MANAGE: "Manage collections",
    PROVIDERS_MANAGE: "Manage model providers",
    USERS_MANAGE: "Manage users",
    USERS_DELETE: "Delete users with their personal documents and private sessions",
    ROLES_MANAGE: "Manage roles",
    AUDIT_READ: "Read the audit log",
    SETTINGS_MANAGE: "Manage instance security settings",
    FEEDBACK_READ: "Review feedback left on answers",
    EVALUATION_READ: "Read evaluation cases and runs",
    EVALUATION_MANAGE: "Manage evaluation cases and start evaluation runs",
    USAGE_READ: "Read usage and costs of every user and provider",
    API_KEYS_USE: "Create and use personal API keys",
    COMMENTS_WRITE: "Comment on documents they can read",
    COMMENTS_MODERATE: "Delete and resolve anyone's comments on documents they can read",
    DOCUMENTS_REVIEW: "Decide requests to share a document, reading the submitted version",
    TEMPLATES_MANAGE: "Create and edit session templates shared with the team",
    INTEGRATIONS_MANAGE: "Connect other systems and choose which of their operations are tools",
    NIK_USE: "Let answers read from Nik, and see what they read there",
    NIK_WRITE: "Let answers change something in Nik, each time after a confirmation",
    NIK_SESSIONS: "Start and follow sessions from a Nik playbook, with an API key",
    NIK_SESSIONS_FOLLOW: "Take part in every session a Nik playbook starts",
}

ALL_PERMISSIONS: Final[frozenset[str]] = frozenset(PERMISSIONS)

READER_PERMISSIONS: Final[frozenset[str]] = frozenset(
    {
        SESSIONS_USE,
        SESSIONS_COLLABORATE,
        DOCUMENTS_READ_SHARED,
        DOCUMENTS_WRITE_OWN,
        API_KEYS_USE,
        COMMENTS_WRITE,
    }
)
EDITOR_PERMISSIONS: Final[frozenset[str]] = READER_PERMISSIONS | {
    SESSIONS_AUTONOMY,
    SESSIONS_TOOLS_APPROVE,
    DOCUMENTS_EDIT_SHARED,
    DOCUMENTS_SHARE_OWN,
    ENTITIES_EDIT,
    EVALUATION_READ,
    TEMPLATES_MANAGE,
    NIK_USE,
}
ADMIN_PERMISSIONS: Final[frozenset[str]] = ALL_PERMISSIONS

# Permissions the system `admin` role can never lose, so the instance stays manageable.
ADMIN_LOCKED_PERMISSIONS: Final[frozenset[str]] = frozenset({USERS_MANAGE, ROLES_MANAGE})

# What a personal API key may ever carry, whatever its owner holds. Reviewing discloses
# someone else's personal document and moderating removes other people's words: both are
# left to a person who is signed in, and so is deciding what a run may do.
KEY_ALLOWED_PERMISSIONS: Final[frozenset[str]] = ALL_PERMISSIONS - {
    USERS_MANAGE,
    USERS_DELETE,
    ROLES_MANAGE,
    PROVIDERS_MANAGE,
    SETTINGS_MANAGE,
    COLLECTIONS_MANAGE,
    AUDIT_READ,
    DOCUMENTS_REVIEW,
    COMMENTS_MODERATE,
    SESSIONS_AUTONOMY,
    SESSIONS_TOOLS_APPROVE,
    INTEGRATIONS_MANAGE,
}

# All that the run of a playbook may do, whatever else its service user holds. What lets it go on
# by itself is not here: that is a setting of the integration.
PLAYBOOK_PERMISSIONS: Final[frozenset[str]] = frozenset(
    {SESSIONS_USE, DOCUMENTS_READ_SHARED, NIK_USE, NIK_WRITE, NIK_SESSIONS}
)


def is_known(permission: str) -> bool:
    return permission in ALL_PERMISSIONS


def unknown_permissions(permissions: Iterable[str]) -> set[str]:
    """Return the entries that are not in the catalogue."""
    return {p for p in permissions if p not in ALL_PERMISSIONS}


def effective(permissions: Iterable[str]) -> frozenset[str]:
    """Permissions that are in the catalogue; stale entries grant nothing."""
    return frozenset(p for p in permissions if p in ALL_PERMISSIONS)


def for_keys(owner: Iterable[str]) -> frozenset[str]:
    """The permissions of ``owner`` that a key of theirs may carry."""
    return effective(owner) & KEY_ALLOWED_PERMISSIONS


def through_key(owner: Iterable[str], scopes: Iterable[str] | None) -> frozenset[str]:
    """Permissions of a request made with an API key: the owner's current ones that a key
    may carry and that are in ``scopes``. No scopes, no permissions."""
    return for_keys(owner) & frozenset(scopes or ())


def for_playbooks(owner: Iterable[str]) -> frozenset[str]:
    """What the runs of playbooks may do for the service user who holds ``owner``."""
    return effective(owner) & PLAYBOOK_PERMISSIONS
