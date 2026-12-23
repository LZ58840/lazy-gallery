"""The one format for every error of the API: {"error": {"code": ..., "message": ...}}.

A route or a library function raises ApiError. The message is a sentence for the user.
Extra keywords are added to the error, for example folder="Photos".
"""

from http import HTTPStatus

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse


class ApiError(Exception):
    def __init__(
        self, status: int, code: str, message: str, *, headers: dict[str, str] | None = None, **extra: str
    ):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.headers = headers
        self.extra = extra

    def response(self) -> JSONResponse:
        content = {"code": self.code, "message": self.message, **self.extra}
        return JSONResponse({"error": content}, self.status, self.headers)


def add_error_handlers(app: FastAPI, headers: dict[str, str]) -> None:
    """headers are for the answer to an unexpected error, which does not pass through any middleware."""
    app.add_exception_handler(ApiError, lambda request, error: error.response())
    app.add_exception_handler(HTTPException, _http_error)
    app.add_exception_handler(RequestValidationError, _invalid_request)
    app.add_exception_handler(Exception, lambda request, error: _internal_error(headers))


def _http_error(request: Request, error: HTTPException) -> JSONResponse:
    """Errors of the framework, such as an unknown path."""
    status = HTTPStatus(error.status_code)
    message = {404: "This does not exist."}.get(status, f"{status.phrase}.")
    return ApiError(status, status.name.lower(), message, headers=error.headers).response()


def _invalid_request(request: Request, error: RequestValidationError) -> JSONResponse:
    first = error.errors()[0]
    where = ".".join(str(part) for part in first["loc"][1:])
    message = f"The request is not valid: {where + ': ' if where else ''}{first['msg']}."
    return ApiError(422, "invalid_request", message).response()


def _internal_error(headers: dict[str, str]) -> JSONResponse:
    message = "The server has a problem. Its log has the details."
    return ApiError(500, "internal_error", message, headers=headers).response()
