"""What goes wrong, said in one shape and in the caller's language.

    {"error": {"code": "busy", "message": "...", "request_id": "..."}}

``detail`` is added where the caller can mend the request: it is in English, for whoever writes
the program that calls. What failed inside goes to the log, under the request id.
"""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from .. import i18n
from ..config.errors import format_path
from ..connectors.status import OutOfDate
from ..db.settings import DatabaseError
from ..tools.registry import Caller

log = logging.getLogger(__name__)

#: Each has its text in the language files, as `error.<code>`.
STATUS = {
    "key": 401,
    "path": 404,
    "missing": 404,
    "company": 404,
    "document": 404,
    "no_model": 404,
    "method": 405,
    "too_large": 413,
    "invalid": 422,
    "page": 422,
    "too_long": 422,
    "busy": 429,
    "failed": 500,
    "model": 502,
    "database": 503,
    "outdated": 503,
    "slow": 504,
    "model_slow": 504,
}
_OF_THE_FRAMEWORK = {404: "path", 405: "method", 413: "too_large"}


class Refused(Exception):
    """An answer that is one of the errors above."""

    def __init__(self, code: str, detail: str | None = None, **values: object) -> None:
        super().__init__(code)
        self.code, self.detail, self.values = code, detail, values


def response(caller: Caller, code: str, detail: str | None = None,
             **values: object) -> JSONResponse:
    found = {"code": code, "message": i18n.t(caller.language, f"error.{code}", **values),
             "request_id": caller.request_id}
    if detail:
        found["detail"] = detail
    return JSONResponse({"error": found}, STATUS[code])


def install(app: FastAPI) -> None:
    @app.exception_handler(Refused)
    def refused(request: Request, e: Refused) -> JSONResponse:
        return response(request.state.caller, e.code, e.detail, **e.values)

    @app.exception_handler(HTTPException)
    def framework(request: Request, e: HTTPException) -> JSONResponse:
        found = response(request.state.caller, _OF_THE_FRAMEWORK.get(e.status_code, "invalid"))
        found.headers.update(e.headers or {})
        return found

    @app.exception_handler(RequestValidationError)
    def not_valid(request: Request, e: RequestValidationError) -> JSONResponse:
        # Where and why, and not what was sent.
        detail = "; ".join(
            f"{format_path(error['loc'][1:]) or 'body'}: {error['msg']}"
            if error["type"] != "json_invalid" else "the body is not valid JSON"
            for error in e.errors())
        return response(request.state.caller, "invalid", detail)

    @app.exception_handler(DatabaseError)
    def database(request: Request, e: DatabaseError) -> JSONResponse:
        log.error("%s %s", request.state.caller.request_id, e)
        return response(request.state.caller,
                        "outdated" if isinstance(e, OutOfDate) else "database")

    @app.exception_handler(Exception)
    def failed(request: Request, e: Exception) -> JSONResponse:
        # The server writes the traceback right after this line.
        log.error("%s failed: %s", request.state.caller.request_id, type(e).__name__)
        return response(request.state.caller, "failed")
