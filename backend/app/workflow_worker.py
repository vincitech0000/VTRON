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
from uuid import NAMESPACE_URL, UUID, uuid1, uuid4, uuid5
import socket
from .workflow_events import enqueue_workflow_event

from app.cassandra_connection import create_cassandra_cluster, kafka_client_config

from kafka import KafkaConsumer, KafkaProducer
from kafka.structs import TopicPartition

log = logging.getLogger("vytron.workflow_worker")
SHARDS = 16
MAX_ATTEMPTS = 5
TOPIC = "vytron.workflow.events"
SCHEDULER_LEASE_NAME = "workflow-scheduler"
SCHEDULER_LEASE_SECONDS = 30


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
            failed_at = datetime.now(timezone.utc)
            error_text = str(exc)[:1000]
            _update_run(session,tenant_id,workflow_id,run_id,"failed",failed_at,error_text)
            session.execute(
                "INSERT INTO workflow_dead_letters_by_tenant "
                "(tenant_id,run_id,workflow_id,failed_at,trigger_source,attempts,error_text,payload_json,status,retry_count,resolved_at) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (tenant_id,run_id,workflow_id,failed_at,event.get("trigger_type") or event.get("kind"),
                 attempts,error_text,json.dumps(payload),"open",0,None),
            )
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


def acquire_workflow_scheduler_lease(session, worker_id, lease_token, now=None):
    """Single-leader lease for scanners; Kafka consumers may still scale out."""
    now = now or datetime.now(timezone.utc)
    lease_until = now + timedelta(seconds=SCHEDULER_LEASE_SECONDS)
    row = session.execute(
        "SELECT worker_id,lease_token,lease_until FROM workflow_scheduler_leases_by_name WHERE lease_name=%s",
        (SCHEDULER_LEASE_NAME,),
    ).one()
    if row is None:
        session.execute(
            "INSERT INTO workflow_scheduler_leases_by_name (lease_name,worker_id,lease_token,lease_until,updated_at) "
            "VALUES (%s,%s,%s,%s,%s) IF NOT EXISTS",
            (SCHEDULER_LEASE_NAME,worker_id,lease_token,lease_until,now),
        )
        row = session.execute(
            "SELECT worker_id,lease_token,lease_until FROM workflow_scheduler_leases_by_name WHERE lease_name=%s",
            (SCHEDULER_LEASE_NAME,),
        ).one()
    if not row:
        return False
    current_until = row.lease_until
    current_token = row.lease_token
    if str(row.worker_id) == worker_id and current_token == lease_token:
        result = session.execute(
            "UPDATE workflow_scheduler_leases_by_name SET lease_until=%s,updated_at=%s "
            "WHERE lease_name=%s IF lease_token=%s",
            (lease_until,now,SCHEDULER_LEASE_NAME,lease_token),
        ).one()
        return bool(getattr(result,"applied",False))
    if current_until and current_until > now:
        return False
    result = session.execute(
        "UPDATE workflow_scheduler_leases_by_name SET worker_id=%s,lease_token=%s,lease_until=%s,updated_at=%s "
        "WHERE lease_name=%s IF lease_token=%s AND lease_until=%s",
        (worker_id,lease_token,lease_until,now,SCHEDULER_LEASE_NAME,current_token,current_until),
    ).one()
    return bool(getattr(result,"applied",False))


def _publish_due_scheduled_workflows(session, tenant_id, workflow_id, version, due_at, interval_minutes):
    event_key = f"scheduled:{tenant_id}:{workflow_id}:{due_at.isoformat()}"
    payload = {"kind":"trigger","tenant_id":str(tenant_id),"trigger_type":"scheduled",
               "resource_type":"workflow","resource_id":str(workflow_id),
               "occurred_at":due_at.isoformat(),"payload":{"scheduled_for":due_at.isoformat()},
               "actor_id":None}
    enqueue_workflow_event(session,tenant_id,payload,event_key,due_at)
    next_due = due_at + timedelta(minutes=interval_minutes)
    session.execute(
        "INSERT INTO workflow_schedule_due_by_shard (shard,due_at,tenant_id,workflow_id,version,interval_minutes) "
        "VALUES (%s,%s,%s,%s,%s,%s)",
        (tenant_id.int % SHARDS,next_due,tenant_id,workflow_id,version,interval_minutes),
    )


def _scan_task_overdue(session, shard, now):
    rows = list(session.execute(
        "SELECT shard,due_at,tenant_id,task_id,contact_id,title,status FROM tasks_due_by_shard "
        "WHERE shard=%s AND due_at<=%s LIMIT 100",
        (shard,now),
    ))
    for row in rows:
        if str(row.status or "").casefold() not in {"open","pending","in_progress","in progress"}:
            session.execute(
                "DELETE FROM tasks_due_by_shard WHERE shard=%s AND due_at=%s AND task_id=%s",
                (row.shard,row.due_at,row.task_id),
            )
            continue
        marker = session.execute(
            "INSERT INTO task_overdue_events_by_tenant (tenant_id,task_id,due_at,event_id,emitted_at) "
            "VALUES (%s,%s,%s,%s,%s) IF NOT EXISTS",
            (row.tenant_id,row.task_id,row.due_at,uuid5(NAMESPACE_URL,f"task-overdue:{row.tenant_id}:{row.task_id}:{row.due_at.isoformat()}"),now),
        ).one()
        if bool(getattr(marker,"applied",False)):
            event_key = f"task-overdue:{row.tenant_id}:{row.task_id}:{row.due_at.isoformat()}"
            event = {"kind":"trigger","tenant_id":str(row.tenant_id),"trigger_type":"task.overdue",
                     "resource_type":"task","resource_id":str(row.task_id),"occurred_at":now.isoformat(),
                     "payload":{"task_id":str(row.task_id),"contact_id":str(row.contact_id) if row.contact_id else None,
                                "title":row.title,"due_at":row.due_at.isoformat(),"status":row.status},
                     "actor_id":None}
            enqueue_workflow_event(session,row.tenant_id,event,event_key,now)
        session.execute(
            "DELETE FROM tasks_due_by_shard WHERE shard=%s AND due_at=%s AND task_id=%s",
            (row.shard,row.due_at,row.task_id),
        )


def scheduler_loop(session, producer):
    worker_id = os.getenv("VYTRON_WORKFLOW_WORKER_ID") or socket.gethostname()
    lease_token = uuid4()
    environment = os.getenv("VYTRON_ENVIRONMENT_ID","default")
    last_error_code = None
    while True:
        now = datetime.now(timezone.utc)
        try:
            if not acquire_workflow_scheduler_lease(session,worker_id,lease_token,now):
                time.sleep(2)
                continue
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
                    waits = list(session.execute(
                        "SELECT shard,due_at,run_id,tenant_id,workflow_id FROM workflow_waits_by_shard WHERE shard=%s AND due_at<=%s LIMIT 100",
                        (shard,now),
                    ))
                    for row in waits:
                        event = {"kind":"resume","tenant_id":str(row.tenant_id),"workflow_id":str(row.workflow_id),"run_id":str(row.run_id)}
                        producer.send(TOPIC,key=str(row.run_id),value=event).get(timeout=10)
                        session.execute(
                            "DELETE FROM workflow_waits_by_shard WHERE shard=%s AND due_at=%s AND run_id=%s",
                            (row.shard,row.due_at,row.run_id),
                        )
                    scheduled = list(session.execute(
                        "SELECT shard,due_at,tenant_id,workflow_id,version,interval_minutes "
                        "FROM workflow_schedule_due_by_shard WHERE shard=%s AND due_at<=%s LIMIT 100",
                        (shard,now),
                    ))
                    for row in scheduled:
                        workflow = session.execute(
                            "SELECT status,trigger_type,version FROM workflows_by_tenant WHERE tenant_id=%s AND workflow_id=%s",
                            (row.tenant_id,row.workflow_id),
                        ).one()
                        if workflow and workflow.status == "published" and workflow.trigger_type == "scheduled":
                            _publish_due_scheduled_workflows(
                                session,row.tenant_id,row.workflow_id,workflow.version,row.due_at,row.interval_minutes
                            )
                        session.execute(
                            "DELETE FROM workflow_schedule_due_by_shard WHERE shard=%s AND due_at=%s AND workflow_id=%s",
                            (row.shard,row.due_at,row.workflow_id),
                        )
                    _scan_task_overdue(session,shard,now)
                except Exception as exc:
                    last_error_code=type(exc).__name__
                    log.exception("Workflow scheduler failed for shard %s",shard)
            heartbeat_at = datetime.now(timezone.utc)
            if last_error_code is None:
                last_success_at = heartbeat_at
            else:
                previous = session.execute(
                    "SELECT last_success_at FROM workflow_worker_heartbeat_by_environment "
                    "WHERE environment_id=%s",
                    (environment,),
                ).one()
                last_success_at = getattr(previous,"last_success_at",None) if previous else None
            session.execute(
                "INSERT INTO workflow_worker_heartbeat_by_environment "
                "(environment_id,worker_id,last_seen_at,last_success_at,last_error_code) VALUES (%s,%s,%s,%s,%s)",
                (environment,worker_id,heartbeat_at,last_success_at,last_error_code),
            )
            last_error_code=None
        except Exception as exc:
            last_error_code=type(exc).__name__
            log.exception("Workflow scheduler lease or heartbeat failed")
        time.sleep(1)


def main():
    logging.basicConfig(level=os.getenv("LOG_LEVEL","INFO"))
    cluster=create_cassandra_cluster()
    session=cluster.connect(os.getenv("CASSANDRA_KEYSPACE","vytron"))
    brokers=[x.strip() for x in os.getenv("KAFKA_BOOTSTRAP_SERVERS","kafka:9092").split(",") if x.strip()]
    producer=KafkaProducer(
        bootstrap_servers=brokers,
        **kafka_client_config(),
        key_serializer=lambda value:value.encode("utf-8"),
        value_serializer=lambda value:json.dumps(value).encode("utf-8"),
        acks="all",
        retries=5,
    )
    consumer=KafkaConsumer(
        TOPIC,
        bootstrap_servers=brokers,
        **kafka_client_config(),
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
