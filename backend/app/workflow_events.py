import json
from uuid import NAMESPACE_URL, UUID, uuid5

SHARDS=16


def enqueue_workflow_event(session, tenant_id: UUID, event: dict, event_key: str, created_at):
    event_id=uuid5(NAMESPACE_URL,event_key)
    shard=tenant_id.int % SHARDS
    session.execute(
        "INSERT INTO workflow_outbox_by_shard (shard,created_at,event_id,payload_json) VALUES (%s,%s,%s,%s) IF NOT EXISTS",
        (shard,created_at,event_id,json.dumps({**event,"event_id":str(event_id)})),
    )
    return event_id


def publish_workflow_trigger(request, tenant_id: UUID, trigger_type: str,
                             resource_type: str, resource_id: UUID,
                             occurred_at, payload: dict, actor_id: UUID | None = None):
    event_key=f"{tenant_id}:{trigger_type}:{resource_type}:{resource_id}:{occurred_at.isoformat()}"
    event={
        "kind":"trigger",
        "tenant_id":str(tenant_id),
        "trigger_type":trigger_type,
        "resource_type":resource_type,
        "resource_id":str(resource_id),
        "occurred_at":occurred_at.isoformat(),
        "payload":payload,
        "actor_id":str(actor_id) if actor_id else None,
    }
    return enqueue_workflow_event(request.app.state.cassandra_session,tenant_id,event,event_key,occurred_at)
