"""Host and origin rules shared by the single-project server and the hub.

Browsers attach ``Origin`` to cross-origin requests and WebSocket handshakes. Comparing
the origin's netloc with the request's ``Host`` header (instead of only the hostname)
refuses a page served from another port, which is what closes the cross-site WebSocket
hijacking hole: an attacker page cannot know or reuse the exact origin of the local server.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from urllib.parse import urlsplit

from fastapi import FastAPI, Request, Response, WebSocket
from fastapi.responses import JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
FORBIDDEN_WS_CODE = 1008


def origin_refused(origin: str | None, host: str | None, allowed_hosts: Sequence[str]) -> bool:
    """Return True when ``origin`` is present and is not an allowed same-origin request."""
    if origin is None:
        return False
    parsed = urlsplit(origin)
    if not host or parsed.netloc.casefold() != host.casefold():
        return True
    allowed = {name.casefold() for name in allowed_hosts}
    return (parsed.hostname or "").casefold() not in allowed


def install_http_guard(app: FastAPI, allowed_hosts: Sequence[str]) -> None:
    """Add the trusted-host check and the strict same-origin check to ``app``."""
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(allowed_hosts))

    @app.middleware("http")
    async def reject_foreign_origin(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.method in UNSAFE_METHODS or request.url.path.endswith(
            ("/api/source", "/api/explorer")
        ):
            origin = request.headers.get("origin")
            host = request.headers.get("host")
            if request.headers.get("sec-fetch-site") == "cross-site" or origin_refused(
                origin, host, allowed_hosts
            ):
                return JSONResponse({"detail": "origin not allowed"}, status_code=403)
        return await call_next(request)


async def guard_websocket(websocket: WebSocket, allowed_hosts: Sequence[str]) -> bool:
    """Check the handshake before ``accept()``; return False when it was refused."""
    origin = websocket.headers.get("origin")
    if not origin_refused(origin, websocket.headers.get("host"), allowed_hosts):
        return True
    await websocket.close(code=FORBIDDEN_WS_CODE)
    return False
