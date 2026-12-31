"""Low-cardinality Prometheus request metrics for VYTRON HTTP services."""
import time

from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest

HTTP_REQUESTS = Counter(
    "vytron_http_requests_total",
    "HTTP requests received by VYTRON",
    ("method", "route_group", "status"),
)
HTTP_DURATION = Histogram(
    "vytron_http_request_duration_seconds",
    "HTTP request duration in seconds",
    ("method", "route_group"),
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)


def _group(path):
    if path.startswith("/v1/auth/"):
        return "auth"
    if path.startswith("/v1/webhooks/"):
        return "webhooks"
    if path.startswith("/v1/inbox"):
        return "inbox"
    if path.startswith("/v1/campaign"):
        return "campaigns"
    if path.startswith("/v1/workflows"):
        return "workflows"
    if path.startswith("/v1/analytics"):
        return "analytics"
    if path.startswith("/v1/"):
        return "api"
    if path.startswith("/health/"):
        return "health"
    return "other"


class MetricsMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("path") == "/metrics":
            await self.app(scope, receive, send)
            return
        started = time.perf_counter()
        method = scope.get("method", "OTHER").upper()
        group = _group(scope.get("path", ""))
        status = {"value": 500}
        recorded = {"value": False}

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                status["value"] = int(message.get("status", 500))
            if message["type"] == "http.response.body" and not message.get("more_body", False) and not recorded["value"]:
                elapsed = max(0.0, time.perf_counter() - started)
                HTTP_REQUESTS.labels(method, group, str(status["value"])).inc()
                HTTP_DURATION.labels(method, group).observe(elapsed)
                recorded["value"] = True
            await send(message)

        await self.app(scope, receive, send_wrapper)


def metrics_payload():
    return generate_latest()


def metrics_content_type():
    return CONTENT_TYPE_LATEST
