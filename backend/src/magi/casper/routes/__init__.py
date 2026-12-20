"""Versioned API routers."""

from fastapi import APIRouter

from magi.casper.routes import audit, auth, chat_sessions, roles, settings, users

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(auth.router)
api_router.include_router(users.router)
api_router.include_router(roles.router)
api_router.include_router(settings.router)
api_router.include_router(chat_sessions.router)
api_router.include_router(audit.router)
