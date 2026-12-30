"""Durable scheduled analytics report delivery worker.

Run one replica per VYTRON environment. Delivery is at-least-once: a process
crash after SMTP accepts a message but before the due row is removed can cause
a duplicate on retry. The worker never sends to addresses outside the tenant.
"""
import logging
import os
import smtplib
import time
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from uuid import UUID

from cassandra.auth import PlainTextAuthProvider
from cassandra.cluster import Cluster

from app.analytics import (
    REPORT_SHARDS,
    _next_report_run,
    _report_period,
    generate_analytics_pdf,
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


def process_due_report(session, due_row, now=None):
    now = now or datetime.now(timezone.utc)
    tenant_id, report_id = due_row.tenant_id, due_row.report_id
    schedule = session.execute(
        "SELECT name,report_type,frequency,timezone,local_time,weekday,month_day,"
        "recipients_json,enabled,next_run_at FROM analytics_report_schedules_by_tenant "
        "WHERE tenant_id=%s AND report_id=%s",
        (tenant_id, report_id),
    ).one()
    if not schedule or not schedule.enabled or schedule.next_run_at != due_row.scheduled_for:
        session.execute(
            "DELETE FROM analytics_report_schedule_due_by_shard "
            "WHERE shard=%s AND next_run_at=%s AND report_id=%s",
            (due_row.shard, due_row.next_run_at, report_id),
        )
        return "stale"
    import json
    recipients = json.loads(schedule.recipients_json or "[]")
    start, end = _report_period(
        due_row.scheduled_for, schedule.frequency, schedule.timezone
    )
    pdf_bytes = generate_analytics_pdf(
        session, tenant_id, schedule.report_type, start, end
    )
    emails = _member_emails(session, tenant_id, recipients)
    send_report_email(
        emails, schedule.name, schedule.report_type, start, end, pdf_bytes
    )

    next_run = _next_report_run(
        now, schedule.frequency, schedule.timezone, schedule.local_time,
        schedule.weekday, schedule.month_day,
    )
    session.execute(
        "UPDATE analytics_report_schedules_by_tenant SET next_run_at=%s,last_run_at=%s,"
        "last_status=%s,updated_at=%s WHERE tenant_id=%s AND report_id=%s",
        (next_run, now, "sent", now, tenant_id, report_id),
    )
    session.execute(
        "DELETE FROM analytics_report_schedule_due_by_shard "
        "WHERE shard=%s AND next_run_at=%s AND report_id=%s",
        (due_row.shard, due_row.next_run_at, report_id),
    )
    session.execute(
        "INSERT INTO analytics_report_schedule_due_by_shard "
        "(shard,next_run_at,report_id,tenant_id,scheduled_for,attempts) "
        "VALUES (%s,%s,%s,%s,%s,%s)",
        (due_row.shard, next_run, report_id, tenant_id, next_run, 0),
    )
    return "sent"


def poll_due_reports_once(session, now=None, limit=100):
    now = now or datetime.now(timezone.utc)
    processed = 0
    for shard in range(REPORT_SHARDS):
        rows = list(session.execute(
            "SELECT shard,next_run_at,report_id,tenant_id,scheduled_for,attempts "
            "FROM analytics_report_schedule_due_by_shard "
            "WHERE shard=%s AND next_run_at <= %s LIMIT %s",
            (shard, now, limit),
        ))
        for row in rows:
            try:
                process_due_report(session, row, now=now)
                processed += 1
            except Exception as exc:
                attempts = int(row.attempts or 0) + 1
                retry_at = now + timedelta(seconds=min(3600, 30 * (2 ** min(attempts, 7))))
                session.execute(
                    "DELETE FROM analytics_report_schedule_due_by_shard "
                    "WHERE shard=%s AND next_run_at=%s AND report_id=%s",
                    (row.shard, row.next_run_at, row.report_id),
                )
                session.execute(
                    "INSERT INTO analytics_report_schedule_due_by_shard "
                    "(shard,next_run_at,report_id,tenant_id,scheduled_for,attempts) "
                    "VALUES (%s,%s,%s,%s,%s,%s)",
                    (row.shard, retry_at, row.report_id, row.tenant_id,
                     row.scheduled_for, attempts),
                )
                session.execute(
                    "UPDATE analytics_report_schedules_by_tenant SET last_status=%s,updated_at=%s "
                    "WHERE tenant_id=%s AND report_id=%s",
                    ("retrying", now, row.tenant_id, row.report_id),
                )
                log.exception("Scheduled report %s failed; retry %s at %s", row.report_id, attempts, retry_at)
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
    log.info("VYTRON scheduled analytics report worker started")
    try:
        while True:
            try:
                count = poll_due_reports_once(session)
                if count:
                    log.info("Processed %s scheduled analytics report(s)", count)
            except Exception:
                log.exception("Scheduled analytics poll failed")
            time.sleep(max(5, int(os.getenv("VYTRON_REPORT_POLL_SECONDS", "30"))))
    finally:
        cluster.shutdown()


if __name__ == "__main__":
    main()
