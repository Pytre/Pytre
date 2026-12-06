"""
Refuses any request not over HTTPS, registered at the app level (see app.py). HTTPS is read from request.url.scheme:
behind a reverse proxy, uvicorn sets it from X-Forwarded-Proto, for the proxies of --forwarded-allow-ips only.
Exceptions below are served over plain HTTP:
- a request straight from the server itself (is_loopback), like the admin actions reserved to it;
- the paths of PLAIN_HTTP_PATHS: /health, which carries no secret, probed in plain HTTP by reverse proxies;
- any request if plain HTTP is allowed in the settings (Settings.plain_http_allowed).
"""

import logging

from fastapi import Request, Response, status
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.middleware.base import RequestResponseEndpoint

from Pytre_Core.remote_protocol import ApiError, ApiErrorCode
from Pytre_Core.utils import log as _log

from Pytre_Server.audit import shorten
from Pytre_Server.routes.admin_auth import is_loopback
from Pytre_Server.server_state import client_host, get_server_state


PLAIN_HTTP_PATHS = ("/health",)  # served in clear to anyone: never a path receiving or sending a secret

HTTPS_REQUIRED_DETAIL = "This server requires HTTPS: its address must start with https://"
_HTTPS_REQUIRED_HTML = (
    '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>HTTPS required - Pytre Server</title></head>'
    f"<body><p>{HTTPS_REQUIRED_DETAIL}</p></body></html>"
)


def log(msg: str | object, level: int = logging.INFO, sublogger: str = __name__) -> None:
    _log(msg, level=level, sublogger=sublogger)


def plain_http_accepted(request: Request) -> bool:
    """Whether `request` may be served over plain HTTP"""
    return (
        request.url.path in PLAIN_HTTP_PATHS
        or is_loopback(request)
        or get_server_state(request).app_ctx.settings.plain_http_allowed
    )


async def https_required_middleware(request: Request, call_next: RequestResponseEndpoint) -> Response:
    """403 for a request over plain HTTP the server doesn't accept: an HTML page for a browser, otherwise the JSON of
    an ApiError, which the client tells apart from any other 403 by its code."""
    if request.url.scheme == "https" or plain_http_accepted(request):
        return await call_next(request)

    log(f"Request over plain HTTP refused from {client_host(request)}: {request.method} {shorten(request.url.path)}")

    if "text/html" in request.headers.get("accept", ""):
        return HTMLResponse(_HTTPS_REQUIRED_HTML, status_code=status.HTTP_403_FORBIDDEN)

    error = ApiError(ApiErrorCode.HTTPS_REQUIRED, HTTPS_REQUIRED_DETAIL)
    return JSONResponse(error.to_payload(), status_code=status.HTTP_403_FORBIDDEN)
