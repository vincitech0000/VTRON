"""Shared Redis-backed fixed-window rate limiting for the FastAPI ASGI app."""
import json
import os
import time
from collections import defaultdict
from threading import Lock

from starlette.responses import JSONResponse

_IN_MEMORY = {}
_LOCK = Lock()
_SCRIPT = """
local count = redis.call('INCR', KEYS[1])
if count == 1 then redis.call('EXPIRE', KEYS[1], tonumber(ARGV[1])) end
return count
"""


def _limits(category):
    if category == "auth":
        return max(3, int(os.getenv("VYTRON_RATE_LIMIT_AUTH_PER_MINUTE", "12")))
    if category == "webhook":
        return max(30, int(os.getenv("VYTRON_RATE_LIMIT_WEBHOOK_PER_MINUTE", "240")))
    return max(30, int(os.getenv("VYTRON_RATE_LIMIT_API_PER_MINUTE", "120")))


def _category(path):
    if path.startswith("/v1/auth/"):
        return "auth"
    if path.startswith("/v1/webhooks/"):
        return "webhook"
    return "api"


def _client_ip(scope):
    client = scope.get("client")
    fallback = str(client[0]) if client else "unknown"
    if os.getenv("VYTRON_TRUST_PROXY_HEADERS", "false").lower() in {"1", "true", "yes"}:
        headers = {k.lower(): v for k, v in scope.get("headers", [])}
        forwarded = headers.get(b"x-forwarded-for", b"").decode("latin1").split(",")[0].strip()
        if forwarded:
            return forwarded[:64]
    return fallback[:64]


def _memory_count(key, bucket):
    with _LOCK:
        if len(_IN_MEMORY) > 10000:
            for old_key in list(_IN_MEMORY)[:5000]:
                if old_key[1] < bucket - 1:
                    _IN_MEMORY.pop(old_key, None)
        current = _IN_MEMORY.get((key, bucket), 0) + 1
        _IN_MEMORY[(key, bucket)] = current
        return current


class RateLimitMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not os.getenv("VYTRON_RATE_LIMIT_ENABLED", "true").lower() in {"1", "true", "yes"}:
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        if not path.startswith("/v1/"):
            await self.app(scope, receive, send)
            return
        category = _category(path)
        limit = _limits(category)
        now = int(time.time())
        bucket = now // 60
        ip = _client_ip(scope)
        key = f"vytron:rate:{category}:{ip}:{bucket}"
        app = scope.get("app")
        redis_client = getattr(getattr(app, "state", None), "redis", None)
        try:
            if redis_client is not None:
                count = int(await redis_client.eval(_SCRIPT, 1, key, 70))
            elif os.getenv("VYTRON_REQUIRE_REDIS", "false").lower() in {"1", "true", "yes"}:
                raise RuntimeError("Redis is required for distributed rate limiting but is unavailable")
            else:
                count = _memory_count((category, ip), bucket)
        except Exception:
            if os.getenv("VYTRON_REQUIRE_REDIS", "false").lower() in {"1", "true", "yes"}:
                response = JSONResponse(
                    {"detail": "Rate-limit service is temporarily unavailable"},
                    status_code=503,
                    headers={"Retry-After": "5"},
                )
                await response(scope, receive, send)
                return
            count = _memory_count((category, ip), bucket)
        if count > limit:
            retry_after = max(1, 60 - (now % 60))
            response = JSONResponse(
                {"detail": "Rate limit exceeded. Retry after the current minute window."},
                status_code=429,
                headers={"Retry-After": str(retry_after), "X-RateLimit-Limit": str(limit)},
            )
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)
