"""One JSON shape for every HTTP error: {"error": <message>, "detail": <extra or null>}.

Messages are safe to show to users. The cause of a 500 is only printed on the
server, never sent. Streams that have already started report errors as events
instead (see `sse_error`), because their status code is already sent.
"""

from typing import Any, Optional

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException


class ErrorBody(BaseModel):
    error: str
    detail: Optional[Any] = None


class ApiError(Exception):
    """Raise from an endpoint to answer with this status and error body."""

    def __init__(self, status_code: int, error: str, detail: Any = None) -> None:
        super().__init__(error)
        self.status_code = status_code
        self.error = error
        self.detail = detail


def error_response(status_code: int, error: str, detail: Any = None, headers=None) -> JSONResponse:
    return JSONResponse({"error": error, "detail": detail}, status_code=status_code, headers=headers)


async def handle_api_error(request: Request, exc: ApiError) -> JSONResponse:
    return error_response(exc.status_code, exc.error, exc.detail)


async def handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    # Without pydantic's `input`, which would echo whole messages and images back.
    detail = [{"loc": list(e["loc"]), "msg": e["msg"], "type": e["type"]} for e in exc.errors()]
    return error_response(400, "Invalid request.", detail)


async def handle_http_exception(request: Request, exc: HTTPException) -> JSONResponse:
    # Unknown paths and wrong methods. `headers` keeps Allow on a 405.
    return error_response(exc.status_code, exc.detail, headers=exc.headers)


async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    # The server still logs the traceback after this response is sent.
    return error_response(500, "Internal server error.")


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ApiError, handle_api_error)
    app.add_exception_handler(RequestValidationError, handle_validation_error)
    app.add_exception_handler(HTTPException, handle_http_exception)
    app.add_exception_handler(Exception, handle_unexpected_error)
