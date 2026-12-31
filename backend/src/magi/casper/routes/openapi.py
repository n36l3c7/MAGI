"""The OpenAPI document of the API, for a signed-in caller only."""

from typing import Any

from fastapi import APIRouter, Request

from magi.casper.deps import CurrentUser

router = APIRouter(tags=["openapi"])

PATH = "/openapi.json"


@router.get(PATH)
async def get_openapi_document(request: Request, ctx: CurrentUser) -> dict[str, Any]:
    """Any signed-in caller, with a browser session or an API key: no permission needed."""
    return dict(request.app.openapi())
