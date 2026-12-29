# VYTRON

VYTRON is a multi-tenant customer engagement and AI operations platform.

## Architecture principles

- Apache Cassandra is the primary operational database; no SQL database is used for application records.
- FastAPI provides the backend API.
- Kafka is the event backbone for asynchronous workflows.
- Redis is used for cache and short-lived state only.
- MinIO stores files and attachments.
- OpenSearch is an optional search index, not the source of truth.
- Existing WA@Inbox functionality must be preserved during integration.

## Repository status

This repository is being initialized from an empty repository. The first milestone is a local development foundation: FastAPI, Cassandra connectivity, Docker Compose, and a health endpoint.

## Local development

Requirements: Docker Desktop with Docker Compose.

```powershell
docker compose up --build
```

API health: http://localhost:8000/health

Cassandra CQL port: localhost:9042

**Development warning:** the Compose Cassandra node uses a single-node development configuration without production authentication or replication. Do not expose it to the internet or use it for production data.

## Planned modules

Owner dashboard, Inbox, Contacts, Deals, Tasks, Campaigns, Templates, Automations, Settings, channel account onboarding, and developer APIs.
