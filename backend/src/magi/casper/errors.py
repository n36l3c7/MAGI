"""Exception handlers shared by the whole API, and the body of an error."""

from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict


class ErrorDetail(BaseModel):
    """A refusal: ``code`` is stable, ``message`` is for people. Some codes add fields."""

    model_config = ConfigDict(extra="allow")

    code: str
    message: str


class ValidationIssue(BaseModel):
    """One part of a request that is not valid. The value sent is never repeated."""

    type: str
    loc: list[str | int]
    msg: str


class ErrorResponse(BaseModel):
    """The body of every error: an object for a refusal, a list (422) for a request that
    is not valid."""

    detail: ErrorDetail | list[ValidationIssue]


# Declared by every route. 422 is named so that the default of the framework, which shows
# fields this API never sends, is not advertised.
ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    422: {"model": ErrorResponse, "description": "Refused or not valid"},
    "default": {"model": ErrorResponse, "description": "Error"},
}


async def validation_error_handler(_request: Request, exc: Exception) -> JSONResponse:
    """422 with FastAPI's usual shape, minus anything that could echo the input.

    Only ``type``, ``loc`` and ``msg`` are kept: ``input`` and ``ctx`` may contain
    submitted values such as passwords.
    """
    errors = exc.errors() if isinstance(exc, RequestValidationError) else []
    detail = [
        {"type": e.get("type"), "loc": list(e.get("loc", ())), "msg": e.get("msg")} for e in errors
    ]
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content=jsonable_encoder({"detail": detail}),
    )


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(RequestValidationError, validation_error_handler)
