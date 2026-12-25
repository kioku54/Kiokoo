"""Consistent JSON errors: ``{"error": {"code": "...", "message": "..."}}``.

Raise ``ApiError`` (or one of the helpers) from routes and dependencies; services raise
``app.core.errors.DomainError`` subclasses, rendered the same way. ``code`` is a stable
snake_case identifier the app can branch on; ``message`` is human-readable and never contains
secrets.
"""

from collections.abc import Mapping
from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.exc import DataError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.errors import DomainError
from app.core.logging import get_logger

log = get_logger(__name__)


class ApiError(Exception):
    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.headers = dict(headers or {})


class ErrorDetail(BaseModel):
    code: str
    message: str
    details: list[dict[str, Any]] | None = None  # only for validation_error


class ErrorBody(BaseModel):
    """Response model for documenting error responses in OpenAPI."""

    error: ErrorDetail


def unauthorized(
    code: str = "invalid_credentials", message: str = "invalid credentials"
) -> ApiError:
    return ApiError(401, code, message, headers={"WWW-Authenticate": "Bearer"})


def not_found(message: str = "not found") -> ApiError:
    return ApiError(404, "not_found", message)


def too_many_requests(retry_after_s: int) -> ApiError:
    return ApiError(
        429,
        "rate_limited",
        "too many attempts, try again later",
        headers={"Retry-After": str(retry_after_s)},
    )


def error_responses(*status_codes: int) -> dict[int | str, dict[str, Any]]:
    """``responses=`` entry for a route, so OpenAPI (and Dart codegen) knows the error body."""
    return {code: {"model": ErrorBody} for code in status_codes}


def _body(code: str, message: str, **extra: Any) -> dict[str, Any]:
    return {"error": {"code": code, "message": message, **extra}}


async def _api_error(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ApiError)
    return JSONResponse(_body(exc.code, exc.message), exc.status_code, headers=exc.headers)


async def _domain_error(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, DomainError)
    return JSONResponse(_body(exc.code, exc.message), exc.status_code)


async def _http_error(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)
    return JSONResponse(
        _body(f"http_{exc.status_code}", str(exc.detail)),
        exc.status_code,
        headers=exc.headers,
    )


async def _validation_error(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    details = jsonable_encoder(
        [{"loc": e.get("loc"), "msg": e.get("msg"), "type": e.get("type")} for e in exc.errors()]
    )
    return JSONResponse(_body("validation_error", "invalid request", details=details), 422)


def _document_validation_errors(app: FastAPI) -> None:
    """FastAPI documents request validation failures as its own ``HTTPValidationError``
    (``{"detail": [...]}``), but ``_validation_error`` renders them as ``ErrorBody``: make the
    OpenAPI schema (and the client generated from it) say so."""
    default_openapi = app.openapi

    def openapi() -> dict[str, Any]:
        schema = default_openapi()  # cached by FastAPI; the rewrite below is idempotent
        for item in schema.get("paths", {}).values():
            for op in item.values():
                resp = op.get("responses", {}).get("422") if isinstance(op, dict) else None
                if resp is not None:
                    resp["content"] = {
                        "application/json": {"schema": {"$ref": "#/components/schemas/ErrorBody"}}
                    }
        return schema

    app.openapi = openapi


async def _data_error(_: Request, exc: Exception) -> JSONResponse:
    """A value the database refuses (number out of range, NUL character in text) that request
    validation let through: the client's fault, so 422 instead of a 500 with a stack trace.
    The statement and parameters are never echoed."""
    assert isinstance(exc, DataError)
    log.warning("api.data_error", error=type(exc.orig).__name__ if exc.orig else "DataError")
    return JSONResponse(_body("invalid_value", "a value is out of range or not allowed"), 422)


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ApiError, _api_error)
    app.add_exception_handler(DomainError, _domain_error)
    app.add_exception_handler(StarletteHTTPException, _http_error)
    app.add_exception_handler(RequestValidationError, _validation_error)
    _document_validation_errors(app)
    app.add_exception_handler(DataError, _data_error)
