import os
import ssl
import hmac
from contextlib import asynccontextmanager
from cassandra import ConsistencyLevel
from cassandra.cluster import ExecutionProfile, EXEC_PROFILE_DEFAULT
from fastapi.responses import Response
from cassandra.cluster import Cluster
from cassandra.auth import PlainTextAuthProvider
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from .auth import router as auth_router
from .team import router as team_router
from .resources import router as resources_router
from .inbox import router as inbox_router
from .workflows import router as workflows_router
from .billing import router as billing_router
from .customer360 import router as customer360_router
from .campaigns import router as campaigns_router
from .campaign_unsubscribe import router as campaign_unsubscribe_router
from .campaign_provider_config import router as campaign_provider_config_router
from .segments import router as segments_router
from .ai import router as ai_router
from .ai_knowledge import router as ai_knowledge_router
from .analytics import router as analytics_router
from .analytics_alerts import router as analytics_alerts_router
from .consent import router as consent_router
from .notifications import router as notifications_router
from .campaign_webhooks import router as campaign_webhooks_router
from .campaign_provider_reconciliation import router as campaign_provider_reconciliation_router
from .campaign_meta_webhooks import router as campaign_meta_webhooks_router
from .stalwart_mail_admin import router as stalwart_mail_admin_router
from .stalwart_mail_client import router as stalwart_mail_client_router
from .email_inbox_sync import router as email_inbox_sync_router
from .observability import MetricsMiddleware, metrics_payload, metrics_content_type
from .object_storage import get_object_storage
from .rate_limit import RateLimitMiddleware

cluster = None

@asynccontextmanager
async def lifespan(app: FastAPI):
    global cluster
    hosts = [h.strip() for h in os.getenv("CASSANDRA_HOSTS", "cassandra").split(",") if h.strip()]
    auth = None
    username, password = os.getenv("CASSANDRA_USERNAME"), os.getenv("CASSANDRA_PASSWORD")
    if username and password:
        auth = PlainTextAuthProvider(username=username, password=password)
    environment = os.getenv("VYTRON_ENVIRONMENT", "development").casefold()
    production = environment == "production"
    ssl_enabled = os.getenv("CASSANDRA_SSL_ENABLED", "false").lower() in {"1", "true", "yes"}
    token_secret = os.getenv("VYTRON_TOKEN_SECRET", "")
    if production:
        required = {
            "VYTRON_TOKEN_SECRET": token_secret,
            "VYTRON_BOOTSTRAP_KEY": os.getenv("VYTRON_BOOTSTRAP_KEY", ""),
            "CASSANDRA_USERNAME": username or "",
            "CASSANDRA_PASSWORD": password or "",
            "REDIS_URL": os.getenv("REDIS_URL", ""),
            "MINIO_ENDPOINT": os.getenv("MINIO_ENDPOINT", ""),
            "MINIO_ACCESS_KEY": os.getenv("MINIO_ACCESS_KEY", ""),
            "MINIO_SECRET_KEY": os.getenv("MINIO_SECRET_KEY", ""),
            "SMTP_HOST": os.getenv("SMTP_HOST", ""),
            "SMTP_FROM": os.getenv("SMTP_FROM", ""),
        }
        missing = [name for name,value in required.items() if not value or value.lower().startswith("replace-")]
        if missing:
            raise RuntimeError("Production configuration missing: " + ", ".join(missing))
        if len(token_secret) < 48:
            raise RuntimeError("Production VYTRON_TOKEN_SECRET must contain at least 48 characters")
        if len(os.getenv("VYTRON_BOOTSTRAP_KEY", "")) < 32:
            raise RuntimeError("Production VYTRON_BOOTSTRAP_KEY must contain at least 32 characters")
        if not ssl_enabled:
            raise RuntimeError("Production requires CASSANDRA_SSL_ENABLED=true")
        if os.getenv("CASSANDRA_CONSISTENCY_LEVEL", "LOCAL_QUORUM").upper() != "LOCAL_QUORUM":
            raise RuntimeError("Production requires CASSANDRA_CONSISTENCY_LEVEL=LOCAL_QUORUM")
        if not os.getenv("REDIS_URL", "").startswith("rediss://"):
            raise RuntimeError("Production requires a TLS-protected Redis URL (rediss://)")
        if os.getenv("MINIO_SECURE", "false").lower() not in {"1", "true", "yes"}:
            raise RuntimeError("Production requires TLS for MinIO (MINIO_SECURE=true)")
        if os.getenv("VYTRON_REQUIRE_REDIS", "false").lower() not in {"1", "true", "yes"}:
            raise RuntimeError("Production must set VYTRON_REQUIRE_REDIS=true")
        if os.getenv("VYTRON_REQUIRE_OBJECT_STORAGE", "false").lower() not in {"1", "true", "yes"}:
            raise RuntimeError("Production must set VYTRON_REQUIRE_OBJECT_STORAGE=true")
        if os.getenv("VYTRON_RATE_LIMIT_ENABLED", "true").lower() not in {"1", "true", "yes"}:
            raise RuntimeError("Production rate limiting cannot be disabled")
        if os.getenv("VYTRON_MAIL_COOKIE_SECURE", "false").lower() not in {"1", "true", "yes"}:
            raise RuntimeError("Production requires secure mailbox cookies")
        if os.getenv("SMTP_USE_SSL", "false").lower() not in {"1", "true", "yes"} and os.getenv("SMTP_STARTTLS", "true").lower() not in {"1", "true", "yes"}:
            raise RuntimeError("Production OTP email delivery requires SMTP TLS")
        if os.getenv("SMTP_USERNAME") and not os.getenv("SMTP_PASSWORD"):
            raise RuntimeError("SMTP credentials must be configured together")
        if not os.getenv("SMTP_USERNAME") or not os.getenv("SMTP_PASSWORD"):
            raise RuntimeError("Production SMTP authentication is required")
        stalwart_url = os.getenv("STALWART_API_URL", "").strip()
        if stalwart_url:
            mail_secrets = {
                "STALWART_API_TOKEN": os.getenv("STALWART_API_TOKEN", ""),
                "VYTRON_MAIL_SESSION_KEY": os.getenv("VYTRON_MAIL_SESSION_KEY", ""),
                "VYTRON_MAIL_SYNC_KEY": os.getenv("VYTRON_MAIL_SYNC_KEY", ""),
            }
            missing_mail = [name for name,value in mail_secrets.items() if not value or value.lower().startswith("replace-")]
            if missing_mail:
                raise RuntimeError("Hosted email is configured but required secrets are missing: " + ", ".join(missing_mail))
            from cryptography.fernet import Fernet
            try:
                Fernet(mail_secrets["VYTRON_MAIL_SESSION_KEY"].encode())
                Fernet(mail_secrets["VYTRON_MAIL_SYNC_KEY"].encode())
            except Exception as exc:
                raise RuntimeError("VYTRON mail encryption keys must be valid Fernet keys") from exc
        if not os.getenv("VYTRON_METRICS_TOKEN") and os.getenv("VYTRON_METRICS_ENABLED", "false").lower() in {"1", "true", "yes"}:
            raise RuntimeError("VYTRON_METRICS_TOKEN is required when metrics are enabled")
    if production and not ssl_enabled:
        raise RuntimeError("Production requires CASSANDRA_SSL_ENABLED=true")
    ssl_context = None
    if ssl_enabled:
        ca_file = os.getenv("CASSANDRA_SSL_CA_FILE", "").strip() or None
        ssl_context = ssl.create_default_context(cafile=ca_file)
        cert_file = os.getenv("CASSANDRA_SSL_CERT_FILE", "").strip()
        key_file = os.getenv("CASSANDRA_SSL_KEY_FILE", "").strip()
        if bool(cert_file) != bool(key_file):
            raise RuntimeError("Cassandra client certificate and key must be configured together")
        if cert_file:
            ssl_context.load_cert_chain(certfile=cert_file, keyfile=key_file)
    consistency_name = os.getenv("CASSANDRA_CONSISTENCY_LEVEL", "LOCAL_QUORUM").upper()
    consistency = getattr(ConsistencyLevel, consistency_name, None)
    if consistency is None:
        raise RuntimeError("Unsupported CASSANDRA_CONSISTENCY_LEVEL")
    profile = ExecutionProfile(consistency_level=consistency)
    cluster = Cluster(
        contact_points=hosts,
        port=int(os.getenv("CASSANDRA_PORT", "9042")),
        auth_provider=auth,
        ssl_context=ssl_context,
        execution_profiles={EXEC_PROFILE_DEFAULT: profile},
    )
    redis_client = None
    try:
        session = cluster.connect()
        keyspace = os.getenv("CASSANDRA_KEYSPACE", "vytron")
        keyspace_row = session.execute(
            "SELECT keyspace_name,replication FROM system_schema.keyspaces WHERE keyspace_name=%s",
            (keyspace,),
        ).one()
        if keyspace_row is None:
            raise RuntimeError(f"Cassandra keyspace {keyspace!r} is missing; apply the environment's schema")
        if production:
            replication = dict(keyspace_row.replication or {})
            if str(replication.get("class", "")).split(".")[-1] != "NetworkTopologyStrategy":
                raise RuntimeError("Production keyspace must use NetworkTopologyStrategy; dev SimpleStrategy is blocked")
            factors = [int(value) for key, value in replication.items() if key != "class"]
            if not factors or min(factors) < 3:
                raise RuntimeError("Production Cassandra requires RF >= 3 in every configured datacenter")
        session.set_keyspace(keyspace)
        app.state.cassandra_session = session

        redis_url = os.getenv("REDIS_URL", "").strip()
        require_redis = os.getenv("VYTRON_REQUIRE_REDIS", "false").lower() in {"1", "true", "yes"}
        app.state.redis = None
        if redis_url:
            from redis.asyncio import Redis
            redis_ca = os.getenv("REDIS_SSL_CA_FILE", "").strip()
            redis_options = {
                "decode_responses": True,
                "socket_connect_timeout": 3,
                "socket_timeout": 3,
            }
            if redis_ca:
                redis_options.update({"ssl_ca_certs": redis_ca, "ssl_cert_reqs": "required"})
            redis_client = Redis.from_url(redis_url, **redis_options)
            try:
                await redis_client.ping()
                app.state.redis = redis_client
            except Exception:
                if require_redis:
                    raise RuntimeError("Redis is required but the configured endpoint is unavailable")
                await redis_client.aclose()
                redis_client = None
        elif require_redis:
            raise RuntimeError("VYTRON_REQUIRE_REDIS=true but REDIS_URL is missing")

        storage = get_object_storage()
        require_storage = os.getenv("VYTRON_REQUIRE_OBJECT_STORAGE", "false").lower() in {"1", "true", "yes"}
        if storage is None and require_storage:
            raise RuntimeError("Object storage is required but MINIO_ENDPOINT/access/secret are not configured")
        if storage is not None:
            storage.ensure_bucket()
        app.state.object_storage = storage
        yield
    finally:
        if redis_client is not None:
            await redis_client.aclose()
        if cluster:
            cluster.shutdown()
            cluster = None

app = FastAPI(title="VYTRON API", version="0.2.0", description="Multi-tenant customer engagement platform", lifespan=lifespan)
app.add_middleware(MetricsMiddleware)
app.add_middleware(RateLimitMiddleware)

# Explicit origins are required because mailbox sessions use credentialed HttpOnly cookies.
cors_origins = [x.strip().rstrip("/") for x in os.getenv(
    "VYTRON_CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000"
).split(",") if x.strip()]
if os.getenv("VYTRON_ENVIRONMENT", "development").casefold() == "production":
    if not cors_origins or any(not value.startswith("https://") or value == "*" for value in cors_origins):
        raise RuntimeError("Production VYTRON_CORS_ORIGINS must contain only explicit HTTPS origins")
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
    expose_headers=["Content-Disposition"],
)
app.include_router(auth_router, prefix="/v1")
app.include_router(team_router, prefix="/v1")
app.include_router(inbox_router, prefix="/v1")
app.include_router(workflows_router, prefix="/v1")
app.include_router(billing_router, prefix="/v1")
app.include_router(notifications_router, prefix="/v1")
app.include_router(consent_router, prefix="/v1")
app.include_router(analytics_router, prefix="/v1")
app.include_router(analytics_alerts_router, prefix="/v1")
app.include_router(ai_router, prefix="/v1")
app.include_router(ai_knowledge_router, prefix="/v1")
app.include_router(campaigns_router, prefix="/v1")
app.include_router(campaign_provider_config_router, prefix="/v1")
app.include_router(campaign_webhooks_router, prefix="/v1")
app.include_router(campaign_provider_reconciliation_router, prefix="/v1")
app.include_router(campaign_meta_webhooks_router, prefix="/v1")
app.include_router(campaign_unsubscribe_router, prefix="/v1")
app.include_router(stalwart_mail_admin_router, prefix="/v1")
app.include_router(stalwart_mail_client_router, prefix="/v1")
app.include_router(email_inbox_sync_router, prefix="/v1")
app.include_router(segments_router, prefix="/v1")
app.include_router(customer360_router, prefix="/v1")
app.include_router(resources_router, prefix="/v1")

@app.get("/")
def root():
    return {"service": "VYTRON API", "version": app.version}

@app.get("/health/live")
def liveness():
    return {"status": "ok"}

@app.get("/health/ready")
async def readiness():
    session = getattr(app.state, "cassandra_session", None)
    if session is None:
        raise HTTPException(status_code=503, detail="Cassandra is not connected")
    try:
        session.execute("SELECT release_version FROM system.local", timeout=2)
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Cassandra is unavailable") from exc
    redis_state = "disabled"
    if os.getenv("REDIS_URL"):
        redis_client = getattr(app.state, "redis", None)
        if redis_client is None:
            if os.getenv("VYTRON_REQUIRE_REDIS", "false").lower() in {"1", "true", "yes"}:
                raise HTTPException(status_code=503, detail="Redis rate-limit service is unavailable")
            redis_state = "degraded"
        else:
            try:
                await redis_client.ping()
                redis_state = "ready"
            except Exception:
                redis_state = "degraded"
                if os.getenv("VYTRON_REQUIRE_REDIS", "false").lower() in {"1", "true", "yes"}:
                    raise HTTPException(status_code=503, detail="Redis is unavailable")
    storage = getattr(app.state, "object_storage", None)
    storage_state = "ready" if storage is not None else "disabled"
    if storage is not None:
        try:
            if not storage.client.bucket_exists(storage.bucket):
                raise RuntimeError("configured object bucket is missing")
        except Exception as exc:
            if os.getenv("VYTRON_REQUIRE_OBJECT_STORAGE", "false").lower() in {"1", "true", "yes"}:
                raise HTTPException(status_code=503, detail="MinIO object storage is unavailable") from exc
            storage_state = "degraded"
    if storage is None and os.getenv("VYTRON_REQUIRE_OBJECT_STORAGE", "false").lower() in {"1", "true", "yes"}:
        raise HTTPException(status_code=503, detail="MinIO object storage is unavailable")
    return {"status": "ready", "database": "cassandra", "redis": redis_state, "object_storage": storage_state}


@app.get("/metrics")
def prometheus_metrics(request: Request):
    if os.getenv("VYTRON_METRICS_ENABLED", "false").lower() not in {"1", "true", "yes"}:
        raise HTTPException(status_code=404, detail="Metrics endpoint is disabled")
    expected = os.getenv("VYTRON_METRICS_TOKEN", "")
    supplied = request.headers.get("authorization", "")
    if not expected or not supplied.startswith("Bearer ") or not hmac.compare_digest(supplied[7:], expected):
        raise HTTPException(status_code=401, detail="Metrics authentication required")
    return Response(content=metrics_payload(), media_type=metrics_content_type())
