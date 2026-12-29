import os
from contextlib import asynccontextmanager

from cassandra.cluster import Cluster
from cassandra.auth import PlainTextAuthProvider
from fastapi import FastAPI, HTTPException

cluster = None
session = None

@asynccontextmanager
async def lifespan(app: FastAPI):
    global cluster, session
    hosts = [h.strip() for h in os.getenv("CASSANDRA_HOSTS", "cassandra").split(",") if h.strip()]
    port = int(os.getenv("CASSANDRA_PORT", "9042"))
    username = os.getenv("CASSANDRA_USERNAME")
    password = os.getenv("CASSANDRA_PASSWORD")
    auth = PlainTextAuthProvider(username=username, password=password) if username and password else None
    cluster = Cluster(contact_points=hosts, port=port, auth_provider=auth)
    try:
        session = cluster.connect()
        keyspace = os.getenv("CASSANDRA_KEYSPACE", "vytron")
        row = session.execute(
            "SELECT keyspace_name FROM system_schema.keyspaces WHERE keyspace_name = %s",
            (keyspace,),
        ).one()
        if row is None:
            raise RuntimeError(
                f"Cassandra keyspace '{keyspace}' does not exist. "
                "Apply the CQL schema before starting the API."
            )
        session.set_keyspace(keyspace)
        app.state.cassandra_session = session
        yield
    finally:
        if cluster is not None:
            cluster.shutdown()
        session = None
        cluster = None

app = FastAPI(
    title="VYTRON API",
    version="0.1.0",
    description="Multi-tenant customer engagement platform API.",
    lifespan=lifespan,
)

@app.get("/")
def root():
    return {"service": "VYTRON API", "version": app.version}

@app.get("/health/live")
def liveness():
    return {"status": "ok"}

@app.get("/health/ready")
def readiness():
    current = getattr(app.state, "cassandra_session", None)
    if current is None:
        raise HTTPException(status_code=503, detail="Cassandra is not connected")
    try:
        current.execute("SELECT release_version FROM system.local", timeout=2)
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Cassandra is unavailable") from exc
    return {"status": "ready", "database": "cassandra"}
