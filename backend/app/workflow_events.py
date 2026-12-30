import json
from uuid import NAMESPACE_URL, UUID, uuid5


def publish_workflow_trigger(request, tenant_id: UUID, trigger_type: str,
                             resource_type: str, resource_id: UUID,
                             occurred_at, payload: dict, actor_id: UUID | None = None):
    producer=getattr(request.app.state,"kafka_producer",None)
    if producer is None:
        return False
    event_key=f"{tenant_id}:{trigger_type}:{resource_type}:{resource_id}:{occurred_at.isoformat()}"
    event_id=uuid5(NAMESPACE_URL,event_key)
    event={
        "kind":"trigger",
        "event_id":str(event_id),
        "tenant_id":str(tenant_id),
        "trigger_type":trigger_type,
        "resource_type":resource_type,
        "resource_id":str(resource_id),
        "occurred_at":occurred_at.isoformat(),
        "payload":payload,
        "actor_id":str(actor_id) if actor_id else None,
    }
    producer.send("vytron.workflow.events",key=str(event_id),value=event).get(timeout=10)
    return True
