import os
from contextlib import asynccontextmanager
from cassandra.cluster import Cluster
from cassandra.auth import PlainTextAuthProvider
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from .auth import router as auth_router
from .team import router as team_router
from .resources import router as resources_router
from .inbox import router as inbox_router
from .workflows import router as workflows_router
from .billing import router as billing_router
from .customer360 import router as customer360_router
from .campaigns import router as campaigns_router
from .campaign_provider_config import router as campaign_provider_config_router
from .segments import router as segments_router
from .ai import router as ai_router
from .analytics import router as analytics_router
from .analytics_alerts import router as analytics_alerts_router
from .consent import router as consent_router
from .notifications import router as notifications_router
from .campaign_webhooks import router as campaign_webhooks_router
from .stalwart_mail_admin import router as stalwart_mail_admin_router
from .stalwart_mail_client import router as stalwart_mail_client_router
from .email_inbox_sync import router as email_inbox_sync_router

cluster = None

@asynccontextmanager
async def lifespan(app: FastAPI):
    global cluster
    hosts = [h.strip() for h in os.getenv("CASSANDRA_HOSTS", "cassandra").split(",") if h.strip()]
    auth = None
    username, password = os.getenv("CASSANDRA_USERNAME"), os.getenv("CASSANDRA_PASSWORD")
    if username and password:
        auth = PlainTextAuthProvider(username=username, password=password)
    cluster = Cluster(contact_points=hosts, port=int(os.getenv("CASSANDRA_PORT", "9042")), auth_provider=auth)
    try:
        session = cluster.connect()
        keyspace = os.getenv("CASSANDRA_KEYSPACE", "vytron")
        if session.execute("SELECT keyspace_name FROM system_schema.keyspaces WHERE keyspace_name=%s", (keyspace,)).one() is None:
            raise RuntimeError(f"Cassandra keyspace {keyspace!r} is missing; apply database/schema.cql")
        session.set_keyspace(keyspace)
        app.state.cassandra_session = session
        yield
    finally:
        if cluster:
            cluster.shutdown()
            cluster = None

app = FastAPI(title="VYTRON API", version="0.2.0", description="Multi-tenant customer engagement platform", lifespan=lifespan)

# Explicit origins are required because mailbox sessions use credentialed HttpOnly cookies.
cors_origins = [x.strip().rstrip("/") for x in os.getenv(
    "VYTRON_CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000"
).split(",") if x.strip()]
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
app.include_router(campaigns_router, prefix="/v1")
app.include_router(campaign_provider_config_router, prefix="/v1")
app.include_router(campaign_webhooks_router, prefix="/v1")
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
def readiness():
    session = getattr(app.state, "cassandra_session", None)
    if session is None:
        raise HTTPException(status_code=503, detail="Cassandra is not connected")
    try:
        session.execute("SELECT release_version FROM system.local", timeout=2)
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Cassandra is unavailable") from exc
    return {"status": "ready", "database": "cassandra"}
