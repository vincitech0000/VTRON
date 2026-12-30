"""Owner-managed analytics alert rules and notification dispatch.

The report worker is intentionally a single replica per environment. Alert
cooldowns use a read/update row in Cassandra and are not a distributed lock.
"""
import json
import logging
import os
import smtplib
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from .auth import current_user, owner
from .analytics import METRICS, REPORT_SHARDS, _month_offset, _report_month

router = APIRouter()
log = logging.getLogger("vytron.analytics_alerts")

ALERT_TYPES = {"delivery_failure", "queue_delay", "metric_anomaly"}
ALERT_SHARDS = REPORT_SHARDS
MAX_RULES_PER_TENANT = 25
MAX_METRIC_ANOMALY_RULES_PER_TENANT = 10
MAX_ALERT_HISTORY_MONTHS = 3
MAX_ALERT_HISTORY_LIMIT = 200
MAX_ALERT_ANALYTICS_DAYS = 90
DEFAULT_COOLDOWN_SECONDS = 900
DEFAULT_ACK_SLA_SECONDS = 900
DEFAULT_RESOLUTION_SLA_SECONDS = 3600
MAX_ALERT_RECIPIENTS = 50
MAX_ESCALATION_DELAY_SECONDS = 604800


def _validate_alert_rule(body):
    name = body.get("name")
    alert_type = body.get("alert_type")
    config = body.get("config", {})
    enabled = body.get("enabled", True)
    cooldown_seconds = body.get("cooldown_seconds", DEFAULT_COOLDOWN_SECONDS)
    ack_sla_seconds = body.get("ack_sla_seconds", DEFAULT_ACK_SLA_SECONDS)
    resolution_sla_seconds = body.get("resolution_sla_seconds", DEFAULT_RESOLUTION_SLA_SECONDS)

    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 80:
        raise HTTPException(422, "name must contain 1–80 characters")
    if not isinstance(alert_type, str) or alert_type not in ALERT_TYPES:
        raise HTTPException(422, "alert_type must be delivery_failure, queue_delay or metric_anomaly")
    if not isinstance(config, dict):
        raise HTTPException(422, "config must be an object")
    if not isinstance(enabled, bool):
        raise HTTPException(422, "enabled must be a boolean")
    if (
        isinstance(cooldown_seconds, bool)
        or not isinstance(cooldown_seconds, int)
        or not 60 <= cooldown_seconds <= 86400
    ):
        raise HTTPException(422, "cooldown_seconds must be between 60 and 86400")

    normalized = {}
    if alert_type == "delivery_failure":
        normalized = {}
    elif alert_type == "queue_delay":
        threshold = config.get("threshold_seconds", 300)
        if isinstance(threshold, bool) or not isinstance(threshold, int) or not 60 <= threshold <= 86400:
            raise HTTPException(422, "threshold_seconds must be between 60 and 86400")
        normalized = {"threshold_seconds": threshold}
    else:
        metric = config.get("metric")
        baseline_days = config.get("baseline_days", 7)
        threshold_percent = config.get("threshold_percent", 50)
        direction = config.get("direction", "any")
        minimum_baseline = config.get("minimum_baseline", 5)
        if not isinstance(metric, str) or metric not in METRICS:
            raise HTTPException(422, "metric must be a supported workspace analytics metric")
        if isinstance(baseline_days, bool) or not isinstance(baseline_days, int) or not 3 <= baseline_days <= 30:
            raise HTTPException(422, "baseline_days must be between 3 and 30")
        if (
            isinstance(threshold_percent, bool)
            or not isinstance(threshold_percent, (int, float))
            or not 10 <= threshold_percent <= 1000
        ):
            raise HTTPException(422, "threshold_percent must be between 10 and 1000")
        if not isinstance(direction, str) or direction not in {"increase", "decrease", "any"}:
            raise HTTPException(422, "direction must be increase, decrease or any")
        if (
            isinstance(minimum_baseline, bool)
            or not isinstance(minimum_baseline, int)
            or not 1 <= minimum_baseline <= 1000000
        ):
            raise HTTPException(422, "minimum_baseline must be between 1 and 1000000")
        normalized = {
            "metric": metric,
            "baseline_days": baseline_days,
            "threshold_percent": float(threshold_percent),
            "direction": direction,
            "minimum_baseline": minimum_baseline,
        }
    for field, value in (("ack_sla_seconds", ack_sla_seconds), ("resolution_sla_seconds", resolution_sla_seconds)):
        if isinstance(value, bool) or not isinstance(value, int) or not 60 <= value <= MAX_ESCALATION_DELAY_SECONDS:
            raise HTTPException(422, f"{field} must be between 60 and 604800")

    notification_user_ids = body.get("notification_user_ids", [])
    escalation_user_ids = body.get("escalation_user_ids", [])
    for field, value in (("notification_user_ids", notification_user_ids), ("escalation_user_ids", escalation_user_ids)):
        if not isinstance(value, list) or len(value) > MAX_ALERT_RECIPIENTS:
            raise HTTPException(422, f"{field} must be a list of at most {MAX_ALERT_RECIPIENTS} user IDs")
        normalized_ids = []
        for item in value:
            try:
                uid = str(UUID(str(item)))
            except (ValueError, TypeError, AttributeError):
                raise HTTPException(422, f"{field} contains an invalid user ID")
            if uid in normalized_ids:
                raise HTTPException(422, f"{field} cannot contain duplicate user IDs")
            normalized_ids.append(uid)
        if field == "notification_user_ids":
            notification_user_ids = normalized_ids
        else:
            escalation_user_ids = normalized_ids
    escalation_after_seconds = body.get("escalation_after_seconds")
    if escalation_after_seconds is not None and (
        isinstance(escalation_after_seconds, bool) or not isinstance(escalation_after_seconds, int)
        or not 60 <= escalation_after_seconds <= MAX_ESCALATION_DELAY_SECONDS
    ):
        raise HTTPException(422, "escalation_after_seconds must be null or between 60 and 604800")
    if escalation_after_seconds is None and escalation_user_ids:
        raise HTTPException(422, "escalation_user_ids require escalation_after_seconds")
    return {
        "name": name.strip(), "alert_type": alert_type, "config": normalized,
        "enabled": enabled, "cooldown_seconds": cooldown_seconds,
        "notification_user_ids": notification_user_ids,
        "escalation_after_seconds": escalation_after_seconds,
        "escalation_user_ids": escalation_user_ids,
        "ack_sla_seconds": ack_sla_seconds,
        "resolution_sla_seconds": resolution_sla_seconds,
    }


def _json_user_ids(raw):
    try:
        values = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    if not isinstance(values, list):
        return []
    result = []
    for value in values:
        try:
            result.append(str(UUID(str(value))))
        except (ValueError, TypeError, AttributeError):
            continue
    return result


def _validate_member_ids(session, tenant_id, user_ids, field_name):
    if not user_ids:
        return []
    rows = session.execute(
        "SELECT user_id,status FROM users_by_tenant WHERE tenant_id=%s", (tenant_id,)
    )
    active_ids = {
        str(row.user_id) for row in rows
        if getattr(row, "user_id", None)
        and str(getattr(row, "status", "active")).casefold() == "active"
    }
    if any(user_id not in active_ids for user_id in user_ids):
        raise HTTPException(422, f"{field_name} must contain only active members of this workspace")
    return user_ids


def _rule_dict(row):
    try:
        config = json.loads(row.config_json or "{}")
    except (TypeError, ValueError):
        config = {}
    return {
        "rule_id": str(row.rule_id),
        "name": row.name,
        "alert_type": row.alert_type,
        "config": config,
        "enabled": bool(row.enabled),
        "cooldown_seconds": int(row.cooldown_seconds or DEFAULT_COOLDOWN_SECONDS),
        "notification_user_ids": _json_user_ids(getattr(row, "notification_user_ids_json", None)),
        "escalation_after_seconds": getattr(row, "escalation_after_seconds", None),
        "escalation_user_ids": _json_user_ids(getattr(row, "escalation_user_ids_json", None)),
        "ack_sla_seconds": int(getattr(row, "ack_sla_seconds", None) or DEFAULT_ACK_SLA_SECONDS),
        "resolution_sla_seconds": int(getattr(row, "resolution_sla_seconds", None) or DEFAULT_RESOLUTION_SLA_SECONDS),
        "created_at": row.created_at.isoformat() if getattr(row, "created_at", None) else None,
        "updated_at": row.updated_at.isoformat() if getattr(row, "updated_at", None) else None,
    }


@router.get("/analytics/alert-rules")
def list_analytics_alert_rules(request: Request, user=Depends(owner)):
    tenant_id = UUID(user["tenant_id"])
    rows = request.app.state.cassandra_session.execute(
        "SELECT rule_id,name,alert_type,config_json,enabled,cooldown_seconds,created_at,updated_at,"
        "notification_user_ids_json,escalation_after_seconds,escalation_user_ids_json,ack_sla_seconds,resolution_sla_seconds "
        "FROM analytics_alert_rules_by_tenant WHERE tenant_id=%s LIMIT %s",
        (tenant_id, MAX_RULES_PER_TENANT),
    )
    return {"items": [_rule_dict(row) for row in rows]}


@router.get("/analytics/alert-recipients")
def list_analytics_alert_recipients(request: Request, user=Depends(owner)):
    tenant_id = UUID(user["tenant_id"])
    rows = request.app.state.cassandra_session.execute(
        "SELECT user_id,email,display_name,role,status FROM users_by_tenant WHERE tenant_id=%s",
        (tenant_id,),
    )
    items = []
    for row in rows:
        if not getattr(row, "user_id", None) or str(getattr(row, "status", "active")).casefold() != "active":
            continue
        items.append({
            "user_id": str(row.user_id), "email": str(getattr(row, "email", "") or ""),
            "display_name": str(getattr(row, "display_name", "") or ""),
            "role": str(getattr(row, "role", "") or ""),
        })
    items.sort(key=lambda item: (item["display_name"].casefold(), item["email"].casefold()))
    return {"items": items}


@router.post("/analytics/alert-rules", status_code=201)
def create_analytics_alert_rule(request: Request, body: dict, user=Depends(owner)):
    values = _validate_alert_rule(body)
    tenant_id, actor_id = UUID(user["tenant_id"]), UUID(user["user_id"])
    session = request.app.state.cassandra_session
    _validate_member_ids(session, tenant_id, values["notification_user_ids"], "notification_user_ids")
    _validate_member_ids(session, tenant_id, values["escalation_user_ids"], "escalation_user_ids")
    count_rows = list(session.execute(
        "SELECT rule_id,alert_type FROM analytics_alert_rules_by_tenant WHERE tenant_id=%s LIMIT %s",
        (tenant_id, MAX_RULES_PER_TENANT + 1),
    ))
    if len(count_rows) >= MAX_RULES_PER_TENANT:
        raise HTTPException(409, "A workspace can have at most 25 analytics alert rules")
    if values["alert_type"] == "metric_anomaly" and sum(
        1 for row in count_rows if getattr(row, "alert_type", None) == "metric_anomaly"
    ) >= MAX_METRIC_ANOMALY_RULES_PER_TENANT:
        raise HTTPException(409, "A workspace can have at most 10 metric anomaly rules")
    now, rule_id = datetime.now(timezone.utc), uuid4()
    session.execute(
        "INSERT INTO analytics_alert_rules_by_tenant "
        "(tenant_id,rule_id,name,alert_type,config_json,enabled,cooldown_seconds,created_by,created_at,updated_at,"
        "notification_user_ids_json,escalation_after_seconds,escalation_user_ids_json,ack_sla_seconds,resolution_sla_seconds) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (tenant_id, rule_id, values["name"], values["alert_type"],
         json.dumps(values["config"], separators=(",", ":")), values["enabled"],
         values["cooldown_seconds"], actor_id, now, now,
         json.dumps(values["notification_user_ids"]), values["escalation_after_seconds"],
         json.dumps(values["escalation_user_ids"]), values["ack_sla_seconds"], values["resolution_sla_seconds"]),
    )
    session.execute(
        "INSERT INTO analytics_alert_rule_tenants_by_shard "
        "(shard,tenant_id,updated_at) VALUES (%s,%s,%s)",
        (tenant_id.int % ALERT_SHARDS, tenant_id, now),
    )
    _write_alert_audit(session, tenant_id, _report_month(now), now, "rule_created", rule_id=rule_id,
                       actor_id=actor_id, status="enabled" if values["enabled"] else "paused",
                       details={"alert_type": values["alert_type"], "name": values["name"]})
    return {"rule_id": str(rule_id), **values, "created_at": now.isoformat()}


@router.put("/analytics/alert-rules/{rule_id}")
def update_analytics_alert_rule(rule_id: str, request: Request, body: dict, user=Depends(owner)):
    try:
        rid = UUID(rule_id)
    except ValueError:
        raise HTTPException(400, "Invalid alert rule ID")
    values = _validate_alert_rule(body)
    tenant_id = UUID(user["tenant_id"])
    session = request.app.state.cassandra_session
    _validate_member_ids(session, tenant_id, values["notification_user_ids"], "notification_user_ids")
    _validate_member_ids(session, tenant_id, values["escalation_user_ids"], "escalation_user_ids")
    if not session.execute(
        "SELECT rule_id FROM analytics_alert_rules_by_tenant WHERE tenant_id=%s AND rule_id=%s",
        (tenant_id, rid),
    ).one():
        raise HTTPException(404, "Alert rule not found")
    if values["alert_type"] == "metric_anomaly":
        existing_rules = list(session.execute(
            "SELECT rule_id,alert_type FROM analytics_alert_rules_by_tenant WHERE tenant_id=%s LIMIT %s",
            (tenant_id, MAX_RULES_PER_TENANT),
        ))
        anomaly_count = sum(
            1 for row in existing_rules
            if row.rule_id != rid and getattr(row, "alert_type", None) == "metric_anomaly"
        )
        if anomaly_count >= MAX_METRIC_ANOMALY_RULES_PER_TENANT:
            raise HTTPException(409, "A workspace can have at most 10 metric anomaly rules")
    now = datetime.now(timezone.utc)
    session.execute(
        "UPDATE analytics_alert_rules_by_tenant SET name=%s,alert_type=%s,config_json=%s,"
        "enabled=%s,cooldown_seconds=%s,notification_user_ids_json=%s,escalation_after_seconds=%s,"
        "escalation_user_ids_json=%s,ack_sla_seconds=%s,resolution_sla_seconds=%s,updated_at=%s WHERE tenant_id=%s AND rule_id=%s",
        (values["name"], values["alert_type"], json.dumps(values["config"], separators=(",", ":")),
         values["enabled"], values["cooldown_seconds"], json.dumps(values["notification_user_ids"]),
         values["escalation_after_seconds"], json.dumps(values["escalation_user_ids"]),
         values["ack_sla_seconds"], values["resolution_sla_seconds"], now, tenant_id, rid),
    )
    session.execute(
        "INSERT INTO analytics_alert_rule_tenants_by_shard "
        "(shard,tenant_id,updated_at) VALUES (%s,%s,%s)",
        (tenant_id.int % ALERT_SHARDS, tenant_id, now),
    )
    _write_alert_audit(session, tenant_id, _report_month(now), now, "rule_updated", rule_id=rid,
                       actor_id=UUID(user["user_id"]), status="enabled" if values["enabled"] else "paused",
                       details={"alert_type": values["alert_type"], "name": values["name"]})
    return {"rule_id": rule_id, **values, "updated_at": now.isoformat()}


@router.delete("/analytics/alert-rules/{rule_id}")
def delete_analytics_alert_rule(rule_id: str, request: Request, user=Depends(owner)):
    try:
        rid = UUID(rule_id)
    except ValueError:
        raise HTTPException(400, "Invalid alert rule ID")
    tenant_id = UUID(user["tenant_id"])
    session = request.app.state.cassandra_session
    session.execute(
        "DELETE FROM analytics_alert_rules_by_tenant WHERE tenant_id=%s AND rule_id=%s",
        (tenant_id, rid),
    )
    remaining = list(session.execute(
        "SELECT rule_id FROM analytics_alert_rules_by_tenant WHERE tenant_id=%s LIMIT %s",
        (tenant_id, 1),
    ))
    if not remaining:
        session.execute(
            "DELETE FROM analytics_alert_rule_tenants_by_shard WHERE shard=%s AND tenant_id=%s",
            (tenant_id.int % ALERT_SHARDS, tenant_id),
        )
    now = datetime.now(timezone.utc)
    _write_alert_audit(session, tenant_id, _report_month(now), now, "rule_deleted", rule_id=rid,
                       actor_id=UUID(user["user_id"]), status="deleted")
    return {"rule_id": rule_id, "deleted": True}


@router.get("/analytics/alerts")
def list_analytics_alert_events(
    request: Request,
    months: int = Query(1, ge=1, le=MAX_ALERT_HISTORY_MONTHS),
    limit: int = Query(100, ge=1, le=MAX_ALERT_HISTORY_LIMIT),
    user=Depends(owner),
):
    tenant_id = UUID(user["tenant_id"])
    session = request.app.state.cassandra_session
    current_month = _report_month(datetime.now(timezone.utc))
    items = []
    for offset in range(months):
        month = _month_offset(current_month, -offset)
        rows = session.execute(
            "SELECT event_id,rule_id,rule_name,alert_type,severity,title,body,occurred_at,"
            "observed_value,threshold_value,delivery_channels,status,acknowledged_by,acknowledged_at,"
            "ack_sla_seconds,resolution_sla_seconds,"
            "resolved_by,resolved_at,escalation_at,escalation_recipients_json,escalated_at,escalation_channels "
            "FROM analytics_alert_events_by_tenant_month "
            "WHERE tenant_id=%s AND event_month=%s LIMIT %s",
            (tenant_id, month, limit),
        )
        for row in rows:
            items.append({
                "event_id": str(row.event_id),
                "rule_id": str(row.rule_id),
                "rule_name": row.rule_name,
                "alert_type": row.alert_type,
                "severity": row.severity,
                "title": row.title,
                "body": row.body,
                "occurred_at": row.occurred_at.isoformat() if row.occurred_at else None,
                "observed_value": getattr(row, "observed_value", None),
                "threshold_value": getattr(row, "threshold_value", None),
                "delivery_channels": getattr(row, "delivery_channels", "in_app"),
                "status": getattr(row, "status", None) or "open",
                "ack_sla_seconds": getattr(row, "ack_sla_seconds", None),
                "resolution_sla_seconds": getattr(row, "resolution_sla_seconds", None),
                "acknowledged_by": str(row.acknowledged_by) if getattr(row, "acknowledged_by", None) else None,
                "acknowledged_at": row.acknowledged_at.isoformat() if getattr(row, "acknowledged_at", None) else None,
                "resolved_by": str(row.resolved_by) if getattr(row, "resolved_by", None) else None,
                "resolved_at": row.resolved_at.isoformat() if getattr(row, "resolved_at", None) else None,
                "escalation_at": row.escalation_at.isoformat() if getattr(row, "escalation_at", None) else None,
                "escalated_at": row.escalated_at.isoformat() if getattr(row, "escalated_at", None) else None,
                "escalation_channels": getattr(row, "escalation_channels", None),
            })
    items.sort(key=lambda item: item["occurred_at"] or "", reverse=True)
    return {"items": items[:limit], "months": months, "limit": limit}


def _write_alert_audit(
    session, tenant_id, event_month, occurred_at, action,
    event_id=None, rule_id=None, actor_id=None, status=None, details=None,
):
    """Write both the per-event timeline and tenant-month audit feed."""
    audit_id = uuid4()
    details_json = json.dumps(details or {}, separators=(",", ":"))
    session.execute(
        "INSERT INTO analytics_alert_audit_by_tenant_event "
        "(tenant_id,event_id,occurred_at,audit_id,rule_id,action,actor_id,status,details_json) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (tenant_id, event_id or UUID(int=0), occurred_at, audit_id, rule_id,
         action, actor_id, status, details_json),
    )
    session.execute(
        "INSERT INTO analytics_alert_audit_by_tenant_month "
        "(tenant_id,event_month,occurred_at,audit_id,event_id,rule_id,action,actor_id,status,details_json) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (tenant_id, event_month, occurred_at, audit_id, event_id, rule_id,
         action, actor_id, status, details_json),
    )
    return audit_id


def _audit_dict(row):
    try:
        details = json.loads(getattr(row, "details_json", None) or "{}")
    except (TypeError, ValueError):
        details = {}
    return {
        "audit_id": str(row.audit_id),
        "event_id": str(row.event_id) if getattr(row, "event_id", None) else None,
        "rule_id": str(row.rule_id) if getattr(row, "rule_id", None) else None,
        "action": row.action,
        "actor_id": str(row.actor_id) if getattr(row, "actor_id", None) else None,
        "status": getattr(row, "status", None),
        "occurred_at": row.occurred_at.isoformat() if getattr(row, "occurred_at", None) else None,
        "details": details,
    }


def _percentile(values, fraction):
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int((len(ordered) - 1) * fraction + 0.999999)))
    return round(ordered[index], 1)


def _sla_summary(events, target_field, completion_field, now):
    met = breached = pending = not_configured = completed = 0
    durations = []
    for event in events:
        target = event.get(target_field)
        if not isinstance(target, int) or target <= 0:
            not_configured += 1
            continue
        created = event.get("_occurred_at")
        completed_at = event.get(completion_field)
        if completed_at and created:
            elapsed = max(0.0, (completed_at - created).total_seconds())
            completed += 1
            durations.append(elapsed)
            if elapsed <= target:
                met += 1
            else:
                breached += 1
        elif completion_field == "acknowledged_at" and event.get("resolved_at") is not None:
            # A directly resolved alert that was never acknowledged missed its
            # acknowledgement commitment even when it was closed quickly.
            breached += 1
        elif created and (now - created).total_seconds() > target:
            breached += 1
        else:
            pending += 1
    eligible = met + breached
    return {
        "targeted_alerts": len(events) - not_configured,
        "met": met,
        "breached": breached,
        "pending": pending,
        "not_configured": not_configured,
        "completed": completed,
        "compliance_percent": round((met / eligible) * 100, 1) if eligible else None,
        "average_seconds": round(sum(durations) / len(durations), 1) if durations else None,
        "p50_seconds": _percentile(durations, 0.50),
        "p90_seconds": _percentile(durations, 0.90),
    }


def _load_alert_events_for_analytics(session, tenant_id, days, now, per_month_limit=MAX_ALERT_HISTORY_LIMIT):
    start = now - timedelta(days=days)
    current_month = _report_month(now)
    months = []
    month = current_month
    while month >= _report_month(start):
        months.append(month)
        month = _month_offset(month, -1)
    events = []
    scan_truncated = False
    columns = (
        "event_id,rule_id,rule_name,alert_type,severity,title,body,occurred_at,status,"
        "acknowledged_at,resolved_at,escalation_at,escalated_at,ack_sla_seconds,resolution_sla_seconds"
    )
    for event_month in months:
        rows = list(session.execute(
            f"SELECT {columns} FROM analytics_alert_events_by_tenant_month "
            "WHERE tenant_id=%s AND event_month=%s LIMIT %s",
            (tenant_id, event_month, per_month_limit),
        ))
        if len(rows) >= per_month_limit:
            scan_truncated = True
        for row in rows:
            created = getattr(row, "occurred_at", None)
            if created is None:
                continue
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            if created < start or created > now:
                continue
            def as_utc(value):
                if value is None:
                    return None
                return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)

            events.append({
                "event_id": str(row.event_id),
                "rule_id": str(row.rule_id),
                "rule_name": row.rule_name,
                "alert_type": row.alert_type,
                "severity": row.severity,
                "status": getattr(row, "status", None) or "open",
                "_occurred_at": created,
                "acknowledged_at": as_utc(getattr(row, "acknowledged_at", None)),
                "resolved_at": as_utc(getattr(row, "resolved_at", None)),
                "escalation_at": as_utc(getattr(row, "escalation_at", None)),
                "escalated_at": as_utc(getattr(row, "escalated_at", None)),
                "ack_sla_seconds": getattr(row, "ack_sla_seconds", None),
                "resolution_sla_seconds": getattr(row, "resolution_sla_seconds", None),
            })
    return events, scan_truncated



def load_alert_events_for_period(session, tenant_id, start_date, end_date, per_month_limit=MAX_ALERT_HISTORY_LIMIT):
    """Load a bounded alert cohort for an explicit inclusive UTC date range."""
    start = datetime.combine(start_date, datetime.min.time(), tzinfo=timezone.utc)
    end_exclusive = datetime.combine(end_date + timedelta(days=1), datetime.min.time(), tzinfo=timezone.utc)
    month = _report_month(start)
    last_month = _report_month(end_exclusive - timedelta(microseconds=1))
    months = []
    while month <= last_month:
        months.append(month)
        month = _month_offset(month, 1)

    columns = (
        "event_id,rule_id,rule_name,alert_type,severity,title,occurred_at,status,"
        "acknowledged_at,resolved_at,escalation_at,escalated_at,escalation_channels,"
        "delivery_channels,ack_sla_seconds,resolution_sla_seconds"
    )
    events = []
    scan_truncated = False
    for event_month in months:
        rows = list(session.execute(
            f"SELECT {columns} FROM analytics_alert_events_by_tenant_month "
            "WHERE tenant_id=%s AND event_month=%s LIMIT %s",
            (tenant_id, event_month, per_month_limit),
        ))
        if len(rows) >= per_month_limit:
            scan_truncated = True
        for row in rows:
            created = getattr(row, "occurred_at", None)
            if created is None:
                continue
            created = created.replace(tzinfo=timezone.utc) if created.tzinfo is None else created.astimezone(timezone.utc)
            if created < start or created >= end_exclusive:
                continue

            def as_utc(value):
                if value is None:
                    return None
                return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)

            events.append({
                "event_id": str(row.event_id),
                "rule_id": str(row.rule_id),
                "rule_name": row.rule_name,
                "alert_type": row.alert_type,
                "severity": row.severity,
                "title": getattr(row, "title", "") or "",
                "status": getattr(row, "status", None) or "open",
                "_occurred_at": created,
                "acknowledged_at": as_utc(getattr(row, "acknowledged_at", None)),
                "resolved_at": as_utc(getattr(row, "resolved_at", None)),
                "escalation_at": as_utc(getattr(row, "escalation_at", None)),
                "escalated_at": as_utc(getattr(row, "escalated_at", None)),
                "delivery_channels": getattr(row, "delivery_channels", "in_app"),
                "escalation_channels": getattr(row, "escalation_channels", None),
                "ack_sla_seconds": getattr(row, "ack_sla_seconds", None),
                "resolution_sla_seconds": getattr(row, "resolution_sla_seconds", None),
            })
    events.sort(key=lambda item: item["_occurred_at"])
    return events, scan_truncated

def build_alert_analytics(events, now, days, scan_truncated=False):
    status_counts = {"open": 0, "acknowledged": 0, "resolved": 0}
    type_counts = {}
    daily = {}
    scheduled = escalated = cancelled = pending_escalations = overdue_escalations = 0
    escalation_durations = []
    for event in events:
        status = event["status"] if event["status"] in status_counts else "open"
        status_counts[status] += 1
        alert_type = event["alert_type"]
        type_counts[alert_type] = type_counts.get(alert_type, 0) + 1
        created = event["_occurred_at"]
        day = created.date().isoformat()
        bucket = daily.setdefault(day, {"date": day, "total": 0, "acknowledged": 0, "resolved": 0, "escalated": 0})
        bucket["total"] += 1
        if event.get("acknowledged_at"):
            bucket["acknowledged"] += 1
        if event.get("resolved_at"):
            bucket["resolved"] += 1
        if event.get("escalated_at"):
            bucket["escalated"] += 1

        due_at, sent_at = event.get("escalation_at"), event.get("escalated_at")
        if due_at:
            scheduled += 1
            if sent_at:
                escalated += 1
                delay = max(0.0, (sent_at - due_at).total_seconds())
                escalation_durations.append(delay)
            elif status != "open":
                cancelled += 1
            elif due_at <= now:
                overdue_escalations += 1
            else:
                pending_escalations += 1

    ack = _sla_summary(events, "ack_sla_seconds", "acknowledged_at", now)
    resolution = _sla_summary(events, "resolution_sla_seconds", "resolved_at", now)
    return {
        "generated_at": now.isoformat(),
        "days": days,
        "total_alerts": len(events),
        "scan_truncated": scan_truncated,
        "status_counts": status_counts,
        "type_counts": type_counts,
        "acknowledgement_sla": ack,
        "resolution_sla": resolution,
        "escalation": {
            "scheduled": scheduled,
            "sent": escalated,
            "cancelled_before_send": cancelled,
            "pending": pending_escalations,
            "overdue_pending": overdue_escalations,
            "average_dispatch_delay_seconds": round(sum(escalation_durations) / len(escalation_durations), 1) if escalation_durations else None,
            "p50_dispatch_delay_seconds": _percentile(escalation_durations, 0.50),
            "p90_dispatch_delay_seconds": _percentile(escalation_durations, 0.90),
            "dispatch_on_time_percent": round(
                sum(1 for value in escalation_durations if value <= 60) / len(escalation_durations) * 100, 1
            ) if escalation_durations else None,
        },
        "daily": [daily[key] for key in sorted(daily)],
        "note": "SLA compliance excludes alerts still within their target window. Open alerts past their target count as breached. Metrics use the bounded monthly event sample.",
    }


@router.get("/analytics/alert-analytics")
def get_analytics_alert_metrics(
    request: Request,
    days: int = Query(30, ge=7, le=MAX_ALERT_ANALYTICS_DAYS),
    user=Depends(owner),
):
    now = datetime.now(timezone.utc)
    session = request.app.state.cassandra_session
    events, scan_truncated = _load_alert_events_for_analytics(
        session, UUID(user["tenant_id"]), days, now
    )
    return build_alert_analytics(events, now, days, scan_truncated)


@router.get("/analytics/alert-audit")
def list_analytics_alert_audit(
    request: Request,
    months: int = Query(1, ge=1, le=MAX_ALERT_HISTORY_MONTHS),
    limit: int = Query(100, ge=1, le=MAX_ALERT_HISTORY_LIMIT),
    user=Depends(owner),
):
    tenant_id = UUID(user["tenant_id"])
    current_month = _report_month(datetime.now(timezone.utc))
    items = []
    for offset in range(months):
        event_month = _month_offset(current_month, -offset)
        rows = request.app.state.cassandra_session.execute(
            "SELECT audit_id,event_id,rule_id,action,actor_id,status,occurred_at,details_json "
            "FROM analytics_alert_audit_by_tenant_month "
            "WHERE tenant_id=%s AND event_month=%s LIMIT %s",
            (tenant_id, event_month, limit),
        )
        items.extend(_audit_dict(row) for row in rows)
    items.sort(key=lambda item: item["occurred_at"] or "", reverse=True)
    return {"items": items[:limit], "months": months, "limit": limit}


@router.get("/analytics/alerts/{event_id}/audit")
def get_analytics_alert_event_audit(event_id: str, request: Request, user=Depends(owner)):
    try:
        event_uuid = UUID(event_id)
    except ValueError:
        raise HTTPException(400, "Invalid alert event ID")
    tenant_id = UUID(user["tenant_id"])
    lookup = request.app.state.cassandra_session.execute(
        "SELECT event_month,occurred_at FROM analytics_alert_event_lookup_by_tenant "
        "WHERE tenant_id=%s AND event_id=%s",
        (tenant_id, event_uuid),
    ).one()
    if not lookup:
        raise HTTPException(404, "Alert event not found")
    rows = request.app.state.cassandra_session.execute(
        "SELECT audit_id,event_id,rule_id,action,actor_id,status,occurred_at,details_json "
        "FROM analytics_alert_audit_by_tenant_event WHERE tenant_id=%s AND event_id=%s LIMIT %s",
        (tenant_id, event_uuid, MAX_ALERT_HISTORY_LIMIT),
    )
    items = [_audit_dict(row) for row in rows]
    items.sort(key=lambda item: item["occurred_at"] or "")
    return {"event_id": event_id, "items": items, "limit": MAX_ALERT_HISTORY_LIMIT}


def _find_alert_event(session, tenant_id, event_id):
    lookup = session.execute(
        "SELECT event_month,occurred_at FROM analytics_alert_event_lookup_by_tenant "
        "WHERE tenant_id=%s AND event_id=%s", (tenant_id, event_id),
    ).one()
    if not lookup:
        return None, None
    event = session.execute(
        "SELECT event_id,rule_id,rule_name,alert_type,severity,title,body,occurred_at,status,"
        "acknowledged_by,acknowledged_at,resolved_by,resolved_at,escalation_at,"
        "ack_sla_seconds,resolution_sla_seconds "
        "FROM analytics_alert_events_by_tenant_month "
        "WHERE tenant_id=%s AND event_month=%s AND occurred_at=%s AND event_id=%s",
        (tenant_id, lookup.event_month, lookup.occurred_at, event_id),
    ).one()
    return event, lookup


def _change_alert_status(event_id, request, user, new_status):
    try:
        event_uuid = UUID(event_id)
    except ValueError:
        raise HTTPException(400, "Invalid alert event ID")
    tenant_id, actor_id = UUID(user["tenant_id"]), UUID(user["user_id"])
    session = request.app.state.cassandra_session
    event, lookup = _find_alert_event(session, tenant_id, event_uuid)
    if not event:
        raise HTTPException(404, "Alert event not found")
    status = str(getattr(event, "status", None) or "open")
    if new_status == "acknowledged":
        if status == "resolved":
            raise HTTPException(409, "A resolved alert cannot be acknowledged")
        if status == "acknowledged":
            return {"event_id": event_id, "status": status, "changed": False}
    elif status == "resolved":
        return {"event_id": event_id, "status": status, "changed": False}

    now = datetime.now(timezone.utc)
    if new_status == "acknowledged":
        session.execute(
            "UPDATE analytics_alert_events_by_tenant_month SET status=%s,acknowledged_by=%s,"
            "acknowledged_at=%s WHERE tenant_id=%s AND event_month=%s "
            "AND occurred_at=%s AND event_id=%s",
            (new_status, actor_id, now, tenant_id, lookup.event_month, lookup.occurred_at, event_uuid),
        )
    else:
        session.execute(
            "UPDATE analytics_alert_events_by_tenant_month SET status=%s,resolved_by=%s,"
            "resolved_at=%s WHERE tenant_id=%s AND event_month=%s "
            "AND occurred_at=%s AND event_id=%s",
            (new_status, actor_id, now, tenant_id, lookup.event_month, lookup.occurred_at, event_uuid),
        )
    _write_alert_audit(session, tenant_id, lookup.event_month, now, new_status,
                       event_id=event_uuid, rule_id=getattr(event, "rule_id", None),
                       actor_id=actor_id, status=new_status)
    escalation_at = getattr(event, "escalation_at", None)
    if escalation_at is not None:
        session.execute(
            "DELETE FROM analytics_alert_escalations_by_shard "
            "WHERE shard=%s AND escalation_at=%s AND event_id=%s",
            (tenant_id.int % ALERT_SHARDS, escalation_at, event_uuid),
        )
    return {"event_id": event_id, "status": new_status, "changed": True, "updated_at": now.isoformat()}


@router.post("/analytics/alerts/{event_id}/acknowledge")
def acknowledge_analytics_alert(event_id: str, request: Request, user=Depends(owner)):
    return _change_alert_status(event_id, request, user, "acknowledged")


@router.post("/analytics/alerts/{event_id}/resolve")
def resolve_analytics_alert(event_id: str, request: Request, user=Depends(owner)):
    return _change_alert_status(event_id, request, user, "resolved")


def _rule_rows(session, tenant_id, alert_type=None):
    rows = session.execute(
        "SELECT rule_id,name,alert_type,config_json,enabled,cooldown_seconds,"
        "notification_user_ids_json,escalation_after_seconds,escalation_user_ids_json,ack_sla_seconds,resolution_sla_seconds "
        "FROM analytics_alert_rules_by_tenant WHERE tenant_id=%s LIMIT %s",
        (tenant_id, MAX_RULES_PER_TENANT),
    )
    result = []
    for row in rows:
        if not row.enabled:
            continue
        if alert_type and row.alert_type != alert_type:
            continue
        try:
            config = json.loads(row.config_json or "{}")
        except (TypeError, ValueError):
            continue
        result.append({
            "rule_id": row.rule_id,
            "name": row.name,
            "alert_type": row.alert_type,
            "config": config,
            "cooldown_seconds": int(row.cooldown_seconds or DEFAULT_COOLDOWN_SECONDS),
            "notification_user_ids": _json_user_ids(getattr(row, "notification_user_ids_json", None)),
            "escalation_after_seconds": getattr(row, "escalation_after_seconds", None),
            "escalation_user_ids": _json_user_ids(getattr(row, "escalation_user_ids_json", None)),
        "ack_sla_seconds": int(getattr(row, "ack_sla_seconds", None) or DEFAULT_ACK_SLA_SECONDS),
        "resolution_sla_seconds": int(getattr(row, "resolution_sla_seconds", None) or DEFAULT_RESOLUTION_SLA_SECONDS),
        })
    return result


def _notify_owners(session, tenant_id, title, body, now, recipient_ids=None):
    rows = session.execute(
        "SELECT user_id,email,display_name,role,status FROM users_by_tenant WHERE tenant_id=%s",
        (tenant_id,),
    )
    active_rows = [row for row in rows if getattr(row, "user_id", None)
                   and str(getattr(row, "status", "active")).casefold() == "active"]
    if recipient_ids:
        selected_ids = {str(value) for value in recipient_ids}
        recipients = [row for row in active_rows if str(row.user_id) in selected_ids]
    else:
        recipients = [row for row in active_rows if str(getattr(row, "role", "")).casefold() == "owner"]
    notification_ids = []
    emails = []
    for recipient in recipients:
        user_id = getattr(recipient, "user_id", None)
        if not user_id:
            continue
        notification_id = uuid4()
        session.execute(
            "INSERT INTO notifications_by_tenant "
            "(tenant_id,user_id,created_at,notification_id,title,body,read_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s)",
            (tenant_id, user_id, now, notification_id, title[:160], body[:2000], None),
        )
        session.execute(
            "INSERT INTO notifications_by_id "
            "(tenant_id,user_id,notification_id,created_at,title,body,read_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s)",
            (tenant_id, user_id, notification_id, now, title[:160], body[:2000], None),
        )
        notification_ids.append(notification_id)
        email = getattr(recipient, "email", None)
        if email:
            emails.append(str(email))

    email_sent = False
    if emails and os.getenv("SMTP_HOST") and os.getenv("VYTRON_ANALYTICS_ALERT_EMAIL", "true").lower() == "true":
        try:
            message = EmailMessage()
            message["Subject"] = title[:160]
            message["From"] = os.getenv("SMTP_FROM", "no-reply@localhost")
            message["To"] = "undisclosed-recipients:;"
            message["Bcc"] = ", ".join(dict.fromkeys(emails))
            message.set_content(body[:2000])
            with smtplib.SMTP(
                os.getenv("SMTP_HOST"), int(os.getenv("SMTP_PORT", "587")), timeout=15
            ) as smtp:
                if os.getenv("SMTP_STARTTLS", "true").lower() == "true":
                    smtp.starttls()
                if os.getenv("SMTP_USERNAME"):
                    smtp.login(os.getenv("SMTP_USERNAME"), os.getenv("SMTP_PASSWORD", ""))
                smtp.send_message(message)
            email_sent = True
        except Exception:
            log.exception("Analytics alert email delivery failed; in-app notifications were saved")
    return "in_app,email" if email_sent else "in_app"


def _emit_alert(
    session, tenant_id, rule, fingerprint, title, body, now=None,
    severity="warning", observed_value=None, threshold_value=None,
):
    now = now or datetime.now(timezone.utc)
    tenant_id = tenant_id if isinstance(tenant_id, UUID) else UUID(str(tenant_id))
    rule_id = rule["rule_id"]
    fingerprint = str(fingerprint)[:160]
    previous = session.execute(
        "SELECT last_triggered_at FROM analytics_alert_dedup_by_tenant_rule "
        "WHERE tenant_id=%s AND rule_id=%s AND fingerprint=%s",
        (tenant_id, rule_id, fingerprint),
    ).one()
    previous_at = getattr(previous, "last_triggered_at", None) if previous else None
    if previous_at is not None:
        if fingerprint.startswith("metric:"):
            return None
        if previous_at.tzinfo is None:
            previous_at = previous_at.replace(tzinfo=timezone.utc)
        if (now - previous_at).total_seconds() < rule["cooldown_seconds"]:
            return None

    event_id = uuid4()
    channels = _notify_owners(session, tenant_id, title, body, now, rule.get("notification_user_ids") or None)
    escalation_after = rule.get("escalation_after_seconds")
    escalation_at = now + timedelta(seconds=int(escalation_after)) if escalation_after else None
    escalation_user_ids = rule.get("escalation_user_ids") or []
    ack_sla_seconds = int(rule.get("ack_sla_seconds") or DEFAULT_ACK_SLA_SECONDS)
    resolution_sla_seconds = int(rule.get("resolution_sla_seconds") or DEFAULT_RESOLUTION_SLA_SECONDS)
    event_month = _report_month(now)
    session.execute(
        "INSERT INTO analytics_alert_events_by_tenant_month "
        "(tenant_id,event_month,occurred_at,event_id,rule_id,rule_name,alert_type,severity,"
        "title,body,fingerprint,observed_value,threshold_value,delivery_channels,status,acknowledged_by,"
        "acknowledged_at,resolved_by,resolved_at,escalation_at,escalation_recipients_json,escalated_at,escalation_channels,"
        "ack_sla_seconds,resolution_sla_seconds) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (tenant_id, event_month, now, event_id, rule_id, rule["name"],
         rule["alert_type"], severity, title[:160], body[:2000], fingerprint,
         str(observed_value) if observed_value is not None else None,
         str(threshold_value) if threshold_value is not None else None, channels,
         "open", None, None, None, None, escalation_at, json.dumps(escalation_user_ids), None, None,
          ack_sla_seconds, resolution_sla_seconds),
    )
    session.execute(
        "INSERT INTO analytics_alert_event_lookup_by_tenant (tenant_id,event_id,event_month,occurred_at) "
        "VALUES (%s,%s,%s,%s)", (tenant_id, event_id, event_month, now),
    )
    _write_alert_audit(session, tenant_id, event_month, now, "alert_created", event_id=event_id,
                       rule_id=rule_id, status="open",
                       details={"alert_type": rule["alert_type"], "severity": severity,
                                "ack_sla_seconds": ack_sla_seconds,
                                "resolution_sla_seconds": resolution_sla_seconds,
                                "escalation_scheduled": escalation_at is not None})
    if escalation_at is not None:
        session.execute(
            "INSERT INTO analytics_alert_escalations_by_shard "
            "(shard,escalation_at,event_id,tenant_id,event_month,occurred_at) VALUES (%s,%s,%s,%s,%s,%s)",
            (tenant_id.int % ALERT_SHARDS, escalation_at, event_id, tenant_id, event_month, now),
        )
    session.execute(
        "INSERT INTO analytics_alert_dedup_by_tenant_rule "
        "(tenant_id,rule_id,fingerprint,last_triggered_at) VALUES (%s,%s,%s,%s)",
        (tenant_id, rule_id, fingerprint, now),
    )
    return event_id


def alert_delivery_failure(session, tenant_id, report_id, run_id, report_name, error_code, now=None):
    """Notify owners when a scheduled delivery attempt fails."""
    now = now or datetime.now(timezone.utc)
    for rule in _rule_rows(session, tenant_id, "delivery_failure"):
        title = "Scheduled report delivery failed"
        body = (
            f"{report_name or 'Scheduled report'} could not be delivered. "
            f"Failure category: {error_code or 'delivery_error'}. "
            f"Report reference: {str(report_id)[:8]}; attempt reference: {str(run_id)[:8]}."
        )
        try:
            _emit_alert(
                session, tenant_id, rule, f"delivery:{report_id}", title, body,
                now=now, severity="critical",
            )
        except Exception:
            log.exception("Could not persist report delivery alert for tenant %s", tenant_id)


def alert_queue_delay(session, tenant_id, lag_seconds, now=None):
    """Notify owners when an overdue report due row exceeds the rule threshold."""
    now = now or datetime.now(timezone.utc)
    for rule in _rule_rows(session, tenant_id, "queue_delay"):
        threshold = int(rule["config"].get("threshold_seconds", 300))
        if lag_seconds < threshold:
            continue
        title = "Scheduled report queue is delayed"
        body = (
            f"The oldest observed due report is {lag_seconds} seconds overdue, "
            f"exceeding the configured threshold of {threshold} seconds."
        )
        try:
            _emit_alert(
                session, tenant_id, rule, "queue-delay", title, body,
                now=now, severity="warning", observed_value=lag_seconds,
                threshold_value=threshold,
            )
        except Exception:
            log.exception("Could not persist report queue delay alert for tenant %s", tenant_id)


def _metric_count(session, tenant_id, metric_day, metric):
    row = session.execute(
        "SELECT COUNT(*) AS total FROM analytics_events_by_tenant_day "
        "WHERE tenant_id=%s AND metric_day=%s AND metric=%s",
        (tenant_id, metric_day, metric),
    ).one()
    return int(getattr(row, "total", 0) or 0) if row else 0


def evaluate_metric_anomaly_rules(session, tenant_id, now=None):
    """Compare yesterday's metric count with a rolling, completed-day baseline once daily."""
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(timezone.utc).date()
    observed_day = today - timedelta(days=1)
    rules = _rule_rows(session, tenant_id, "metric_anomaly")
    if not rules:
        return 0
    marker = session.execute(
        "SELECT evaluated_at FROM analytics_alert_anomaly_evaluations_by_tenant_day "
        "WHERE tenant_id=%s AND evaluation_day=%s",
        (tenant_id, today),
    ).one()
    if marker:
        return 0
    triggered = 0
    evaluation_failed = False
    for rule in rules:
        config = rule["config"]
        metric = config.get("metric")
        if metric not in METRICS:
            continue
        baseline_days = int(config.get("baseline_days", 7))
        samples = [
            _metric_count(session, tenant_id, observed_day - timedelta(days=offset), metric)
            for offset in range(1, baseline_days + 1)
        ]
        baseline = sum(samples) / max(1, len(samples))
        if baseline < int(config.get("minimum_baseline", 5)):
            continue
        observed = _metric_count(session, tenant_id, observed_day, metric)
        delta_percent = ((observed - baseline) / baseline) * 100.0
        threshold = float(config.get("threshold_percent", 50))
        direction = config.get("direction", "any")
        qualifies = abs(delta_percent) >= threshold
        qualifies = qualifies and (
            direction == "any"
            or (direction == "increase" and delta_percent > 0)
            or (direction == "decrease" and delta_percent < 0)
        )
        if not qualifies:
            continue
        title = f"Unusual change in {METRICS[metric].lower()}"
        body = (
            f"{METRICS[metric]} recorded {observed} events on {observed_day.isoformat()}, "
            f"compared with a {baseline_days}-day baseline average of {baseline:.1f} "
            f"({delta_percent:+.1f}%). The configured threshold is {threshold:.1f}%."
        )
        try:
            event_id = _emit_alert(
                session, tenant_id, rule, f"metric:{metric}:{observed_day.isoformat()}",
                title, body, now=now, severity="warning",
                observed_value=observed,
                threshold_value=round(
                    baseline * (1 + threshold / 100 if delta_percent > 0 else 1 - threshold / 100), 2
                ),
            )
            if event_id:
                triggered += 1
        except Exception:
            evaluation_failed = True
            log.exception("Could not persist metric anomaly alert for tenant %s", tenant_id)
    if evaluation_failed:
        return triggered
    session.execute(
        "INSERT INTO analytics_alert_anomaly_evaluations_by_tenant_day "
        "(tenant_id,evaluation_day,evaluated_at) VALUES (%s,%s,%s)",
        (tenant_id, today, now),
    )
    return triggered


def process_due_alert_escalations_once(session, now=None, limit=100):
    """Dispatch one escalation for each due alert that is still open."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    processed = 0
    for shard in range(ALERT_SHARDS):
        rows = list(session.execute(
            "SELECT shard,escalation_at,event_id,tenant_id,event_month,occurred_at "
            "FROM analytics_alert_escalations_by_shard "
            "WHERE shard=%s AND escalation_at <= %s LIMIT %s",
            (shard, now, limit),
        ))
        for due in rows:
            try:
                event = session.execute(
                    "SELECT rule_id,status,title,body,rule_name,escalation_recipients_json,escalated_at,escalation_at "
                    "FROM analytics_alert_events_by_tenant_month "
                    "WHERE tenant_id=%s AND event_month=%s AND occurred_at=%s AND event_id=%s",
                    (due.tenant_id, due.event_month, due.occurred_at, due.event_id),
                ).one()
                if not event or (getattr(event, "status", None) or "open") != "open" or getattr(event, "escalated_at", None):
                    session.execute(
                        "DELETE FROM analytics_alert_escalations_by_shard WHERE shard=%s AND escalation_at=%s AND event_id=%s",
                        (shard, due.escalation_at, due.event_id),
                    )
                    continue
                recipients = _json_user_ids(getattr(event, "escalation_recipients_json", None))
                title = "Escalation: " + str(getattr(event, "title", "Analytics alert"))[:140]
                delay = max(0, int((now - due.escalation_at).total_seconds()))
                body = f"{getattr(event, 'body', '')} This alert is still open; escalation dispatch was {delay} seconds after its scheduled deadline."
                channels = _notify_owners(session, due.tenant_id, title, body, now, recipients or None)
                session.execute(
                    "UPDATE analytics_alert_events_by_tenant_month SET escalated_at=%s,escalation_channels=%s "
                    "WHERE tenant_id=%s AND event_month=%s AND occurred_at=%s AND event_id=%s",
                    (now, channels, due.tenant_id, due.event_month, due.occurred_at, due.event_id),
                )
                _write_alert_audit(
                    session, due.tenant_id, due.event_month, now, "escalated",
                    event_id=due.event_id, rule_id=getattr(event, "rule_id", None), status="open",
                    details={"scheduled_at": due.escalation_at.isoformat(),
                             "dispatch_delay_seconds": delay, "delivery_channels": channels},
                )
                session.execute(
                    "DELETE FROM analytics_alert_escalations_by_shard WHERE shard=%s AND escalation_at=%s AND event_id=%s",
                    (shard, due.escalation_at, due.event_id),
                )
                processed += 1
            except Exception:
                log.exception("Analytics alert escalation failed for event %s", getattr(due, "event_id", "unknown"))
    return processed


def evaluate_metric_anomaly_alerts_once(session, now=None, tenant_limit=25):
    """Discover only tenants that have saved alert rules, using sharded index partitions."""
    tenants = 0
    evaluated = 0
    for shard in range(ALERT_SHARDS):
        rows = session.execute(
            "SELECT tenant_id FROM analytics_alert_rule_tenants_by_shard "
            "WHERE shard=%s LIMIT %s",
            (shard, tenant_limit),
        )
        for row in rows:
            tenant_id = getattr(row, "tenant_id", None)
            if not tenant_id:
                continue
            tenants += 1
            evaluate_metric_anomaly_rules(session, tenant_id, now=now)
            evaluated += 1
    return {"tenants": tenants, "evaluated": evaluated}
