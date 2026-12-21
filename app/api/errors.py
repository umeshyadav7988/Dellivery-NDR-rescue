"""Maps service and TMS errors to HTTP responses."""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from app.services import Busy, Conflict, NotFound
from app.tms import TmsClientError, TmsUnavailable


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(NotFound)
    async def _not_found(_, exc: NotFound):
        return JSONResponse({"error": "not_found", "detail": str(exc)}, status_code=404)

    @app.exception_handler(Conflict)
    async def _conflict(_, exc: Conflict):
        return JSONResponse({"error": "conflict", "detail": str(exc)}, status_code=409)

    @app.exception_handler(TmsClientError)
    async def _tms_rejected(_, exc: TmsClientError):
        status = 401 if exc.status == 401 else 422
        return JSONResponse({"error": "tms_rejected", "code": exc.code, "detail": exc.message}, status_code=status)

    @app.exception_handler(Busy)
    async def _busy(_, exc: Busy):
        return JSONResponse({"error": "busy", "detail": "this conversation is being processed; retry shortly"},
                            status_code=503, headers={"Retry-After": "5"})

    @app.exception_handler(TmsUnavailable)
    async def _tms_unavailable(_, exc: TmsUnavailable):
        return JSONResponse({"error": "tms_unavailable", "detail": str(exc)}, status_code=503)

    @app.exception_handler(ValueError)
    async def _invalid(_, exc: ValueError):
        return JSONResponse({"error": "invalid", "detail": str(exc)}, status_code=422)
