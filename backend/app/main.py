import os
import json
from contextlib import asynccontextmanager
from cassandra.cluster import Cluster
from cassandra.auth import PlainTextAuthProvider
from kafka import KafkaProducer
from fastapi import FastAPI, HTTPException
from .auth import router as auth_router
from .resources import router as resources_router
from .inbox import router as inbox_router
from .workflows import router as workflows_router
from .billing import router as billing_router
from .customer360 import router as customer360_router
from .campaigns import router as campaigns_router
from .ai import router as ai_router
from .analytics import router as analytics_router
from .consent import router as consent_router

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
    producer = None
    try:
        session = cluster.connect()
        keyspace = os.getenv("CASSANDRA_KEYSPACE", "vytron")
        if session.execute("SELECT keyspace_name FROM system_schema.keyspaces WHERE keyspace_name=%s", (keyspace,)).one() is None:
            raise RuntimeError(f"Cassandra keyspace {keyspace!r} is missing; apply database/schema.cql")
        session.set_keyspace(keyspace)
        app.state.cassandra_session = session
        brokers=os.getenv("KAFKA_BOOTSTRAP_SERVERS")
        if brokers:
            producer=KafkaProducer(
                bootstrap_servers=[item.strip() for item in brokers.split(",") if item.strip()],
                key_serializer=lambda value: value.encode("utf-8"),
                value_serializer=lambda value: json.dumps(value).encode("utf-8"),
                acks="all",
                retries=5,
            )
            app.state.kafka_producer=producer
        else:
            app.state.kafka_producer=None
        yield
    finally:
        if producer:
            producer.flush(timeout=10)
            producer.close(timeout=10)
        if cluster:
            cluster.shutdown()
            cluster = None

app = FastAPI(title="VYTRON API", version="0.2.0", description="Multi-tenant customer engagement platform", lifespan=lifespan)
app.include_router(auth_router, prefix="/v1")
app.include_router(inbox_router, prefix="/v1")
app.include_router(workflows_router, prefix="/v1")
app.include_router(billing_router, prefix="/v1")
app.include_router(consent_router, prefix="/v1")
app.include_router(analytics_router, prefix="/v1")
app.include_router(ai_router, prefix="/v1")
app.include_router(campaigns_router, prefix="/v1")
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
