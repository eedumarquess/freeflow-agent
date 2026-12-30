"""Keeps other sites open in the browser from using the local API."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.datastructures import Headers
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

UI_ORIGINS = ("http://localhost:5173", "http://127.0.0.1:5173")
ALLOWED_HOSTS = ("localhost", "127.0.0.1", "testserver")
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


class ForeignOriginMiddleware:
    """Refuses writes sent by a page that is not the UI.

    CORS is not enough: a POST without a body is sent without preflight. Requests with no
    Origin header (terminal, curl) pass.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["method"] not in _SAFE_METHODS:
            origin = Headers(scope=scope).get("origin")
            if origin is not None and origin not in UI_ORIGINS:
                response = JSONResponse(
                    status_code=403,
                    content={"detail": f"Origin not allowed: {origin}", "code": "forbidden_origin"},
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


def add_security(app: FastAPI) -> None:
    app.add_middleware(ForeignOriginMiddleware)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(ALLOWED_HOSTS))
    # Added last so it is outermost: the UI can also read the refusals above.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(UI_ORIGINS),
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )
