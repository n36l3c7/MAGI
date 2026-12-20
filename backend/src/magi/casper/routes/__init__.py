"""Versioned API routers."""

from fastapi import APIRouter

from magi.casper.routes import (
    audit,
    auth,
    chat_sessions,
    messages,
    providers,
    roles,
    settings,
    users,
)

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(auth.router)
api_router.include_router(users.router)
api_router.include_router(roles.router)
api_router.include_router(settings.router)
api_router.include_router(chat_sessions.router)
api_router.include_router(messages.router)
api_router.include_router(providers.router)
api_router.include_router(audit.router)
