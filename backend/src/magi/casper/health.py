"""Unauthenticated health endpoints."""

import logging

from fastapi import APIRouter, Response, status
from pydantic import BaseModel

from magi import __version__, db

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/health", tags=["health"])


class HealthResponse(BaseModel):
    status: str
    version: str


class ReadyResponse(BaseModel):
    status: str


@router.get("")
async def health() -> HealthResponse:
    return HealthResponse(status="ok", version=__version__)


@router.get("/ready", responses={503: {"model": ReadyResponse}})
async def ready(response: Response) -> ReadyResponse:
    try:
        await db.ping()
    except Exception:
        logger.exception("Database readiness check failed")
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return ReadyResponse(status="unavailable")
    return ReadyResponse(status="ready")
