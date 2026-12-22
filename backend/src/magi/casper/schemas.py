"""Request and response models for the Casper API."""

import uuid
from collections.abc import Collection
from datetime import datetime
from typing import Annotated, Any, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from magi.casper import permissions as permission_catalogue
from magi.casper.models import LoginState
from magi.casper.security import PASSWORD_MAX_LENGTH

Password = Annotated[str, StringConstraints(min_length=1, max_length=PASSWORD_MAX_LENGTH)]
TotpCode = Annotated[str, StringConstraints(min_length=6, max_length=10)]
RecoveryCode = Annotated[str, StringConstraints(min_length=8, max_length=40)]


def no_nul(value: str) -> str:
    """PostgreSQL text cannot hold it: refused here, not by a failing statement."""
    if "\x00" in value:
        raise ValueError("NUL characters are not allowed")
    return value


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    username: str
    display_name: str
    email: str | None
    role_id: uuid.UUID
    is_active: bool
    must_change_password: bool
    mfa_enabled: bool
    created_at: datetime
    last_login_at: datetime | None


class RoleRef(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=150)
    password: Password
    # "bearer": the token is returned in the body. "cookie": it is set as an
    # HttpOnly cookie and not returned.
    transport: Literal["bearer", "cookie"] = "bearer"


class LoginResponse(BaseModel):
    state: LoginState
    token: str | None
    expires_at: datetime


class SecondFactor(BaseModel):
    """Exactly one of a TOTP code or a recovery code."""

    code: TotpCode | None = None
    recovery_code: RecoveryCode | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> Self:
        if (self.code is None) == (self.recovery_code is None):
            raise ValueError("Provide exactly one of code or recovery_code")
        return self


class MfaVerifyRequest(SecondFactor):
    pass


class SessionInfo(BaseModel):
    state: LoginState
    restriction: str | None
    expires_at: datetime


class Capabilities(BaseModel):
    """The sections the interface shows that depend on more than one permission, as the
    routes behind them enforce it. Display only: every route checks again."""

    # Reading runs and cases: ``evaluation.read`` and the shared documents.
    evaluation: bool
    resources: bool
    entities: bool
    reviews: bool
    session_templates: bool
    team: bool

    @classmethod
    def of(cls, granted: Collection[str]) -> "Capabilities":
        catalogue = permission_catalogue

        def any_of(*wanted: str) -> bool:
            return any(p in granted for p in wanted)

        documents = any_of(catalogue.DOCUMENTS_READ_SHARED, catalogue.DOCUMENTS_WRITE_OWN)
        return cls(
            evaluation=catalogue.EVALUATION_READ in granted
            and catalogue.DOCUMENTS_READ_SHARED in granted,
            resources=documents,
            entities=documents,
            reviews=any_of(catalogue.DOCUMENTS_SHARE_OWN, catalogue.DOCUMENTS_REVIEW),
            session_templates=any_of(catalogue.SESSIONS_USE, catalogue.TEMPLATES_MANAGE),
            team=any_of(
                catalogue.USERS_MANAGE,
                catalogue.ROLES_MANAGE,
                catalogue.AUDIT_READ,
                catalogue.SETTINGS_MANAGE,
            ),
        )


class MeResponse(BaseModel):
    user: UserOut
    role: RoleRef
    permissions: list[str]
    capabilities: Capabilities
    mfa_required: bool
    session: SessionInfo
    # Instance default of the model knowledge switch of new sessions.
    model_knowledge_default: bool
    # Whether the instance allows suggested follow-ups (each session has its own switch).
    suggestions_enabled: bool
    # Whether making a personal document shared needs somebody's review. Who holds
    # ``documents.review`` shares their own without one.
    sharing_review_required: bool


class PasswordChangeRequest(BaseModel):
    current_password: Password
    new_password: Password


class SessionStateResponse(BaseModel):
    state: LoginState
    restriction: str | None


class MfaEnrollResponse(BaseModel):
    secret: str
    otpauth_uri: str


class MfaEnrollRequest(BaseModel):
    password: Password


class MfaConfirmRequest(BaseModel):
    code: TotpCode


class RecoveryCodesResponse(BaseModel):
    recovery_codes: list[str]


class MfaDisableRequest(SecondFactor):
    password: Password


class RecoveryCodesRequest(BaseModel):
    password: Password
    code: TotpCode


# --- pagination ----------------------------------------------------------------------


class Page[T](BaseModel):
    """Shape shared by every list endpoint."""

    items: list[T]
    total: int
    limit: int
    offset: int


# --- users ---------------------------------------------------------------------------

Username = Annotated[
    str, StringConstraints(strip_whitespace=True, pattern=r"^[A-Za-z0-9][A-Za-z0-9._@+-]{0,149}$")
]
DisplayName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Email = Annotated[
    str,
    StringConstraints(strip_whitespace=True, max_length=320, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$"),
]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class UserCreate(StrictModel):
    username: Username
    display_name: DisplayName
    email: Email | None = None
    role_id: uuid.UUID
    # Temporary password chosen by the admin; the user must change it at first login.
    password: Password


class UserUpdate(StrictModel):
    display_name: DisplayName | None = None
    email: Email | None = None
    role_id: uuid.UUID | None = None
    is_active: bool | None = None

    @model_validator(mode="after")
    def _no_null_required_fields(self) -> Self:
        for name in ("display_name", "role_id", "is_active"):
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        return self


class PasswordResetRequest(StrictModel):
    password: Password


# --- roles ---------------------------------------------------------------------------

RoleName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
RoleDescription = Annotated[str, StringConstraints(max_length=1000)]


def _check_permissions(values: list[str]) -> list[str]:
    unknown = permission_catalogue.unknown_permissions(values)
    if unknown:
        raise ValueError(f"Unknown permissions: {', '.join(sorted(unknown))}")
    return sorted(set(values))


class PermissionOut(BaseModel):
    name: str
    description: str


class RoleOut(BaseModel):
    id: uuid.UUID
    name: str
    description: str
    is_system: bool
    mfa_required: bool
    permissions: list[str]
    user_count: int
    created_at: datetime
    updated_at: datetime


class RoleBriefOut(BaseModel):
    """A role as seen by someone who assigns roles but does not manage them."""

    id: uuid.UUID
    name: str
    description: str
    is_system: bool


class RoleCreate(StrictModel):
    name: RoleName
    description: RoleDescription = ""
    mfa_required: bool = False
    permissions: list[str] = Field(default_factory=list)

    _validate_permissions = field_validator("permissions")(_check_permissions)


class RoleUpdate(StrictModel):
    name: RoleName | None = None
    description: RoleDescription | None = None
    mfa_required: bool | None = None
    permissions: list[str] | None = None

    @field_validator("permissions")
    @classmethod
    def _validate_permissions(cls, value: list[str] | None) -> list[str] | None:
        return None if value is None else _check_permissions(value)

    @model_validator(mode="after")
    def _no_null_fields(self) -> Self:
        for name in self.model_fields_set:
            if getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        return self


# --- settings ------------------------------------------------------------------------


class SecuritySettings(StrictModel):
    mfa_required_for_all: bool


# --- chat sessions -------------------------------------------------------------------

SessionTitle = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)
]
ProviderName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
ModelName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class ChatSessionCreate(StrictModel):
    """Without a template, ``title``, ``provider`` and ``model`` are required. With one, what
    is given here wins over the template's value (``provider`` and ``model`` together)."""

    template_id: uuid.UUID | None = None
    title: SessionTitle | None = None
    provider: ProviderName | None = None
    model: ModelName | None = None
    # Answers may add the model's general knowledge, always labelled. Omitted: the
    # instance default (``MAGI_MODEL_KNOWLEDGE_DEFAULT``).
    model_knowledge: bool | None = None
    # Suggested follow-ups in this session, while the instance allows them. Omitted: on.
    suggestions_enabled: bool | None = None

    @model_validator(mode="after")
    def _complete(self) -> Self:
        if self.template_id is None:
            for name in ("title", "provider", "model"):
                if getattr(self, name) is None:
                    raise ValueError(f"{name} is required")
        elif (self.provider is None) != (self.model is None):
            raise ValueError("provider and model are chosen together")
        return self


class ChatSessionUpdate(StrictModel):
    title: SessionTitle | None = None
    provider: ProviderName | None = None
    model: ModelName | None = None
    # Legacy switch: ``shared`` opens the session to the team for reading (if it was not
    # open already), ``private`` removes team access and every member.
    visibility: Literal["private", "shared"] | None = None
    team_access: Literal["none", "read", "write"] | None = None
    archived: bool | None = None
    model_knowledge: bool | None = None
    suggestions_enabled: bool | None = None
    # Needed to share a session whose answers used documents that are still personal.
    acknowledge_personal_sources: bool = False

    @model_validator(mode="after")
    def _no_null_fields(self) -> Self:
        for name in self.model_fields_set:
            if getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        if {"visibility", "team_access"} <= self.model_fields_set:
            raise ValueError("visibility and team_access cannot be changed together")
        return self


SessionLevel = Literal["owner", "write", "read"]


class ChatSessionOut(BaseModel):
    id: uuid.UUID
    owner_id: uuid.UUID
    owner_display_name: str
    # The owner's account was deleted and nobody could take the session over.
    owner_deleted: bool
    owned: bool
    title: str
    provider: str
    model: str
    visibility: Literal["private", "shared"]
    team_access: Literal["none", "read", "write"]
    # The caller's effective level (``write`` only with ``sessions.collaborate``).
    my_level: SessionLevel
    model_knowledge: bool
    suggestions_enabled: bool
    # Sent to the model with every question; copied from a template, null without them.
    instructions: str | None
    created_at: datetime
    updated_at: datetime
    archived_at: datetime | None
    # When the session passed to its present owner, because the one before was deleted.
    owner_transferred_at: datetime | None


class TemplateAppliedOut(BaseModel):
    """What a new session took from its template, and how much of it was left out."""

    template_id: uuid.UUID
    # A first question to propose: it was not sent.
    first_message: str | None
    # Collections deleted or archived since.
    collections_dropped: int
    # Pinned documents the caller cannot read (or deleted since)...
    pins_unavailable: int
    # ...that the session's provider may not read or whose collection is archived...
    pins_not_allowed: int
    # ...or beyond the limit of pinned documents.
    pins_over_limit: int


class ChatSessionCreatedOut(ChatSessionOut):
    # Null without a template.
    template: TemplateAppliedOut | None = None


MemberLevelName = Literal["read", "write"]


class SessionMemberPut(StrictModel):
    level: MemberLevelName
    # Needed when this first member shares a session whose answers used personal
    # documents of the owner.
    acknowledge_personal_sources: bool = False


class SessionMemberOut(BaseModel):
    user_id: uuid.UUID
    display_name: str
    deleted: bool = False
    level: MemberLevelName
    added_at: datetime


class SessionSearchHitOut(BaseModel):
    """A question or answer matching a session search. ``snippet`` is plain text with the
    matched terms between U+0001 and U+0002, never HTML."""

    session_id: uuid.UUID
    title: str
    message_id: uuid.UUID
    role: Literal["user", "assistant"]
    created_at: datetime
    snippet: str
    rank: float


class SessionSearchOut(BaseModel):
    items: list[SessionSearchHitOut]
    total: int


class MemberCandidateOut(BaseModel):
    """An active user the owner may invite. Never their email, username or role."""

    id: uuid.UUID
    display_name: str


# --- messages ------------------------------------------------------------------------

MESSAGE_MAX_LENGTH = 100_000


class MessageCreate(StrictModel):
    content: Annotated[str, StringConstraints(min_length=1, max_length=MESSAGE_MAX_LENGTH)]

    @field_validator("content")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("content must not be blank")
        return no_nul(value)


class CitationOut(BaseModel):
    label: str
    document_id: uuid.UUID
    version: int
    title: str
    heading_path: str = ""
    # State of the document's review now.
    review_overdue: bool = False
    last_reviewed_at: datetime | None = None


GroundingName = Literal["sourced", "partial", "none"]
FeedbackRatingName = Literal["up", "down"]
FeedbackReasonName = Literal["wrong_source", "missing_source", "invented", "incomplete", "other"]


class MyFeedbackOut(BaseModel):
    """The caller's own feedback on an answer."""

    rating: FeedbackRatingName
    reasons: list[FeedbackReasonName] = Field(default_factory=list)
    note: str | None = None


class FeedbackSummaryOut(BaseModel):
    up: int
    down: int


class AskerOut(BaseModel):
    id: uuid.UUID
    display_name: str
    # The account was deleted: the name is only a placeholder.
    deleted: bool = False


class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    seq: int
    role: Literal["user", "assistant"]
    # Who asked (user messages); None for answers.
    author_id: uuid.UUID | None = None
    author_display_name: str | None = None
    author_deleted: bool = False
    # Who asked: the author of a question, and for an answer whoever asked its question.
    # Known to every reader of the session, withheld answers included.
    asked_by: AskerOut | None = None
    content: str
    status: Literal["complete", "streaming", "error", "cancelled"]
    provider: str | None
    model: str | None
    input_tokens: int | None
    output_tokens: int | None
    stop_reason: str | None
    error_kind: str | None
    created_at: datetime
    completed_at: datetime | None
    # Sources the answer cited that the caller may read.
    citations: list[CitationOut] = Field(default_factory=list)
    # Someone else's shared session only: the answer was built from a document the
    # caller may not read (or is still streaming), so its text is withheld ("").
    redacted: bool = False
    # Answers: how the saved text rests on its sources; None for questions, older
    # answers, answers without text and withheld answers.
    grounding: GroundingName | None = None
    # Answers: the session's model knowledge switch for that turn; None when withheld.
    model_knowledge: bool | None = None
    # Answers: up to three suggested follow-up questions. Text written by a model:
    # show it as plain text, never send it without the user. Empty when withheld.
    suggestions: list[str] = Field(default_factory=list)
    # Answers the caller may read: their own feedback and the counts of all feedback.
    my_feedback: MyFeedbackOut | None = None
    feedback_summary: FeedbackSummaryOut | None = None


# --- audit ---------------------------------------------------------------------------


class AuditEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    at: datetime
    actor_id: uuid.UUID | None
    actor_username: str | None
    action: str
    target_type: str
    target_id: str | None
    # Public id of the API key the action was made with, if any.
    api_key_public_id: str | None
    details: dict[str, Any]


# --- API keys --------------------------------------------------------------------------

ApiKeyName = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=80, pattern=r"^[^\x00-\x1f\x7f]+$"
    ),
]


class ApiKeyCreate(StrictModel):
    name: ApiKeyName
    # The upper bound is an instance setting: checked by the service.
    expires_in_days: int
    # None: every permission the owner holds now that a key may carry.
    scopes: Annotated[list[str], Field(max_length=100)] | None = None
    # A TOTP code when MFA applies to the owner, their current password otherwise.
    mfa_code: Annotated[str, StringConstraints(max_length=32)] | None = None
    current_password: Annotated[str, StringConstraints(max_length=PASSWORD_MAX_LENGTH)] | None = (
        None
    )


class IdentityConfirmation(StrictModel):
    """Who is signed in proves it again: a TOTP code when MFA applies to them, their
    current password otherwise."""

    mfa_code: Annotated[str, StringConstraints(max_length=32)] | None = None
    current_password: Annotated[str, StringConstraints(max_length=PASSWORD_MAX_LENGTH)] | None = (
        None
    )


class DeletionPreviewOut(BaseModel):
    """What stays (shared with the team, shown as written by a deleted user) and which
    accesses end. Personal documents, private sessions and private notes are deleted too:
    how many there are is known to their author only, and never returned."""

    model_config = ConfigDict(from_attributes=True)

    user_id: uuid.UUID
    username: str
    display_name: str
    # Kept.
    shared_documents: int
    shared_sessions: int
    shared_templates: int
    comments: int
    # Ended.
    active_logins: int
    active_keys: int
    # What ``DELETE`` asks the caller for: a TOTP code, or else their password.
    mfa_required: bool
    password_required: bool


class ApiKeyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    public_id: str
    scopes: list[str] | None
    created_at: datetime
    expires_at: datetime
    last_used_at: datetime | None
    last_used_ip: str | None
    revoked_at: datetime | None


class ApiKeyCreatedOut(ApiKeyOut):
    # The key itself: shown once, never stored.
    key: str


class ApiKeyListOut(BaseModel):
    items: list[ApiKeyOut]
    # Permissions no key can carry, whatever its owner holds.
    forbidden_scopes: list[str]
    max_days: int
    max_keys: int
    # What creating a key needs, exactly one of the two: a fresh TOTP code
    # (``mfa_code``) or the current password (``current_password``).
    mfa_required: bool
    password_required: bool


class UserApiKeysOut(BaseModel):
    items: list[ApiKeyOut]
