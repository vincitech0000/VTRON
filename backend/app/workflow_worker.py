"""Kafka consumer for durable VYTRON workflow runs.

Actions use deterministic IDs so a Kafka redelivery cannot create duplicate tasks
or notifications. Wait steps are persisted in Cassandra and resumed by a scheduler
thread after their due time; the worker never sleeps for the duration of a wait.
"""
import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from uuid import NAMESPACE_URL, UUID, uuid1, uuid5

from cassandra.auth import PlainTextAuthProvider
from cassandra.cluster import Cluster
from kafka import KafkaConsumer, KafkaProducer
from kafka.structs import TopicPartition

log = logging.getLogger("vytron.workflow_worker")
SHARDS = 16
MAX_ATTEMPTS = 5
TOPIC = "vytron.workflow.events"


def stable_id(run_id: UUID, step_key: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"vytron:{run_id}:{step_key}")


def field_value(payload, path):
    value = payload
    for part in path.split("."):
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def evaluate_condition(step, payload):
    actual = field_value(payload, str(step.get("field", "")))
    expected = step.get("value")
    operator = step.get("operator", "equals")
    if operator == "equals":
        return actual == expected
    if operator == "not_equals":
        return actual != expected
    if operator == "contains":
        return expected in actual if isinstance(actual, (str, list, set, tuple)) else False
    if operator == "exists":
        return actual is not None
    return False


def _json(value):
    return json.loads(value) if isinstance(value, str) else (value or {})


def _update_run(session, tenant_id, workflow_id, run_id, status, finished_at=None, error=None):
    session.execute(
        "UPDATE workflow_runs_by_workflow SET status=%s,finished_at=%s,error_text=%s "
        "WHERE tenant_id=%s AND workflow_id=%s AND run_id=%s",
        (status, finished_at, error, tenant_id, workflow_id, run_id),
    )


def _contact_exists(session, tenant_id, contact_id):
    return session.execute(
        "SELECT contact_id FROM contacts_by_tenant WHERE tenant_id=%s AND contact_id=%s",
        (tenant_id, contact_id),
    ).one() is not None


def _execute_action(session, tenant_id, run_id, step_key, step, payload, actor_id, stable_time):
    kind = step.get("type")
    if kind == "create_task":
        raw_contact = step.get("contact_id") or payload.get("contact_id")
        contact_id = UUID(str(raw_contact)) if raw_contact else None
        if contact_id and not _contact_exists(session, tenant_id, contact_id):
            raise ValueError("Workflow task contact is not in this tenant")
        task_id = stable_id(run_id, step_key)
        title = str(step.get("title") or "Workflow follow-up task")[:300]
        priority = str(step.get("priority") or "normal")
        session.execute(
            "INSERT INTO tasks_by_tenant (tenant_id,task_id,title,description,contact_id,assignee_id,due_at,priority,status,created_at,updated_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (tenant_id,task_id,title,step.get("description"),contact_id,None,None,priority,"open",stable_time,stable_time),
        )
        if contact_id:
            session.execute(
                "INSERT INTO tasks_by_contact (tenant_id,contact_id,updated_at,task_id,title,assignee_id,due_at,priority,status) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (tenant_id,contact_id,stable_time,task_id,title,None,None,priority,"open"),
            )
        return
    if kind == "add_tag":
        raw_contact = step.get("contact_id") or payload.get("contact_id")
        if not raw_contact:
            raise ValueError("add_tag requires contact_id in the step or event payload")
        contact_id = UUID(str(raw_contact))
        if not _contact_exists(session, tenant_id, contact_id):
            raise ValueError("Workflow tag contact is not in this tenant")
        tag = str(step.get("tag") or "").strip()
        if not tag or len(tag) > 100:
            raise ValueError("add_tag requires a tag between 1 and 100 characters")
        session.execute(
            "UPDATE contacts_by_tenant SET tags=tags+%s WHERE tenant_id=%s AND contact_id=%s",
            ({tag},tenant_id,contact_id),
        )
        return
    if kind == "send_notification":
        recipient = step.get("user_id") or actor_id
        if not recipient:
            raise ValueError("send_notification requires an actor or target user")
        user_id = UUID(str(recipient))
        member = session.execute(
            "SELECT user_id FROM users_by_tenant WHERE tenant_id=%s AND user_id=%s",
            (tenant_id,user_id),
        ).one()
        if not member:
            raise ValueError("Notification recipient is not in this tenant")
        notification_id = stable_id(run_id, step_key)
        title=str(step.get("title") or "Workflow notification")[:160]
        body=str(step.get("message") or "A workflow step completed")[:2000]
        session.execute(
            "INSERT INTO notifications_by_tenant (tenant_id,user_id,created_at,notification_id,title,body,read_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s)",
            (tenant_id,user_id,stable_time,notification_id,title,body,None),
        )
        session.execute(
            "INSERT INTO notifications_by_id (tenant_id,user_id,notification_id,created_at,title,body,read_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s)",
            (tenant_id,user_id,notification_id,stable_time,title,body,None),
        )
        return
    raise ValueError(f"Unsupported workflow action: {kind}")


def _run_nested(session, tenant_id, run_id, prefix, steps, payload, actor_id, stable_time):
    for index, step in enumerate(steps):
        if step.get("type") == "wait":
            raise ValueError("Wait steps are only supported at the top workflow level")
        if step.get("type") == "condition":
            branch = step.get("then_steps", []) if evaluate_condition(step, payload) else step.get("else_steps", [])
            _run_nested(session,tenant_id,run_id,f"{prefix}.{index}",branch,payload,actor_id,stable_time)
        else:
            _execute_action(session,tenant_id,run_id,f"{prefix}.{index}",step,payload,actor_id,stable_time)


def process_run(session, event):
    tenant_id = UUID(event["tenant_id"])
    workflow_id = UUID(event["workflow_id"])
    run_id = UUID(event["run_id"])
    actor_id = UUID(event["actor_id"]) if event.get("actor_id") else None
    run_record = session.execute(
        "SELECT status FROM workflow_runs_by_workflow WHERE tenant_id=%s AND workflow_id=%s AND run_id=%s",
        (tenant_id,workflow_id,run_id),
    ).one()
    if not run_record or run_record.status in ("paused","cancelled","completed"):
        return
    version = int(event.get("workflow_version", 1))
    snapshot = session.execute(
        "SELECT snapshot_json FROM workflow_versions_by_tenant WHERE tenant_id=%s AND workflow_id=%s AND version=%s",
        (tenant_id,workflow_id,version),
    ).one()
    if not snapshot:
        _update_run(session,tenant_id,workflow_id,run_id,"failed",datetime.now(timezone.utc),"Published workflow version snapshot not found")
        return
    definition = _json(snapshot.snapshot_json)
    payload = event.get("payload") or {}
    session.execute(
        "INSERT INTO workflow_run_state_by_id (tenant_id,run_id,workflow_id,steps_json,payload_json,actor_id,step_index,status,attempts,updated_at,error_text) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) IF NOT EXISTS",
        (tenant_id,run_id,workflow_id,json.dumps(definition.get("steps",[])),json.dumps(payload),actor_id,0,"queued",0,datetime.now(timezone.utc),None),
    )
    state = session.execute(
        "SELECT steps_json,payload_json,actor_id,step_index,status,attempts FROM workflow_run_state_by_id WHERE tenant_id=%s AND run_id=%s",
        (tenant_id,run_id),
    ).one()
    if not state or state.status in ("completed","failed","cancelled","paused"):
        return
    if state.status == "waiting" and event.get("kind") != "resume":
        return
    steps = _json(state.steps_json)
    run_row = session.execute(
        "SELECT started_at FROM workflow_runs_by_workflow WHERE tenant_id=%s AND workflow_id=%s AND run_id=%s",
        (tenant_id,workflow_id,run_id),
    ).one()
    stable_time = run_row.started_at if run_row else datetime.now(timezone.utc)
    payload = _json(state.payload_json)
    actor_id = state.actor_id
    index = int(state.step_index or 0)
    session.execute(
        "UPDATE workflow_run_state_by_id SET status=%s,updated_at=%s WHERE tenant_id=%s AND run_id=%s",
        ("running",datetime.now(timezone.utc),tenant_id,run_id),
    )
    _update_run(session,tenant_id,workflow_id,run_id,"running")
    try:
        while index < len(steps):
            live_state = session.execute("SELECT status FROM workflow_run_state_by_id WHERE tenant_id=%s AND run_id=%s",(tenant_id,run_id)).one()
            if not live_state or live_state.status in ("paused","cancelled"):
                return
            step = steps[index]
            kind = step.get("type")
            if kind == "wait":
                seconds = int(step.get("seconds",0))
                if seconds < 1 or seconds > 2592000:
                    raise ValueError("Invalid workflow wait duration")
                due_at = datetime.now(timezone.utc) + timedelta(seconds=seconds)
                shard = tenant_id.int % SHARDS
                session.execute(
                    "UPDATE workflow_run_state_by_id SET step_index=%s,status=%s,updated_at=%s WHERE tenant_id=%s AND run_id=%s",
                    (index+1,"waiting",datetime.now(timezone.utc),tenant_id,run_id),
                )
                session.execute(
                    "INSERT INTO workflow_waits_by_shard (shard,due_at,run_id,tenant_id,workflow_id) VALUES (%s,%s,%s,%s,%s)",
                    (shard,due_at,run_id,tenant_id,workflow_id),
                )
                _update_run(session,tenant_id,workflow_id,run_id,"waiting")
                return
            if kind == "condition":
                branch = step.get("then_steps", []) if evaluate_condition(step,payload) else step.get("else_steps", [])
                _run_nested(session,tenant_id,run_id,str(index),branch,payload,actor_id,stable_time)
            else:
                _execute_action(session,tenant_id,run_id,str(index),step,payload,actor_id,stable_time)
            index += 1
            session.execute(
                "UPDATE workflow_run_state_by_id SET step_index=%s,updated_at=%s WHERE tenant_id=%s AND run_id=%s",
                (index,datetime.now(timezone.utc),tenant_id,run_id),
            )
        session.execute(
            "UPDATE workflow_run_state_by_id SET status=%s,updated_at=%s WHERE tenant_id=%s AND run_id=%s",
            ("completed",datetime.now(timezone.utc),tenant_id,run_id),
        )
        _update_run(session,tenant_id,workflow_id,run_id,"completed",datetime.now(timezone.utc),None)
    except Exception as exc:
        attempts = int(state.attempts or 0) + 1
        failed = attempts >= MAX_ATTEMPTS
        session.execute(
            "UPDATE workflow_run_state_by_id SET status=%s,attempts=%s,updated_at=%s,error_text=%s WHERE tenant_id=%s AND run_id=%s",
            ("failed" if failed else "queued",attempts,datetime.now(timezone.utc),str(exc)[:1000],tenant_id,run_id),
        )
        if failed:
            _update_run(session,tenant_id,workflow_id,run_id,"failed",datetime.now(timezone.utc),str(exc)[:1000])
            return
        raise


def process_trigger(session, event):
    tenant_id=UUID(event["tenant_id"])
    event_id=UUID(event["event_id"])
    trigger_type=event["trigger_type"]
    actor_id=UUID(event["actor_id"]) if event.get("actor_id") else None
    occurred_at=datetime.fromisoformat(event["occurred_at"].replace("Z","+00:00"))
    workflows=session.execute(
        "SELECT workflow_id,status,trigger_type,version FROM workflows_by_tenant WHERE tenant_id=%s LIMIT 500",
        (tenant_id,),
    )
    for workflow in workflows:
        if workflow.status!="published" or workflow.trigger_type!=trigger_type:
            continue
        candidate_run_id=uuid1()
        session.execute(
            "INSERT INTO workflow_trigger_runs_by_event (tenant_id,event_id,workflow_id,run_id,status,created_at) "
            "VALUES (%s,%s,%s,%s,%s,%s) IF NOT EXISTS",
            (tenant_id,event_id,workflow.workflow_id,candidate_run_id,"queued",occurred_at),
        )
        mapping=session.execute(
            "SELECT run_id FROM workflow_trigger_runs_by_event WHERE tenant_id=%s AND event_id=%s AND workflow_id=%s",
            (tenant_id,event_id,workflow.workflow_id),
        ).one()
        run_id=mapping.run_id
        payload=event.get("payload") or {}
        session.execute(
            "INSERT INTO workflow_runs_by_workflow (tenant_id,workflow_id,run_id,status,trigger_source,payload_json,workflow_version,started_at,finished_at,error_text) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) IF NOT EXISTS",
            (tenant_id,workflow.workflow_id,run_id,"queued",trigger_type,json.dumps(payload),workflow.version,occurred_at,None,None),
        )
        process_run(session,{
            "kind":"manual_run",
            "tenant_id":str(tenant_id),
            "workflow_id":str(workflow.workflow_id),
            "run_id":str(run_id),
            "workflow_version":workflow.version,
            "payload":payload,
            "actor_id":str(actor_id) if actor_id else None,
        })


def scheduler_loop(session, producer):
    while True:
        now = datetime.now(timezone.utc)
        for shard in range(SHARDS):
            try:
                pending = list(session.execute(
                    "SELECT shard,created_at,event_id,payload_json FROM workflow_outbox_by_shard WHERE shard=%s LIMIT 100",
                    (shard,),
                ))
                for item in pending:
                    producer.send(TOPIC,key=str(item.event_id),value=json.loads(item.payload_json)).get(timeout=10)
                    session.execute(
                        "DELETE FROM workflow_outbox_by_shard WHERE shard=%s AND created_at=%s AND event_id=%s",
                        (item.shard,item.created_at,item.event_id),
                    )
                rows = list(session.execute(
                    "SELECT shard,due_at,run_id,tenant_id,workflow_id FROM workflow_waits_by_shard WHERE shard=%s AND due_at<=%s LIMIT 100",
                    (shard,now),
                ))
                for row in rows:
                    event = {"kind":"resume","tenant_id":str(row.tenant_id),"workflow_id":str(row.workflow_id),"run_id":str(row.run_id)}
                    producer.send(TOPIC,key=str(row.run_id),value=event).get(timeout=10)
                    session.execute(
                        "DELETE FROM workflow_waits_by_shard WHERE shard=%s AND due_at=%s AND run_id=%s",
                        (row.shard,row.due_at,row.run_id),
                    )
            except Exception:
                log.exception("Workflow wait scheduler failed for shard %s",shard)
        time.sleep(1)


def main():
    logging.basicConfig(level=os.getenv("LOG_LEVEL","INFO"))
    hosts=[x.strip() for x in os.getenv("CASSANDRA_HOSTS","cassandra").split(",") if x.strip()]
    username,password=os.getenv("CASSANDRA_USERNAME"),os.getenv("CASSANDRA_PASSWORD")
    auth=PlainTextAuthProvider(username=username,password=password) if username and password else None
    cluster=Cluster(hosts,port=int(os.getenv("CASSANDRA_PORT","9042")),auth_provider=auth)
    session=cluster.connect(os.getenv("CASSANDRA_KEYSPACE","vytron"))
    brokers=[x.strip() for x in os.getenv("KAFKA_BOOTSTRAP_SERVERS","kafka:9092").split(",") if x.strip()]
    producer=KafkaProducer(
        bootstrap_servers=brokers,
        key_serializer=lambda value:value.encode("utf-8"),
        value_serializer=lambda value:json.dumps(value).encode("utf-8"),
        acks="all",
        retries=5,
    )
    consumer=KafkaConsumer(
        TOPIC,
        bootstrap_servers=brokers,
        group_id="vytron-workflow-workers",
        enable_auto_commit=False,
        auto_offset_reset="earliest",
        value_deserializer=lambda value:json.loads(value.decode("utf-8")),
        max_poll_interval_ms=600000,
    )
    import threading
    threading.Thread(target=scheduler_loop,args=(session,producer),daemon=True).start()
    log.info("VYTRON workflow worker started")
    try:
        for message in consumer:
            try:
                if message.value.get("kind") in ("manual_run","resume"):
                    process_run(session,message.value)
                elif message.value.get("kind") == "trigger":
                    process_trigger(session,message.value)
                consumer.commit()
            except Exception:
                log.exception("Workflow event failed; retrying Kafka offset")
                consumer.seek(TopicPartition(message.topic,message.partition),message.offset)
                time.sleep(3)
    finally:
        consumer.close()
        producer.close()
        cluster.shutdown()


if __name__ == "__main__":
    main()
