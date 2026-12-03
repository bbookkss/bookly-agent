"""The Bookly API: Bookly's five back-office systems behind one service.

    uv run uvicorn bookly.api.main:app --port 8001     # then open http://localhost:8001/docs
"""

from __future__ import annotations

import hmac

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from bookly import config
from bookly.api.routes import ROUTERS
from bookly.errors import ApiError


def create_app(backend, api_key: str | None = None) -> FastAPI:
    def require_key(request: Request) -> None:
        if api_key and not hmac.compare_digest(request.headers.get("x-bookly-key", ""), api_key):
            raise ApiError(401, "UNAUTHORIZED", "Missing or wrong X-Bookly-Key.")

    app = FastAPI(
        title="Bookly API",
        description=(
            "Stand-in for Bookly's back-office systems: accounts, orders, shipping, returns, support. "
            "The support agent's tools call these endpoints; the agent never touches the database. "
            "Send the service key in the `X-Bookly-Key` header."
        ),
        version="1.0",
        dependencies=[Depends(require_key)],
    )
    app.state.backend = backend

    @app.exception_handler(ApiError)
    def api_error(_: Request, e: ApiError):
        return JSONResponse(e.to_dict(), status_code=e.status)

    @app.exception_handler(RequestValidationError)
    def bad_request(_: Request, e: RequestValidationError):
        first = e.errors()[0] if e.errors() else {}
        where = ".".join(str(p) for p in first.get("loc", []))
        return JSONResponse(
            {"error": {"code": "INVALID_REQUEST", "message": f"{where}: {first.get('msg', 'invalid')}"}},
            status_code=422,
        )

    for router in ROUTERS:
        app.include_router(router)
    return app


def app_from_env() -> FastAPI:
    from bookly.backend import make_backend

    return create_app(make_backend(), api_key=config.api_key())
