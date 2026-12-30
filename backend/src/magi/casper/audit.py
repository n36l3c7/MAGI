"""Audit log recording.

Events are added to the caller's database session, so they commit or roll back
together with the change they describe. The log is append-only: this module has
no update or delete path, and none must be added elsewhere.
"""

import enum
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper.models import AuditEvent, User


class AuditAction(enum.StrEnum):
    LOGIN_SUCCEEDED = "login.succeeded"
    LOGIN_FAILED = "login.failed"
    LOGIN_LOCKED = "login.locked"
    PASSWORD_CHANGED = "password.changed"  # noqa: S105
    PASSWORD_RESET = "password.reset"  # noqa: S105
    # Recovery by e-mail: asked for and mailed; asked for and nothing mailed; used; a link
    # that does not work.
    RECOVERY_REQUESTED = "recovery.requested"
    RECOVERY_NOT_SENT = "recovery.not_sent"
    RECOVERY_COMPLETED = "recovery.completed"
    RECOVERY_FAILED = "recovery.failed"
    MAIL_SETTINGS_CHANGED = "settings.mail_changed"
    MAIL_TEST_SENT = "settings.mail_tested"
    MFA_ENROLLED = "mfa.enrolled"
    MFA_DISABLED = "mfa.disabled"
    MFA_RESET = "mfa.reset"
    MFA_RECOVERY_CODES_REGENERATED = "mfa.recovery_codes_regenerated"
    USER_CREATED = "user.created"
    USER_UPDATED = "user.updated"
    USER_DEACTIVATED = "user.deactivated"
    USER_UNLOCKED = "user.unlocked"
    USER_DELETED = "user.deleted"
    # While the material of a deleted user is kept: who looked at the list of it, the
    # account given back, the material removed for good.
    USER_DELETION_VIEWED = "user.deletion_viewed"
    USER_RESTORED = "user.restored"
    # The request that comes before a restore, and how it ended (``magi.casper.user_restore``).
    USER_RESTORE_REQUESTED = "user.restore_requested"
    USER_RESTORE_WITHDRAWN = "user.restore_withdrawn"
    USER_RESTORE_APPROVED = "user.restore_approved"
    USER_RESTORE_REJECTED = "user.restore_rejected"
    USER_RESTORE_EXPIRED = "user.restore_expired"
    USER_RESTORE_VOIDED = "user.restore_voided"
    USER_PURGED = "user.purged"
    ROLE_CREATED = "role.created"
    ROLE_UPDATED = "role.updated"
    ROLE_DELETED = "role.deleted"
    ROLE_ASSIGNED = "role.assigned"
    # Written by ``rotate-secret-key``: how many stored secrets were encrypted again.
    ENCRYPTION_KEY_ROTATED = "settings.encryption_key_rotated"
    SETTINGS_SECURITY_CHANGED = "settings.security_changed"
    SESSION_CREATED = "session.created"
    SESSION_UPDATED = "session.updated"
    SESSION_DELETED = "session.deleted"
    SESSION_SHARED = "session.shared"
    SESSION_UNSHARED = "session.unshared"
    SESSION_MEMBER_ADDED = "session.member_added"
    SESSION_MEMBER_REMOVED = "session.member_removed"
    SESSION_MEMBER_LEVEL_CHANGED = "session.member_level_changed"
    SESSION_TEAM_ACCESS_CHANGED = "session.team_access_changed"
    SESSION_MODEL_CHANGED = "session.model_changed"
    SESSION_SOURCE_PINNED = "session.source_pinned"
    SESSION_SOURCE_EXCLUDED = "session.source_excluded"
    SESSION_SOURCE_CLEARED = "session.source_cleared"
    SESSION_COLLECTIONS_UPDATED = "session.collections_updated"
    SESSION_SAVED_AS_DOCUMENT = "session.saved_as_document"
    SESSION_EXPORTED = "session.exported"
    ATTACHMENT_UPLOADED = "attachment.uploaded"
    # Before it was sent; after, it is removed and leaves its name.
    ATTACHMENT_DELETED = "attachment.deleted"
    ATTACHMENT_REMOVED = "attachment.removed"
    # Files never sent, deleted together: they expired, or their author lost the session.
    ATTACHMENTS_UNSENT_REMOVED = "attachment.unsent_removed"
    ATTACHMENT_TLP_CHANGED = "attachment.tlp_changed"
    ATTACHMENT_SAVED_AS_DOCUMENT = "attachment.saved_as_document"
    # Variants of the last turn of a session (the target is the new, or chosen, answer).
    ANSWER_REGENERATED = "answer.regenerated"
    QUESTION_EDITED = "question.edited"
    ANSWER_COMPARED = "answer.compared"
    ANSWER_ACTIVATED = "answer.activated"
    # A new allowance of steps after an answer that a limit ended.
    ANSWER_CONTINUED = "answer.continued"
    # The process that wrote an answer stopped; the answer was resumed from its steps
    # (``automatic``, or by the actor).
    ANSWER_INTERRUPTED = "answer.interrupted"
    ANSWER_RESUMED = "answer.resumed"
    # Tool calls that change something: the decision (``expired``: nobody took it), then
    # the call itself, as it starts and once its outcome is known.
    TOOL_CALL_APPROVED = "tool_call.approved"
    TOOL_CALL_DENIED = "tool_call.denied"
    TOOL_CALL_EXECUTED = "tool_call.executed"
    TOOL_CALL_FINISHED = "tool_call.finished"
    # A question of the model: a reply, or none in time.
    TOOL_CALL_ANSWERED = "tool_call.answered"
    TOOL_CALL_UNANSWERED = "tool_call.unanswered"
    TOOL_APPROVAL_REVOKED = "tool_approval.revoked"
    TOOL_UPDATED = "tool.updated"
    VERDICT_SET = "session.verdict_set"
    INTEGRATION_CREATED = "integration.created"
    INTEGRATION_UPDATED = "integration.updated"
    INTEGRATION_DELETED = "integration.deleted"
    INTEGRATION_PROBED = "integration.probed"
    INTEGRATION_TESTED = "integration.tested"
    INTEGRATION_REFRESHED = "integration.refreshed"
    INTEGRATION_ACCOUNT_SET = "integration.account_set"
    # A playbook asked something in a session it had started, or stopped its answer.
    INTEGRATION_RUN_STARTED = "integration.run_started"
    INTEGRATION_RUN_STOPPED = "integration.run_stopped"
    # The owner was deleted: ``to`` is who took the session over, null for nobody.
    SESSION_OWNER_CHANGED = "session.owner_changed"
    PROVIDER_UPDATED = "provider.updated"
    PROVIDER_TESTED = "provider.tested"
    # Models added by hand, and capability overrides.
    PROVIDER_MODEL_ADDED = "provider.model_added"
    PROVIDER_MODEL_UPDATED = "provider.model_updated"
    PROVIDER_MODEL_REMOVED = "provider.model_removed"
    COLLECTION_CREATED = "collection.created"
    COLLECTION_UPDATED = "collection.updated"
    COLLECTION_DELETED = "collection.deleted"
    FOLDER_CREATED = "folder.created"
    FOLDER_RENAMED = "folder.renamed"
    FOLDER_MOVED = "folder.moved"
    FOLDER_DELETED = "folder.deleted"
    DOCUMENT_CREATED = "document.created"
    DOCUMENT_IMPORTED = "document.imported"
    DOCUMENT_CONTENT_UPDATED = "document.content_updated"
    DOCUMENT_VERSION_RESTORED = "document.version_restored"
    DOCUMENT_METADATA_UPDATED = "document.metadata_updated"
    DOCUMENT_VISIBILITY_CHANGED = "document.visibility_changed"
    DOCUMENT_DELETED = "document.deleted"
    DOCUMENT_RESTORED = "document.restored"
    DOCUMENT_REINDEX_REQUESTED = "document.reindex_requested"
    DOCUMENT_EXPORTED = "document.exported"
    ENTITY_OVERRIDE_ADDED = "entity.override_added"
    ENTITY_OVERRIDE_REMOVED = "entity.override_removed"
    AT_FIELD_BLOCKED = "at_field.blocked"
    TLP_POLICY_UPDATED = "tlp_policy.updated"
    SETTINGS_UPDATED = "settings.updated"
    SETTINGS_RESET = "settings.reset"
    PRICES_UPDATED = "usage.prices_updated"
    BUDGETS_UPDATED = "usage.budgets_updated"
    FEEDBACK_SET = "feedback.set"
    FEEDBACK_REMOVED = "feedback.removed"
    EVALUATION_CASE_CREATED = "evaluation.case_created"
    EVALUATION_CASE_DRAFTED = "evaluation.case_drafted"
    EVALUATION_CASE_UPDATED = "evaluation.case_updated"
    EVALUATION_CASE_DELETED = "evaluation.case_deleted"
    EVALUATION_CASES_IMPORTED = "evaluation.cases_imported"
    EVALUATION_RUN_STARTED = "evaluation.run_started"
    EVALUATION_RUN_DELETED = "evaluation.run_deleted"
    API_KEY_CREATED = "api_key.created"
    API_KEY_REVOKED = "api_key.revoked"
    DOCUMENT_REVIEWED = "document.reviewed"
    COMMENT_CREATED = "comment.created"
    COMMENT_EDITED = "comment.edited"
    COMMENT_DELETED = "comment.deleted"
    COMMENT_RESOLVED = "comment.resolved"
    COMMENT_REOPENED = "comment.reopened"
    SHARE_REQUEST_CREATED = "share_request.created"
    SHARE_REQUEST_VIEWED = "share_request.viewed"
    SHARE_REQUEST_APPROVED = "share_request.approved"
    SHARE_REQUEST_REJECTED = "share_request.rejected"
    SHARE_REQUEST_WITHDRAWN = "share_request.withdrawn"
    SESSION_TEMPLATE_CREATED = "session_template.created"
    SESSION_TEMPLATE_UPDATED = "session_template.updated"
    SESSION_TEMPLATE_DELETED = "session_template.deleted"
    # Written by the command line with plain SQL (``magi.backup``).
    BACKUP_CREATED = "backup.created"
    BACKUP_RESTORED = "backup.restored"


class AuditTarget(enum.StrEnum):
    USER = "user"
    ROLE = "role"
    SETTINGS = "settings"
    SESSION = "session"
    PROVIDER = "provider"
    COLLECTION = "collection"
    FOLDER = "folder"
    DOCUMENT = "document"
    MESSAGE = "message"
    TOOL = "tool"
    TOOL_CALL = "tool_call"
    EVALUATION_CASE = "evaluation_case"
    EVALUATION_RUN = "evaluation_run"
    API_KEY = "api_key"
    SHARE_REQUEST = "share_request"
    SESSION_TEMPLATE = "session_template"
    BACKUP = "backup"
    INTEGRATION = "integration"


# Keys that may never appear in audit details, at any depth.
_FORBIDDEN_KEY_PARTS = ("password", "secret", "token", "otp", "api_key", "private_key")
_FORBIDDEN_KEYS = frozenset(
    {
        "code",
        "codes",
        "code_hash",
        "recovery_code",
        "recovery_codes",
        # Identify content or indicators: would reveal personal material to auditors.
        "sha256",
        "entity_id",
    }
)
# Set on every document event: events of personal documents are shown only to their
# actor (``GET /audit``).
PERSONAL_KEY = "personal"
# ``info`` entry of a request's database session: the public id of the API key the request
# was made with. Set where the caller is authenticated, so every event recorded through
# that session names the key.
API_KEY_INFO = "api_key_public_id"
# ``info`` entry of the session of a bulk request: the id every event it records carries,
# so that they can be read together.
BULK_ID_INFO = "bulk_id"


class AuditDetailsError(ValueError):
    """Audit details contain a key reserved for secrets."""


def _check_details(value: Any, path: str = "details") -> None:
    if isinstance(value, Mapping):
        for key, inner in value.items():
            k = str(key).lower()
            if k in _FORBIDDEN_KEYS or any(part in k for part in _FORBIDDEN_KEY_PARTS):
                raise AuditDetailsError(f"Secret-like key {path}.{key} is not allowed in audit")
            _check_details(inner, f"{path}.{key}")
    elif isinstance(value, list | tuple):
        for i, inner in enumerate(value):
            _check_details(inner, f"{path}[{i}]")


def record(
    session: AsyncSession,
    actor: User | None,
    action: AuditAction | str,
    target_type: AuditTarget | str,
    target_id: uuid.UUID | str | None,
    details: Mapping[str, Any] | None = None,
    *,
    actor_username: str | None = None,
    at: datetime | None = None,
    personal: bool | None = None,
    api_key_public_id: str | None = None,
) -> AuditEvent:
    """Add an audit event to ``session``. The caller commits.

    ``actor_username`` overrides the name kept on the event (for example the
    name typed in a failed login, or ``cli``). ``personal`` is mandatory for document
    events: whether the document was personal when the event was written.
    ``api_key_public_id`` is needed only outside the request's own session (see
    ``API_KEY_INFO``).
    """
    payload = dict(details or {})
    if BULK_ID_INFO in session.info:
        payload[BULK_ID_INFO] = session.info[BULK_ID_INFO]
    _check_details(payload)
    if str(target_type) == AuditTarget.DOCUMENT.value:
        if personal is None:
            raise AuditDetailsError("Document events must state whether they are personal")
        payload[PERSONAL_KEY] = personal
    elif personal is not None:
        payload[PERSONAL_KEY] = personal
    event = AuditEvent(
        at=at or datetime.now(UTC),
        actor_id=actor.id if actor is not None else None,
        actor_username=(actor_username or (actor.username if actor is not None else None)),
        action=str(action),
        target_type=str(target_type),
        target_id=str(target_id) if target_id is not None else None,
        api_key_public_id=api_key_public_id or session.info.get(API_KEY_INFO),
        details=payload,
    )
    if event.actor_username is not None:
        event.actor_username = event.actor_username[:150]
    session.add(event)
    return event
