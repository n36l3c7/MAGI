"""Versioned API routers."""

from fastapi import APIRouter, Depends

from magi.casper.deps import guard_api_key_routes
from magi.casper.routes import (
    api_keys,
    attachments,
    audit,
    auth,
    chat_sessions,
    collections,
    comments,
    documents,
    entities,
    evaluation,
    exports,
    feedback,
    folders,
    integrations,
    live,
    mail,
    messages,
    nik,
    notifications,
    openapi,
    providers,
    roles,
    runs,
    search,
    session_labels,
    session_templates,
    settings,
    share_requests,
    sources,
    status,
    tlp_policy,
    usage,
    users,
)

api_router = APIRouter(prefix="/api/v1", dependencies=[Depends(guard_api_key_routes)])
api_router.include_router(auth.router)
api_router.include_router(api_keys.router)
api_router.include_router(users.router)
api_router.include_router(roles.router)
api_router.include_router(settings.router)
api_router.include_router(mail.router)
api_router.include_router(chat_sessions.router)
api_router.include_router(session_labels.router)
api_router.include_router(session_templates.router)
api_router.include_router(messages.router)
api_router.include_router(attachments.router)
api_router.include_router(feedback.router)
api_router.include_router(evaluation.router)
api_router.include_router(exports.router)
api_router.include_router(live.router)
api_router.include_router(notifications.router)
api_router.include_router(sources.router)
api_router.include_router(runs.router)
api_router.include_router(providers.router)
api_router.include_router(collections.router)
api_router.include_router(folders.router)
api_router.include_router(tlp_policy.router)
api_router.include_router(usage.router)
api_router.include_router(documents.router)
api_router.include_router(comments.router)
api_router.include_router(share_requests.router)
api_router.include_router(entities.router)
api_router.include_router(search.router)
api_router.include_router(audit.router)
api_router.include_router(status.router)
api_router.include_router(integrations.router)
api_router.include_router(nik.router)
api_router.include_router(openapi.router)
