"""Permission catalogue.

The backend checks permissions, never role names. Roles are named sets of the
permissions listed here.
"""

from collections.abc import Iterable
from typing import Final

SESSIONS_USE: Final = "sessions.use"
SESSIONS_COLLABORATE: Final = "sessions.collaborate"
DOCUMENTS_READ_SHARED: Final = "documents.read_shared"
DOCUMENTS_WRITE_OWN: Final = "documents.write_own"
DOCUMENTS_EDIT_SHARED: Final = "documents.edit_shared"
DOCUMENTS_SHARE_OWN: Final = "documents.share_own"
ENTITIES_EDIT: Final = "entities.edit"
COLLECTIONS_MANAGE: Final = "collections.manage"
PROVIDERS_MANAGE: Final = "providers.manage"
USERS_MANAGE: Final = "users.manage"
ROLES_MANAGE: Final = "roles.manage"
AUDIT_READ: Final = "audit.read"
SETTINGS_MANAGE: Final = "settings.manage"
FEEDBACK_READ: Final = "feedback.read"
EVALUATION_READ: Final = "evaluation.read"
EVALUATION_MANAGE: Final = "evaluation.manage"
USAGE_READ: Final = "usage.read"

PERMISSIONS: Final[dict[str, str]] = {
    SESSIONS_USE: "Create and use chat sessions",
    SESSIONS_COLLABORATE: "Ask questions in sessions shared with write access",
    DOCUMENTS_READ_SHARED: "Read shared documents",
    DOCUMENTS_WRITE_OWN: "Create and edit own documents",
    DOCUMENTS_EDIT_SHARED: "Edit shared documents",
    DOCUMENTS_SHARE_OWN: "Make own documents shared",
    ENTITIES_EDIT: "Correct extracted entities",
    COLLECTIONS_MANAGE: "Manage collections",
    PROVIDERS_MANAGE: "Manage model providers",
    USERS_MANAGE: "Manage users",
    ROLES_MANAGE: "Manage roles",
    AUDIT_READ: "Read the audit log",
    SETTINGS_MANAGE: "Manage instance security settings",
    FEEDBACK_READ: "Review feedback left on answers",
    EVALUATION_READ: "Read evaluation cases and runs",
    EVALUATION_MANAGE: "Manage evaluation cases and start evaluation runs",
    USAGE_READ: "Read usage and costs of every user and provider",
}

ALL_PERMISSIONS: Final[frozenset[str]] = frozenset(PERMISSIONS)

READER_PERMISSIONS: Final[frozenset[str]] = frozenset(
    {SESSIONS_USE, SESSIONS_COLLABORATE, DOCUMENTS_READ_SHARED, DOCUMENTS_WRITE_OWN}
)
EDITOR_PERMISSIONS: Final[frozenset[str]] = READER_PERMISSIONS | {
    DOCUMENTS_EDIT_SHARED,
    DOCUMENTS_SHARE_OWN,
    ENTITIES_EDIT,
    EVALUATION_READ,
}
ADMIN_PERMISSIONS: Final[frozenset[str]] = ALL_PERMISSIONS

# Permissions the system `admin` role can never lose, so the instance stays manageable.
ADMIN_LOCKED_PERMISSIONS: Final[frozenset[str]] = frozenset({USERS_MANAGE, ROLES_MANAGE})


def is_known(permission: str) -> bool:
    return permission in ALL_PERMISSIONS


def unknown_permissions(permissions: Iterable[str]) -> set[str]:
    """Return the entries that are not in the catalogue."""
    return {p for p in permissions if p not in ALL_PERMISSIONS}


def effective(permissions: Iterable[str]) -> frozenset[str]:
    """Permissions that are in the catalogue; stale entries grant nothing."""
    return frozenset(p for p in permissions if p in ALL_PERMISSIONS)
