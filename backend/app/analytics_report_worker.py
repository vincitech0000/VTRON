"""Durable scheduled analytics report delivery worker.

Run one replica per VYTRON environment. Delivery is at-least-once: a process
crash after SMTP accepts a message but before the due row is removed can cause
a duplicate on retry. The worker never sends to addresses outside the tenant.
"""
import json
import logging
import os
import smtplib
import time
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from uuid import UUID, uuid4

from cassandra.auth import PlainTextAuthProvider
from cassandra.cluster import Cluster

from app.analytics_alerts import (
    alert_delivery_failure,
    alert_queue_delay,
    evaluate_metric_anomaly_alerts_once,
    process_due_alert_escalations_once,
)
from app.analytics import (
    REPORT_SHARDS,
    _next_report_run,
    _report_period,
    generate_analytics_pdf,
    record_report_audit_event,
    report_delivery_error_code,
)

log = logging.getLogger("vytron.analytics_report_worker")


def send_report_email(recipients, report_name, report_type, start, end, pdf_bytes):
    host = os.getenv("SMTP_HOST")
    if not host:
        raise RuntimeError("SMTP_HOST is not configured")
    sender = os.getenv("SMTP_FROM", "no-reply@localhost")
    message = EmailMessage()
    message["Subject"] = f"VYTRON report: {report_name}"
    message["From"] = sender
    message["To"] = "undisclosed-recipients:;"
    message["Bcc"] = ", ".join(recipients)
    message.set_content(
        f"Your scheduled VYTRON {report_type.replace('_', ' ')} report is attached. "
        f"Reporting period: {start.isoformat()} to {end.isoformat()}."
    )
    message.add_attachment(
        pdf_bytes, maintype="application", subtype="pdf",
        filename=f"vytron-{report_type}-{start.isoformat()}-to-{end.isoformat()}.pdf",
    )
    with smtplib.SMTP(host, int(os.getenv("SMTP_PORT", "587")), timeout=20) as smtp:
        if os.getenv("SMTP_STARTTLS", "true").lower() == "true":
            smtp.starttls()
        if os.getenv("SMTP_USERNAME"):
            smtp.login(os.getenv("SMTP_USERNAME"), os.getenv("SMTP_PASSWORD", ""))
        smtp.send_message(message)


def _member_emails(session, tenant_id, recipient_ids):
    emails = []
    for raw_id in recipient_ids:
        user_id = UUID(str(raw_id))
        row = session.execute(
            "SELECT email,status FROM users_by_tenant WHERE tenant_id=%s AND user_id=%s",
            (tenant_id, user_id),
        ).one()
        if row and str(row.status or "active").casefold() == "active" and row.email:
            emails.append(str(row.email))
    if not emails:
        raise RuntimeError("No active tenant recipients have an email address")
    return list(dict.fromkeys(emails))


def _record_run_start(session, tenant_id, schedule, due_row, run_id, started_at, start, end, attempt, trigger_type):
    run_month = started_at.date().replace(day=1)
    session.execute(
        "INSERT INTO analytics_report_runs_by_tenant_month "
        "(tenant_id,run_month,started_at,run_id,report_id,report_name,report_type,"
        "trigger_type,scheduled_for,period_start,period_end,status,attempt_count,"
        "recipient_count,error_code,completed_at,actor_id) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (
            tenant_id, run_month, started_at, run_id, due_row.report_id,
            schedule.name, schedule.report_type, trigger_type, due_row.scheduled_for,
            start, end, "running", attempt, 0, None, None, None,
        ),
    )
    record_report_audit_event(
        session, tenant_id, started_at, "run_started", run_id,
        due_row.report_id, "running", attempt_count=attempt,
    )


def _record_run_finish(
    session, tenant_id, due_row, run_id, started_at, completed_at,
    status, attempt, recipient_count=0, error_code=None,
):
    run_month = started_at.date().replace(day=1)
    session.execute(
        "UPDATE analytics_report_runs_by_tenant_month SET status=%s,attempt_count=%s,"
        "recipient_count=%s,error_code=%s,completed_at=%s "
        "WHERE tenant_id=%s AND run_month=%s AND started_at=%s AND run_id=%s",
        (
            status, attempt, recipient_count, error_code, completed_at,
            tenant_id, run_month, started_at, run_id,
        ),
    )
    event_type = "delivery_succeeded" if status == "sent" else "delivery_failed"
    record_report_audit_event(
        session, tenant_id, completed_at, event_type, run_id,
        due_row.report_id, status, attempt_count=attempt,
        recipient_count=recipient_count, error_code=error_code,
    )


def process_due_report(session, due_row, now=None):
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    tenant_id, report_id = due_row.tenant_id, due_row.report_id
    schedule = session.execute(
        "SELECT name,report_type,frequency,timezone,local_time,weekday,month_day,"
        "recipients_json,enabled,next_run_at,max_attempts,retry_delay_seconds,report_config_json FROM analytics_report_schedules_by_tenant "
        "WHERE tenant_id=%s AND report_id=%s",
        (tenant_id, report_id),
    ).one()
    trigger_type = getattr(due_row, "trigger_type", None) or "scheduled"
    if not schedule or (trigger_type == "scheduled" and (not schedule.enabled or schedule.next_run_at != due_row.scheduled_for)):
        session.execute(
            "DELETE FROM analytics_report_schedule_due_by_shard "
            "WHERE shard=%s AND next_run_at=%s AND report_id=%s",
            (due_row.shard, due_row.next_run_at, report_id),
        )
        return "stale"

    recipients = json.loads(schedule.recipients_json or "[]")
    start, end = _report_period(
        due_row.scheduled_for, schedule.frequency, schedule.timezone
    )
    attempt = int(due_row.attempts or 0) + 1
    run_id = uuid4()
    started_at = now
    _record_run_start(
        session, tenant_id, schedule, due_row, run_id, started_at, start, end, attempt, trigger_type
    )
    recipient_count = 0
    try:
        report_config = json.loads(getattr(schedule, "report_config_json", None) or "{}")
        pdf_bytes = generate_analytics_pdf(
            session, tenant_id, schedule.report_type, start, end, report_config
        )
        emails = _member_emails(session, tenant_id, recipients)
        recipient_count = len(emails)
        send_report_email(
            emails, schedule.name, schedule.report_type, start, end, pdf_bytes
        )
    except Exception as exc:
        completed_at = datetime.now(timezone.utc)
        error_code = report_delivery_error_code(exc)
        _record_run_finish(
            session, tenant_id, due_row, run_id, started_at, completed_at,
            "failed", attempt, recipient_count, error_code,
        )
        try:
            alert_delivery_failure(
                session, tenant_id, report_id, run_id,
                getattr(schedule, "name", "Scheduled report"), error_code,
                now=completed_at,
            )
        except Exception:
            log.exception("Analytics delivery alert processing failed")
        raise

    completed_at = datetime.now(timezone.utc)
    _record_run_finish(
        session, tenant_id, due_row, run_id, started_at, completed_at,
        "sent", attempt, recipient_count,
    )
    if trigger_type in {"manual", "retry"}:
        session.execute(
            "UPDATE analytics_report_schedules_by_tenant SET last_run_at=%s,"
            "last_status=%s,updated_at=%s WHERE tenant_id=%s AND report_id=%s",
            (completed_at, "sent", completed_at, tenant_id, report_id),
        )
        session.execute(
            "DELETE FROM analytics_report_schedule_due_by_shard "
            "WHERE shard=%s AND next_run_at=%s AND report_id=%s",
            (due_row.shard, due_row.next_run_at, report_id),
        )
        return "sent"

    next_run = _next_report_run(
        now, schedule.frequency, schedule.timezone, schedule.local_time,
        schedule.weekday, schedule.month_day,
    )
    session.execute(
        "UPDATE analytics_report_schedules_by_tenant SET next_run_at=%s,last_run_at=%s,"
        "last_status=%s,updated_at=%s WHERE tenant_id=%s AND report_id=%s",
        (next_run, completed_at, "sent", completed_at, tenant_id, report_id),
    )
    session.execute(
        "DELETE FROM analytics_report_schedule_due_by_shard "
        "WHERE shard=%s AND next_run_at=%s AND report_id=%s",
        (due_row.shard, due_row.next_run_at, report_id),
    )
    session.execute(
        "INSERT INTO analytics_report_schedule_due_by_shard "
        "(shard,next_run_at,report_id,tenant_id,scheduled_for,attempts,trigger_type) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s)",
        (due_row.shard, next_run, report_id, tenant_id, next_run, 0, "scheduled"),
    )
    return "sent"


def poll_due_reports_once(session, now=None, limit=100):
    now = now or datetime.now(timezone.utc)
    processed = 0
    queue_alert_checked = set()
    for shard in range(REPORT_SHARDS):
        rows = list(session.execute(
            "SELECT shard,next_run_at,report_id,tenant_id,scheduled_for,attempts,trigger_type "
            "FROM analytics_report_schedule_due_by_shard "
            "WHERE shard=%s AND next_run_at <= %s LIMIT %s",
            (shard, now, limit),
        ))
        for row in rows:
            due_at = row.next_run_at
            if due_at.tzinfo is None:
                due_at = due_at.replace(tzinfo=timezone.utc)
            lag_seconds = max(0, int((now - due_at).total_seconds()))
            if lag_seconds and row.tenant_id not in queue_alert_checked:
                queue_alert_checked.add(row.tenant_id)
                try:
                    alert_queue_delay(session, row.tenant_id, lag_seconds, now=now)
                except Exception:
                    log.exception("Analytics queue delay alert processing failed")
            try:
                process_due_report(session, row, now=now)
                processed += 1
            except Exception as exc:
                attempts = int(row.attempts or 0) + 1
                schedule = session.execute(
                    "SELECT max_attempts,retry_delay_seconds FROM analytics_report_schedules_by_tenant "
                    "WHERE tenant_id=%s AND report_id=%s",
                    (row.tenant_id, row.report_id),
                ).one()
                max_attempts = int(getattr(schedule, "max_attempts", None) or 5) if schedule else 1
                retry_base = int(getattr(schedule, "retry_delay_seconds", None) or 30) if schedule else 30
                session.execute(
                    "DELETE FROM analytics_report_schedule_due_by_shard "
                    "WHERE shard=%s AND next_run_at=%s AND report_id=%s",
                    (row.shard, row.next_run_at, row.report_id),
                )
                if attempts >= max_attempts:
                    session.execute(
                        "UPDATE analytics_report_schedules_by_tenant SET last_status=%s,updated_at=%s "
                        "WHERE tenant_id=%s AND report_id=%s",
                        ("failed", now, row.tenant_id, row.report_id),
                    )
                    log.error(
                        "Scheduled report %s exhausted %s attempts; category=%s",
                        row.report_id, attempts, report_delivery_error_code(exc),
                    )
                    continue
                retry_at = now + timedelta(
                    seconds=min(3600, retry_base * (2 ** min(attempts - 1, 7)))
                )
                session.execute(
                    "INSERT INTO analytics_report_schedule_due_by_shard "
                    "(shard,next_run_at,report_id,tenant_id,scheduled_for,attempts,trigger_type) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s)",
                    (row.shard, retry_at, row.report_id, row.tenant_id,
                     row.scheduled_for, attempts, getattr(row, "trigger_type", None) or "scheduled"),
                )
                session.execute(
                    "UPDATE analytics_report_schedules_by_tenant SET last_status=%s,updated_at=%s "
                    "WHERE tenant_id=%s AND report_id=%s",
                    ("retrying", now, row.tenant_id, row.report_id),
                )
                log.error(
                    "Scheduled report %s failed; category=%s; retry %s/%s at %s",
                    row.report_id, report_delivery_error_code(exc), attempts,
                    max_attempts, retry_at,
                )
    return processed




def purge_expired_report_files_once(session, now=None, limit=100):
    """Delete archived artifacts and their metadata after tenant-configured expiry."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    processed = 0
    root = Path(os.getenv("VYTRON_REPORT_STORAGE_DIR", "/tmp/vytron-report-archive")).resolve()
    for shard in range(REPORT_SHARDS):
        rows = list(session.execute(
            "SELECT shard,expires_at,tenant_id,download_id,download_month,downloaded_at,storage_key "
            "FROM analytics_report_expired_files_by_shard "
            "WHERE shard=%s AND expires_at <= %s LIMIT %s",
            (shard, now, limit),
        ))
        for row in rows:
            if str(row.storage_key).startswith("minio://"):
                from app.object_storage import delete_object
                delete_object(row.storage_key)
            else:
                storage_path = (root / str(row.storage_key)).resolve()
                if root in storage_path.parents and storage_path.is_file():
                    storage_path.unlink()
            session.execute(
                "DELETE FROM analytics_report_downloads_by_tenant_month "
                "WHERE tenant_id=%s AND download_month=%s AND downloaded_at=%s AND download_id=%s",
                (row.tenant_id, row.download_month, row.downloaded_at, row.download_id),
            )
            session.execute(
                "DELETE FROM analytics_report_downloads_by_id "
                "WHERE tenant_id=%s AND download_id=%s",
                (row.tenant_id, row.download_id),
            )
            session.execute(
                "DELETE FROM analytics_report_expired_files_by_shard "
                "WHERE shard=%s AND expires_at=%s AND download_id=%s",
                (row.shard, row.expires_at, row.download_id),
            )
            record_report_audit_event(
                session, row.tenant_id, now, "download_expired",
                row.download_id, row.download_id, "expired",
                attempt_count=0, recipient_count=0,
            )
            processed += 1
    return processed

def main():
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
    hosts = [item.strip() for item in os.getenv("CASSANDRA_HOSTS", "cassandra").split(",") if item.strip()]
    username, password = os.getenv("CASSANDRA_USERNAME"), os.getenv("CASSANDRA_PASSWORD")
    auth = PlainTextAuthProvider(username=username, password=password) if username and password else None
    cluster = Cluster(
        hosts, port=int(os.getenv("CASSANDRA_PORT", "9042")), auth_provider=auth
    )
    session = cluster.connect(os.getenv("CASSANDRA_KEYSPACE", "vytron"))
    environment_id = os.getenv("VYTRON_ENVIRONMENT_ID", "default")[:80]
    poll_seconds = max(5, int(os.getenv("VYTRON_REPORT_POLL_SECONDS", "30")))
    log.info("VYTRON scheduled analytics report worker started")
    last_anomaly_evaluation_day = None
    try:
        while True:
            now = datetime.now(timezone.utc)
            try:
                count = poll_due_reports_once(session, now=now)
                expired = purge_expired_report_files_once(session, now=now)
                escalated = process_due_alert_escalations_once(session, now=now)
                if escalated:
                    log.info("Escalated %s still-open analytics alert(s)", escalated)
                if last_anomaly_evaluation_day != now.date():
                    try:
                        anomaly_result = evaluate_metric_anomaly_alerts_once(session, now=now)
                        last_anomaly_evaluation_day = now.date()
                        if anomaly_result["evaluated"]:
                            log.info(
                                "Evaluated analytics anomaly rules for %s tenant(s)",
                                anomaly_result["evaluated"],
                            )
                    except Exception:
                        log.exception("Analytics anomaly evaluation failed")
                session.execute(
                    "INSERT INTO analytics_report_worker_heartbeat_by_environment "
                    "(environment_id,last_seen_at,last_success_at,last_error_code,processed_count,expired_files_count) "
                    "VALUES (%s,%s,%s,%s,%s,%s)",
                    (environment_id, datetime.now(timezone.utc), datetime.now(timezone.utc),
                     None, count, expired),
                )
                if count:
                    log.info("Processed %s scheduled analytics report(s)", count)
                if expired:
                    log.info("Removed %s expired report artifact(s)", expired)
            except Exception:
                log.exception("Scheduled analytics poll failed")
                session.execute(
                    "INSERT INTO analytics_report_worker_heartbeat_by_environment "
                    "(environment_id,last_seen_at,last_error_code,processed_count,expired_files_count) "
                    "VALUES (%s,%s,%s,%s,%s)",
                    (environment_id, datetime.now(timezone.utc), "worker_poll_error", 0, 0),
                )
            time.sleep(poll_seconds)
    finally:
        cluster.shutdown()


if __name__ == "__main__":
    main()
