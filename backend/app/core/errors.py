from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.core.redaction import redact_data
from app.core.telemetry import get_correlation_id


class RCHError(Exception):
    def __init__(
        self,
        *,
        status_code: int = 400,
        error_category: str = "validation_error",
        code: str = "bad_request",
        message: str,
        remediation: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_category = error_category
        self.code = code
        self.message = message
        self.remediation = remediation
        self.details = redact_data(details or {})


class NotFoundError(RCHError):
    def __init__(self, resource: str, identifier: Any) -> None:
        super().__init__(
            status_code=404,
            error_category="not_found",
            code="resource_not_found",
            message=f"{resource} '{identifier}' was not found in the active organization.",
            remediation="Verify the resource ID and active organization scope.",
        )


class ForbiddenError(RCHError):
    def __init__(self, message: str = "Insufficient permissions for this operation.") -> None:
        super().__init__(
            status_code=403,
            error_category="authorization_error",
            code="forbidden",
            message=message,
            remediation="Ensure your membership role in the active organization permits this action.",
        )


class UnauthorizedError(RCHError):
    def __init__(self, message: str = "Authentication credentials are missing or invalid.") -> None:
        super().__init__(
            status_code=401,
            error_category="authentication_error",
            code="unauthorized",
            message=message,
            remediation="Sign in again with valid credentials.",
        )


class ConflictError(RCHError):
    def __init__(
        self,
        message: str,
        *,
        code: str = "conflict",
        remediation: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            status_code=409,
            error_category="conflict_error",
            code=code,
            message=message,
            remediation=remediation,
            details=details,
        )


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(RCHError)
    async def handle_rch_error(_request: Request, exc: RCHError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {
                    "category": exc.error_category,
                    "code": exc.code,
                    "message": exc.message,
                    "remediation": exc.remediation,
                    "details": redact_data(exc.details),
                    "correlation_id": get_correlation_id(),
                }
            },
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        safe_errors = jsonable_encoder(
            exc.errors(), custom_encoder={BaseException: lambda e: str(e)}
        )
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "category": "validation_error",
                    "code": "request_validation_failed",
                    "message": "Request payload failed schema validation.",
                    "remediation": "Inspect the field errors and submit valid values.",
                    "details": {"validation_errors": redact_data(safe_errors)},
                    "correlation_id": get_correlation_id(),
                }
            },
        )
