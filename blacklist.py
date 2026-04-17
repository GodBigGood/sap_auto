# -*- coding: utf-8 -*-
from datetime import datetime, timedelta

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Match

from config import BLOCK_DURATION_HOURS
from logger import log

_blacklist: dict[str, datetime] = {}
_BLOCK_DURATION = timedelta(hours=BLOCK_DURATION_HOURS)
_SAFE_MISSING_PATHS = {
    "/favicon.ico",
    "/robots.txt",
    "/apple-touch-icon.png",
    "/apple-touch-icon-precomposed.png",
    "/site.webmanifest",
    "/manifest.json",
    "/browserconfig.xml",
}


def _matches_registered_route(request: Request) -> bool:
    for route in request.app.router.routes:
        match, _child_scope = route.matches(request.scope)
        if match in (Match.FULL, Match.PARTIAL):
            return True
    return False


def should_ignore_missing_path(path: str) -> bool:
    return str(path or "").strip() in _SAFE_MISSING_PATHS


def clear_blacklist() -> int:
    count = len(_blacklist)
    _blacklist.clear()
    return count


class BlacklistMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        forwarded_for = request.headers.get("X-Forwarded-For")
        ip = forwarded_for.split(",")[0].strip() if forwarded_for else request.client.host
        now = datetime.utcnow()

        if ip in _blacklist:
            if now < _blacklist[ip]:
                remaining = int((_blacklist[ip] - now).total_seconds() / 3600)
                return Response(
                    content=f"访问已封锁 / Forbidden: your IP is blocked for {remaining} more hour(s).",
                    status_code=403,
                )
            del _blacklist[ip]

        path = request.url.path
        if not _matches_registered_route(request):
            if should_ignore_missing_path(path):
                return Response(content="Not Found", status_code=404)
            _blacklist[ip] = now + _BLOCK_DURATION
            log(f"[BLACKLIST] IP {ip} visited unknown path {path} with method {request.method}; blocked for {BLOCK_DURATION_HOURS} hour(s)")
            return Response(
                content="未配置的 URL，访问已被封锁 / Unknown route. Access has been blocked.",
                status_code=404,
            )

        return await call_next(request)
