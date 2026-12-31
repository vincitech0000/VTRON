import csv
import hashlib
import io
import json
import os
import secrets
from pathlib import Path
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from uuid import UUID, uuid4
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, StreamingResponse, Response
from .auth import current_user, owner

router = APIRouter()
METRICS = {
    "contacts_created": "Contacts created",
    "deals_created": "Deals created",
    "tasks_created": "Tasks created",
    "conversations_created": "Conversations created",
    "inbound_messages": "Inbound messages",
    "outbound_messages": "Outbound message records",
    "campaigns_created": "Campaigns created",
    "campaigns_scheduled": "Campaigns scheduled",
}

CAMPAIGN_CHANNELS = ("whatsapp", "telegram", "email", "sms")
CAMPAIGN_OUTCOMES = ("queued", "sent", "delivered", "failed", "suppressed")
MAX_CAMPAIGN_ANALYTICS_ROWS = 10000


def _empty_outcomes():
    return {outcome: 0 for outcome in CAMPAIGN_OUTCOMES}


def _performance_summary(counts):
    completed = counts["delivered"] + counts["failed"] + counts["suppressed"]
    return {
        **counts,
        "completed": completed,
        "delivered_rate": round(counts["delivered"] / completed, 4) if completed else 0.0,
    }


@router.get("/analytics/overview")
def analytics_overview(
    request: Request,
    days: int = Query(7, ge=1, le=30),
    user=Depends(current_user),
):
    session = request.app.state.cassandra_session
    tenant_id = UUID(user["tenant_id"])
    today = datetime.now(timezone.utc).date()
    series = []
    totals = {key: 0 for key in METRICS}
    for offset in reversed(range(days)):
        day = today - timedelta(days=offset)
        values = {}
        dirty = session.execute(
            "SELECT dirty_token FROM analytics_rollup_dirty_by_shard "
            "WHERE shard=%s AND tenant_id=%s AND metric_day=%s",
            (tenant_id.int % 16,tenant_id,day),
        ).one()
        rollup = None
        if not dirty:
            rollup = session.execute(
                "SELECT metrics_json,rolled_at FROM analytics_daily_rollups_by_tenant_day "
                "WHERE tenant_id=%s AND metric_day=%s",
                (tenant_id,day),
            ).one()
        rolled_values = {}
        if rollup:
            try:
                decoded = json.loads(rollup.metrics_json or "{}")
                if isinstance(decoded, dict):
                    rolled_values = decoded
            except (TypeError, ValueError):
                rolled_values = {}
        for metric in METRICS:
            if rollup and not dirty and metric in rolled_values:
                count = int(rolled_values[metric] or 0)
            else:
                row = session.execute(
                    "SELECT COUNT(*) AS total FROM analytics_events_by_tenant_day "
                    "WHERE tenant_id=%s AND metric_day=%s AND metric=%s",
                    (tenant_id, day, metric),
                ).one()
                count = int(getattr(row, "total", 0) or 0) if row else 0
            values[metric] = count
            totals[metric] += count
        series.append({"date": day.isoformat(), **values})
    return {
        "timezone": "UTC",
        "days": days,
        "totals": totals,
        "labels": METRICS,
        "series": series,
        "note": "Metrics include events recorded after analytics instrumentation was enabled; older history is not inferred.",
    }


@router.get("/analytics/campaign-delivery")
def campaign_delivery_analytics(
    request: Request,
    days: int = Query(7, ge=1, le=30),
    user=Depends(current_user),
):
    """Return bounded tenant-scoped delivery trends, channel rates and comparisons."""
    session = request.app.state.cassandra_session
    tenant_id = UUID(user["tenant_id"])
    today = datetime.now(timezone.utc).date()
    generated_at = datetime.now(timezone.utc)
    series_by_day = {}
    channel_counts = {channel: _empty_outcomes() for channel in CAMPAIGN_CHANNELS}
    campaign_counts = {}
    failure_reasons = {}
    scanned_rows = 0

    for offset in reversed(range(days)):
        day = today - timedelta(days=offset)
        day_counts = _empty_outcomes()
        for channel in CAMPAIGN_CHANNELS:
            remaining = MAX_CAMPAIGN_ANALYTICS_ROWS - scanned_rows
            rows = list(session.execute(
                "SELECT campaign_id,dispatch_id,outcome,reason_code,occurred_at "
                "FROM campaign_delivery_analytics_by_tenant_day "
                "WHERE tenant_id=%s AND metric_day=%s AND channel=%s LIMIT %s",
                (tenant_id, day, channel, remaining + 1),
            ))
            if len(rows) > remaining:
                raise HTTPException(
                    413,
                    "Campaign analytics exceed the 10,000-event scan budget; narrow the date range",
                )
            scanned_rows += len(rows)
            for event in rows:
                outcome = str(getattr(event, "outcome", "") or "").casefold()
                if outcome not in CAMPAIGN_OUTCOMES:
                    continue
                day_counts[outcome] += 1
                channel_counts[channel][outcome] += 1
                campaign_id_value = getattr(event, "campaign_id", None)
                if campaign_id_value:
                    campaign_key = str(campaign_id_value)
                    aggregate = campaign_counts.setdefault(
                        campaign_key,
                        {
                            "campaign_id": campaign_key,
                            "channel": channel,
                            **_empty_outcomes(),
                        },
                    )
                    aggregate[outcome] += 1
                if outcome == "failed":
                    reason_code = str(getattr(event, "reason_code", None) or "other")
                    failure_reasons[reason_code] = failure_reasons.get(reason_code, 0) + 1
        series_by_day[day.isoformat()] = {"date": day.isoformat(), **day_counts}

    total_counts = _empty_outcomes()
    for counts in channel_counts.values():
        for outcome in CAMPAIGN_OUTCOMES:
            total_counts[outcome] += counts[outcome]

    campaigns = sorted(
        campaign_counts.values(),
        key=lambda item: (
            -(item["delivered"] + item["failed"] + item["suppressed"]),
            -item["sent"],
            item["campaign_id"],
        ),
    )[:10]
    for campaign in campaigns:
        try:
            campaign_uuid = UUID(campaign["campaign_id"])
        except ValueError:
            campaign["name"] = "Unknown campaign"
            continue
        row = session.execute(
            "SELECT name,channel FROM campaigns_by_tenant "
            "WHERE tenant_id=%s AND campaign_id=%s",
            (tenant_id, campaign_uuid),
        ).one()
        campaign["name"] = row.name if row else "Campaign " + campaign["campaign_id"][:8]
        if row and row.channel:
            campaign["channel"] = row.channel
        summary = _performance_summary({
            outcome: campaign[outcome] for outcome in CAMPAIGN_OUTCOMES
        })
        campaign.update(summary)

    channels = [
        {"channel": channel, **_performance_summary(channel_counts[channel])}
        for channel in CAMPAIGN_CHANNELS
    ]
    reasons = [
        {"reason_code": reason, "count": count}
        for reason, count in sorted(
            failure_reasons.items(), key=lambda item: (-item[1], item[0])
        )
    ]
    return {
        "days": days,
        "timezone": "UTC",
        "totals": _performance_summary(total_counts),
        "series": list(series_by_day.values()),
        "channels": channels,
        "failure_reasons": reasons,
        "campaigns": campaigns,
        "scanned_events": scanned_rows,
        "generated_at": generated_at.isoformat(),
        "note": (
            "Campaign analytics count idempotent dispatch-state transitions recorded after the "
            "campaign delivery analytics migration and instrumentation were enabled. Historical "
            "dispatches are not backfilled; failure reasons are normalized categories, not raw provider text."
        ),
    }


CUSTOMER_LIFECYCLE_EVENT_TYPES = (
    "contact_created",
    "conversation_started",
    "deal_created",
    "deal_won",
    "message_received",
)
MAX_CUSTOMER_LIFECYCLE_EVENTS = 20000
MAX_CUSTOMER_LIFECYCLE_SEGMENTS = 200


def _month_start(value):
    return value.replace(day=1)


def _month_offset(value, offset):
    index = value.year * 12 + value.month - 1 + offset
    return datetime(index // 12, index % 12 + 1, 1, tzinfo=timezone.utc).date()


def _rate(numerator, denominator):
    return round(numerator / denominator, 4) if denominator else 0.0


@router.get("/analytics/customer-lifecycle")
def customer_lifecycle_analytics(
    request: Request,
    months: int = 12,
    user=Depends(current_user),
):
    """Tenant-scoped lifecycle funnel, monthly cohort retention and segment performance."""
    if months < 1 or months > 12:
        raise HTTPException(422, "months must be between 1 and 12")
    session = request.app.state.cassandra_session
    tenant_id = UUID(user["tenant_id"])
    current_month = _month_start(datetime.now(timezone.utc).date())
    first_month = _month_offset(current_month, -(months - 1))
    month_partitions = [_month_offset(first_month, offset) for offset in range(months)]

    stage_contacts = {
        event_type: set()
        for event_type in ("contact_created", "conversation_started", "deal_created", "deal_won")
    }
    cohort_sizes = {}
    cohort_activity = {}
    segment_stage_contacts = {}
    scanned_events = 0

    for event_month in month_partitions:
        for event_type in CUSTOMER_LIFECYCLE_EVENT_TYPES:
            remaining = MAX_CUSTOMER_LIFECYCLE_EVENTS - scanned_events
            rows = list(session.execute(
                "SELECT event_id,contact_id,cohort_month,segment_ids "
                "FROM customer_lifecycle_events_by_tenant_month "
                "WHERE tenant_id=%s AND event_month=%s AND event_type=%s LIMIT %s",
                (tenant_id, event_month, event_type, remaining + 1),
            ))
            if len(rows) > remaining:
                raise HTTPException(
                    413,
                    "Customer lifecycle analytics exceed the 20,000-event scan budget; narrow the month range",
                )
            scanned_events += len(rows)

            for event in rows:
                contact_id = getattr(event, "contact_id", None)
                if not contact_id:
                    continue
                if event_type in stage_contacts:
                    stage_contacts[event_type].add(contact_id)

                cohort_month = getattr(event, "cohort_month", None)
                if cohort_month and isinstance(cohort_month, datetime):
                    cohort_month = cohort_month.date()
                if cohort_month:
                    cohort_month = cohort_month.replace(day=1)
                    if first_month <= cohort_month <= current_month:
                        if event_type == "contact_created":
                            cohort_sizes.setdefault(cohort_month, set()).add(contact_id)
                        cohort_activity.setdefault((cohort_month, event_month), set()).add(contact_id)

                for segment_id in getattr(event, "segment_ids", None) or ():
                    stage = segment_stage_contacts.setdefault(
                        segment_id,
                        {
                            "members": set(),
                            **{
                                event_name: set()
                                for event_name in (
                                    "contact_created", "conversation_started",
                                    "deal_created", "deal_won",
                                )
                            },
                        },
                    )
                    stage["members"].add(contact_id)
                    if event_type in stage:
                        stage[event_type].add(contact_id)

    funnel_stages = (
        ("Contacts created", "contact_created"),
        ("Conversation started", "conversation_started"),
        ("Deal created", "deal_created"),
        ("Deal won", "deal_won"),
    )
    contacts_total = len(stage_contacts["contact_created"])
    funnel = []
    previous_count = None
    for label, event_type in funnel_stages:
        count = len(stage_contacts[event_type])
        funnel.append({
            "stage": label,
            "event_type": event_type,
            "contacts": count,
            "conversion_from_previous": _rate(count, previous_count) if previous_count is not None else None,
            "conversion_from_contacts": _rate(count, contacts_total),
        })
        previous_count = count

    retention_cohorts = []
    for cohort_month in sorted(cohort_sizes):
        cohort_contacts = cohort_sizes[cohort_month]
        cohort_size = len(cohort_contacts)
        activity = []
        for activity_month in month_partitions:
            if activity_month < cohort_month:
                continue
            active_contacts = cohort_activity.get((cohort_month, activity_month), set()) & cohort_contacts
            activity.append({
                "age_month": (
                    (activity_month.year - cohort_month.year) * 12
                    + activity_month.month - cohort_month.month
                ),
                "activity_month": activity_month.isoformat(),
                "active_contacts": len(active_contacts),
                "retention_rate": _rate(len(active_contacts), cohort_size),
            })
        retention_cohorts.append({
            "cohort_month": cohort_month.isoformat(),
            "cohort_size": cohort_size,
            "activity": activity,
        })

    segment_names = {}
    segment_rows = session.execute(
        "SELECT segment_id,name FROM segments_by_tenant WHERE tenant_id=%s LIMIT %s",
        (tenant_id, MAX_CUSTOMER_LIFECYCLE_SEGMENTS),
    )
    for row in segment_rows:
        segment_names[row.segment_id] = row.name

    segment_performance = []
    for segment_id, counts in segment_stage_contacts.items():
        members = len(counts["members"])
        conversations = len(counts["conversation_started"])
        deals = len(counts["deal_created"])
        wins = len(counts["deal_won"])
        segment_performance.append({
            "segment_id": str(segment_id),
            "name": segment_names.get(segment_id, "Deleted or renamed segment"),
            "contacts": members,
            "conversations": conversations,
            "deals": deals,
            "won_deals": wins,
            "conversation_rate": _rate(conversations, members),
            "deal_rate": _rate(deals, members),
            "win_rate": _rate(wins, deals),
        })
    segment_performance.sort(
        key=lambda item: (-item["contacts"], -item["won_deals"], item["name"].casefold())
    )

    return {
        "months": months,
        "timezone": "UTC",
        "range_start": first_month.isoformat(),
        "range_end": current_month.isoformat(),
        "funnel": funnel,
        "cohorts": retention_cohorts,
        "segments": segment_performance[:50],
        "scanned_events": scanned_events,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "note": (
            "Lifecycle events begin accumulating after the migration and instrumentation are deployed. "
            "Older conversation and deal milestones are not backfilled. Cohort retention counts a contact "
            "as active when a conversation, deal or inbound message event is recorded in that month. "
            "Segment membership is snapshotted at event time."
        ),
    }


MAX_EXPORT_DAYS = 366
DASHBOARD_WIDGETS = {
    "workspace_activity", "campaign_delivery", "customer_lifecycle"
}


def _parse_report_date(value, field_name):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        raise HTTPException(422, f"{field_name} must use YYYY-MM-DD format")


@router.get("/analytics/export/overview.csv")
def export_overview_csv(
    request: Request,
    start_date: str,
    end_date: str,
    user=Depends(current_user),
):
    """Export daily workspace metrics for a tenant-scoped, bounded date range."""
    start = _parse_report_date(start_date, "start_date")
    end = _parse_report_date(end_date, "end_date")
    if end < start:
        raise HTTPException(422, "end_date must be on or after start_date")
    if (end - start).days + 1 > MAX_EXPORT_DAYS:
        raise HTTPException(422, "CSV exports are limited to 366 days; narrow the date range")

    session = request.app.state.cassandra_session
    tenant_id = UUID(user["tenant_id"])
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["date", *METRICS.keys()])
    day = start
    while day <= end:
        values = []
        for metric in METRICS:
            row = session.execute(
                "SELECT COUNT(*) AS total FROM analytics_events_by_tenant_day "
                "WHERE tenant_id=%s AND metric_day=%s AND metric=%s",
                (tenant_id, day, metric),
            ).one()
            values.append(int(getattr(row, "total", 0) or 0) if row else 0)
        writer.writerow([day.isoformat(), *values])
        day += timedelta(days=1)

    filename = f"vytron-workspace-analytics-{start.isoformat()}-to-{end.isoformat()}.csv"
    content = output.getvalue()
    _record_report_download(
        session, tenant_id, UUID(user["user_id"]), "overview",
        start, end, filename, content.encode("utf-8"),
    )
    return StreamingResponse(
        iter([content]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


ALERT_EXPORT_FIELDS = (
    "event_id", "rule_id", "rule_name", "alert_type", "severity", "status",
    "occurred_at", "acknowledged_at", "acknowledgement_seconds",
    "ack_sla_seconds", "ack_sla_result", "resolved_at",
    "resolution_seconds", "resolution_sla_seconds", "resolution_sla_result",
    "escalation_at", "escalated_at", "escalation_delay_seconds",
    "escalation_status", "delivery_channels", "escalation_channels",
)
ALERT_AUDIT_EXPORT_FIELDS = (
    "audit_id", "event_id", "rule_id", "action", "actor_id", "status",
    "occurred_at", "details",
)


def _validate_alert_export_range(start_date, end_date):
    start = _parse_report_date(start_date, "start_date")
    end = _parse_report_date(end_date, "end_date")
    if end < start:
        raise HTTPException(422, "end_date must be on or after start_date")
    if (end - start).days + 1 > ALERT_REPORT_MAX_DAYS:
        raise HTTPException(422, "Alert exports are limited to 90 days")
    return start, end


def _alert_sla_result(event, field, now):
    created = event["_occurred_at"]
    completed = event.get(field)
    target_field = "ack_sla_seconds" if field == "acknowledged_at" else "resolution_sla_seconds"
    target = event.get(target_field)
    if not isinstance(target, int) or target <= 0:
        return "", ""
    if completed:
        elapsed = max(0, int((completed - created).total_seconds()))
        return elapsed, "met" if elapsed <= target else "breached"
    if field == "acknowledged_at" and event.get("resolved_at"):
        return "", "breached"
    return "", "breached" if (now - created).total_seconds() > target else "pending"


@router.get("/analytics/export/alerts.csv")
def export_alerts_csv(
    request: Request,
    start_date: str,
    end_date: str,
    fields: str = Query(",".join(ALERT_EXPORT_FIELDS)),
    user=Depends(owner),
):
    """Export sanitized alert event and SLA metrics to tenant-scoped CSV."""
    from .analytics_alerts import load_alert_events_for_period

    start, end = _validate_alert_export_range(start_date, end_date)
    selected = [item.strip() for item in fields.split(",") if item.strip()]
    if not selected or len(set(selected)) != len(selected) or any(item not in ALERT_EXPORT_FIELDS for item in selected):
        raise HTTPException(422, "fields must contain unique supported alert export columns")
    session = request.app.state.cassandra_session
    tenant_id, actor_id = UUID(user["tenant_id"]), UUID(user["user_id"])
    events, truncated = load_alert_events_for_period(
        session, tenant_id, start, end, ALERT_REPORT_PARTITION_LIMIT
    )
    now = datetime.now(timezone.utc)
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=selected, extrasaction="ignore")
    writer.writeheader()
    for event in events:
        ack_seconds, ack_result = _alert_sla_result(event, "acknowledged_at", now)
        resolution_seconds, resolution_result = _alert_sla_result(event, "resolved_at", now)
        due, sent = event.get("escalation_at"), event.get("escalated_at")
        if not due:
            escalation_status = "not_scheduled"
            escalation_delay = ""
        elif sent:
            escalation_status = "sent"
            escalation_delay = max(0, int((sent - due).total_seconds()))
        elif event["status"] != "open":
            escalation_status = "cancelled"
            escalation_delay = ""
        elif due <= now:
            escalation_status = "overdue"
            escalation_delay = ""
        else:
            escalation_status = "pending"
            escalation_delay = ""
        writer.writerow({
            "event_id": event["event_id"],
            "rule_id": event["rule_id"],
            "rule_name": event["rule_name"],
            "alert_type": event["alert_type"],
            "severity": event["severity"],
            "status": event["status"],
            "occurred_at": event["_occurred_at"].isoformat(),
            "acknowledged_at": event["acknowledged_at"].isoformat() if event["acknowledged_at"] else "",
            "acknowledgement_seconds": ack_seconds,
            "ack_sla_seconds": event["ack_sla_seconds"] or "",
            "ack_sla_result": ack_result,
            "resolved_at": event["resolved_at"].isoformat() if event["resolved_at"] else "",
            "resolution_seconds": resolution_seconds,
            "resolution_sla_seconds": event["resolution_sla_seconds"] or "",
            "resolution_sla_result": resolution_result,
            "escalation_at": due.isoformat() if due else "",
            "escalated_at": sent.isoformat() if sent else "",
            "escalation_delay_seconds": escalation_delay,
            "escalation_status": escalation_status,
            "delivery_channels": event["delivery_channels"],
            "escalation_channels": event["escalation_channels"] or "",
        })
    if truncated:
        output.write("# NOTE: At least one month partition reached the 200-event export cap; rows are a lower-bound sample.\n")
    content = output.getvalue()
    filename = f"vytron-alert-sla-{start.isoformat()}-to-{end.isoformat()}.csv"
    _record_report_download(session, tenant_id, actor_id, "alert_sla", start, end, filename, content.encode("utf-8"))
    return StreamingResponse(
        iter([content]), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/analytics/export/alert-audit.csv")
def export_alert_audit_csv(
    request: Request,
    start_date: str,
    end_date: str,
    user=Depends(owner),
):
    """Export privacy-safe alert/rule audit activity for a bounded UTC period."""
    start, end = _validate_alert_export_range(start_date, end_date)
    tenant_id, actor_id = UUID(user["tenant_id"]), UUID(user["user_id"])
    session = request.app.state.cassandra_session
    first_month = _report_month(datetime.combine(start, datetime.min.time(), tzinfo=timezone.utc))
    last_month = _report_month(datetime.combine(end, datetime.min.time(), tzinfo=timezone.utc))
    months = []
    month = first_month
    while month <= last_month:
        months.append(month)
        month = _month_offset(month, 1)
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=ALERT_AUDIT_EXPORT_FIELDS)
    writer.writeheader()
    truncated = False
    for event_month in months:
        rows = list(session.execute(
            "SELECT audit_id,event_id,rule_id,action,actor_id,status,occurred_at,details_json "
            "FROM analytics_alert_audit_by_tenant_month "
            "WHERE tenant_id=%s AND event_month=%s LIMIT %s",
            (tenant_id, event_month, ALERT_REPORT_PARTITION_LIMIT),
        ))
        if len(rows) >= ALERT_REPORT_PARTITION_LIMIT:
            truncated = True
        for row in rows:
            occurred_at = row.occurred_at
            if occurred_at and occurred_at.tzinfo is None:
                occurred_at = occurred_at.replace(tzinfo=timezone.utc)
            if not occurred_at or not start <= occurred_at.date() <= end:
                continue
            try:
                details = json.loads(getattr(row, "details_json", None) or "{}")
            except (TypeError, ValueError):
                details = {}
            writer.writerow({
                "audit_id": str(row.audit_id),
                "event_id": str(row.event_id) if getattr(row, "event_id", None) else "",
                "rule_id": str(row.rule_id) if getattr(row, "rule_id", None) else "",
                "action": row.action,
                "actor_id": str(row.actor_id) if getattr(row, "actor_id", None) else "",
                "status": getattr(row, "status", None) or "",
                "occurred_at": occurred_at.isoformat(),
                "details": json.dumps(details, separators=(",", ":")),
            })
    if truncated:
        output.write("# NOTE: At least one month partition reached the 200-row audit export cap; rows are a lower-bound sample.\n")
    content = output.getvalue()
    filename = f"vytron-alert-audit-{start.isoformat()}-to-{end.isoformat()}.csv"
    _record_report_download(session, tenant_id, actor_id, "alert_audit", start, end, filename, content.encode("utf-8"))
    return StreamingResponse(
        iter([content]), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )



@router.get("/analytics/export/alert-management.xlsx")
def export_alert_management_xlsx(
    request: Request,
    start_date: str,
    end_date: str,
    user=Depends(owner),
):
    """Create a tenant-scoped executive alert/SLA workbook with bounded source rows."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    from .analytics_alerts import load_alert_events_for_period

    start, end = _validate_alert_export_range(start_date, end_date)
    session = request.app.state.cassandra_session
    tenant_id, actor_id = UUID(user["tenant_id"]), UUID(user["user_id"])
    events, truncated = load_alert_events_for_period(
        session, tenant_id, start, end, ALERT_REPORT_PARTITION_LIMIT
    )
    now = datetime.now(timezone.utc)
    workbook = Workbook()
    summary = workbook.active
    summary.title = "Executive summary"
    summary.append(["VYTRON executive alert and SLA report"])
    summary.append(["Reporting period (UTC)", start.isoformat(), end.isoformat()])
    summary.append(["Generated at (UTC)", now.isoformat()])
    summary.append(["Data completeness", "Lower-bound sample" if truncated else "Within monthly scan caps"])
    summary.append([])
    summary.append(["Metric", "Value"])
    total = len(events)
    statuses = {name: sum(1 for event in events if str(event.get("status") or "open").lower() == name)
                for name in ("open", "acknowledged", "resolved")}
    summary.append(["Total alerts", total])
    for name, count in statuses.items():
        summary.append([name.title(), count])

    def sla_rollup(field):
        met = breached = pending = unconfigured = 0
        durations = []
        for event in events:
            target = event.get("ack_sla_seconds" if field == "acknowledged_at" else "resolution_sla_seconds")
            if not isinstance(target, int) or target <= 0:
                unconfigured += 1
                continue
            completed = event.get(field)
            if completed:
                elapsed = max(0, int((completed - event["_occurred_at"]).total_seconds()))
                durations.append(elapsed)
                if elapsed <= target:
                    met += 1
                else:
                    breached += 1
            elif field == "acknowledged_at" and event.get("resolved_at"):
                breached += 1
            elif (now - event["_occurred_at"]).total_seconds() > target:
                breached += 1
            else:
                pending += 1
        eligible = met + breached
        durations.sort()
        def percentile(p):
            if not durations:
                return None
            return durations[min(len(durations) - 1, max(0, int((len(durations) - 1) * p)))]
        return {
            "met": met, "breached": breached, "pending": pending,
            "not_configured": unconfigured,
            "compliance_percent": round(met / eligible * 100, 2) if eligible else None,
            "average_seconds": round(sum(durations) / len(durations), 2) if durations else None,
            "p50_seconds": percentile(0.5), "p90_seconds": percentile(0.9),
        }

    sla = workbook.create_sheet("SLA performance")
    sla.append(["SLA metric", "Met", "Breached", "Pending", "Not configured", "Compliance %", "Average seconds", "P50 seconds", "P90 seconds"])
    for label, field in (("Acknowledgement", "acknowledged_at"), ("Resolution", "resolved_at")):
        metrics = sla_rollup(field)
        sla.append([label, metrics["met"], metrics["breached"], metrics["pending"],
                    metrics["not_configured"], metrics["compliance_percent"],
                    metrics["average_seconds"], metrics["p50_seconds"], metrics["p90_seconds"]])

    detail = workbook.create_sheet("Alert events")
    detail.append(["Event ID", "Rule", "Alert type", "Severity", "Status", "Created UTC",
                   "Acknowledged UTC", "Acknowledgement seconds", "Acknowledgement SLA seconds",
                   "Acknowledgement result", "Resolved UTC", "Resolution seconds",
                   "Resolution SLA seconds", "Resolution result"])
    escalation = workbook.create_sheet("Escalations")
    escalation.append(["Event ID", "Rule", "Scheduled UTC", "Sent UTC", "Status", "Dispatch delay seconds", "Channels"])
    for event in events:
        ack_seconds, ack_result = _alert_sla_result(event, "acknowledged_at", now)
        resolution_seconds, resolution_result = _alert_sla_result(event, "resolved_at", now)
        created = event["_occurred_at"]
        detail.append([
            event["event_id"], event["rule_name"], event["alert_type"], event["severity"],
            event["status"], created.isoformat(),
            event["acknowledged_at"].isoformat() if event.get("acknowledged_at") else None,
            ack_seconds, event.get("ack_sla_seconds"), ack_result,
            event["resolved_at"].isoformat() if event.get("resolved_at") else None,
            resolution_seconds, event.get("resolution_sla_seconds"), resolution_result,
        ])
        due, sent = event.get("escalation_at"), event.get("escalated_at")
        if due:
            if sent:
                state = "sent"
                delay = max(0, int((sent - due).total_seconds()))
            elif event.get("status") in {"acknowledged", "resolved"}:
                state, delay = "cancelled", None
            elif due <= now:
                state, delay = "overdue", None
            else:
                state, delay = "pending", None
            escalation.append([
                event["event_id"], event["rule_name"], due.isoformat(),
                sent.isoformat() if sent else None, state, delay,
                event.get("escalation_channels") or "",
            ])

    for sheet in workbook.worksheets:
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="243B53")
            cell.alignment = Alignment(wrap_text=True)
        for column in sheet.columns:
            letter = column[0].column_letter
            width = min(42, max(12, max(len(str(cell.value or "")) for cell in column) + 2))
            sheet.column_dimensions[letter].width = width

    output = io.BytesIO()
    workbook.save(output)
    content = output.getvalue()
    filename = f"vytron-alert-management-{start.isoformat()}-to-{end.isoformat()}.xlsx"
    _record_report_download(
        session, tenant_id, actor_id, "alert_sla", start, end, filename, content
    )
    return StreamingResponse(
        iter([content]),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/analytics/dashboard-preferences")
def get_dashboard_preferences(request: Request, user=Depends(current_user)):
    session = request.app.state.cassandra_session
    tenant_id = UUID(user["tenant_id"])
    row = session.execute(
        "SELECT widgets_json,default_days,updated_at FROM analytics_dashboard_preferences_by_tenant "
        "WHERE tenant_id=%s",
        (tenant_id,),
    ).one()
    defaults = ["workspace_activity", "campaign_delivery", "customer_lifecycle"]
    if not row:
        return {"widgets": defaults, "default_days": 7}
    try:
        widgets = json.loads(row.widgets_json or "[]")
    except (TypeError, ValueError):
        widgets = defaults
    widgets = [item for item in widgets if item in DASHBOARD_WIDGETS]
    if not widgets:
        widgets = defaults
    default_days = getattr(row, "default_days", None) or 7
    if default_days not in {7, 14, 30}:
        default_days = 7
    return {"widgets": widgets, "default_days": default_days}


@router.put("/analytics/dashboard-preferences")
def update_dashboard_preferences(
    request: Request,
    body: dict,
    user=Depends(owner),
):
    widgets = body.get("widgets")
    default_days = body.get("default_days", 7)
    if not isinstance(widgets, list) or not widgets or len(widgets) > len(DASHBOARD_WIDGETS):
        raise HTTPException(422, "widgets must be a non-empty list of supported dashboard widgets")
    if any(not isinstance(item, str) or item not in DASHBOARD_WIDGETS for item in widgets):
        raise HTTPException(422, "widgets contains an unsupported dashboard widget")
    if len(set(widgets)) != len(widgets):
        raise HTTPException(422, "widgets must not contain duplicates")
    if isinstance(default_days, bool) or default_days not in {7, 14, 30}:
        raise HTTPException(422, "default_days must be 7, 14 or 30")
    tenant_id = UUID(user["tenant_id"])
    request.app.state.cassandra_session.execute(
        "INSERT INTO analytics_dashboard_preferences_by_tenant "
        "(tenant_id,widgets_json,default_days,updated_by,updated_at) "
        "VALUES (%s,%s,%s,%s,%s)",
        (
            tenant_id, json.dumps(widgets), default_days, UUID(user["user_id"]),
            datetime.now(timezone.utc),
        ),
    )
    return {"widgets": widgets, "default_days": default_days, "saved": True}


from calendar import monthrange
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from email.message import EmailMessage
from email.utils import formatdate
import smtplib
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle


REPORT_TYPES = {"overview", "campaign_delivery", "customer_lifecycle", "alert_sla"}
ALERT_MANAGEMENT_REPORT_SECTIONS = {
    "summary", "acknowledgement_sla", "resolution_sla", "escalation_performance",
    "daily_trend", "recent_events", "audit_log",
}
DEFAULT_ALERT_MANAGEMENT_REPORT_SECTIONS = [
    "summary", "acknowledgement_sla", "resolution_sla",
    "escalation_performance", "daily_trend", "recent_events", "audit_log",
]
ALERT_REPORT_MAX_DAYS = 90
ALERT_REPORT_PARTITION_LIMIT = 200
REPORT_FREQUENCIES = {"daily", "weekly", "monthly"}
REPORT_SHARDS = 32
MAX_PDF_DAYS = 366
REPORT_HISTORY_MAX_MONTHS = 12
REPORT_HISTORY_MAX_LIMIT = 200
REPORT_RETENTION_DEFAULT_DAYS = 30
REPORT_RETENTION_MAX_DAYS = 365


def _next_report_run(now, frequency, timezone_name, local_time, weekday=0, month_day=1):
    zone = ZoneInfo(timezone_name)
    local_now = now.astimezone(zone)
    hour, minute = (int(part) for part in local_time.split(":"))
    candidate_date = local_now.date()
    for _ in range(370):
        candidate = datetime(
            candidate_date.year, candidate_date.month, candidate_date.day,
            hour, minute, tzinfo=zone,
        )
        valid_day = (
            frequency == "daily"
            or (frequency == "weekly" and candidate_date.weekday() == weekday)
            or (frequency == "monthly" and candidate_date.day == month_day)
        )
        if valid_day and candidate > local_now:
            return candidate.astimezone(timezone.utc)
        candidate_date += timedelta(days=1)
    raise ValueError("Could not calculate next report run")


def _report_period(scheduled_for, frequency, timezone_name):
    zone = ZoneInfo(timezone_name)
    if scheduled_for.tzinfo is None:
        scheduled_for = scheduled_for.replace(tzinfo=timezone.utc)
    local = scheduled_for.astimezone(zone)
    end = local.date() - timedelta(days=1)
    if frequency == "weekly":
        start = end - timedelta(days=6)
    elif frequency == "monthly":
        end = local.date().replace(day=1) - timedelta(days=1)
        start = end.replace(day=1)
    else:
        start = end
    return start, end


def _validated_report_config(report_type, report_config=None):
    if report_config is None:
        report_config = {}
    if not isinstance(report_config, dict):
        raise HTTPException(422, "report_config must be an object")
    if report_type != "alert_sla":
        if report_config:
            raise HTTPException(422, "report_config is only supported for alert_sla reports")
        return {}
    sections = report_config.get("sections", DEFAULT_ALERT_MANAGEMENT_REPORT_SECTIONS)
    if (
        not isinstance(sections, list)
        or not sections
        or len(sections) > len(ALERT_MANAGEMENT_REPORT_SECTIONS)
        or any(not isinstance(value, str) or value not in ALERT_MANAGEMENT_REPORT_SECTIONS for value in sections)
        or len(set(sections)) != len(sections)
    ):
        raise HTTPException(422, "report_config.sections must contain unique supported alert report sections")
    return {"sections": sections}


def generate_analytics_pdf(session, tenant_id, report_type, start, end, report_config=None):
    """Build a bounded aggregate PDF. The caller enforces report type, range and configuration."""
    report_config = _validated_report_config(report_type, report_config)
    from reportlab.lib.styles import ParagraphStyle

    buffer = io.BytesIO()
    document = SimpleDocTemplate(
        buffer, pagesize=landscape(A4), rightMargin=16 * mm, leftMargin=16 * mm,
        topMargin=16 * mm, bottomMargin=16 * mm,
        title="VYTRON Analytics Report",
        author="VYTRON",
    )
    styles = getSampleStyleSheet()
    story = [
        Paragraph("VYTRON Analytics Report", styles["Title"]),
        Paragraph(
            f"{report_type.replace('_', ' ').title()} · {start.isoformat()} to {end.isoformat()} · UTC",
            styles["Normal"],
        ),
        Spacer(1, 8 * mm),
    ]
    if report_type == "overview":
        rows = [["Date", *METRICS.keys()]]
        day = start
        while day <= end:
            values = []
            for metric in METRICS:
                row = session.execute(
                    "SELECT COUNT(*) AS total FROM analytics_events_by_tenant_day "
                    "WHERE tenant_id=%s AND metric_day=%s AND metric=%s",
                    (tenant_id, day, metric),
                ).one()
                values.append(int(getattr(row, "total", 0) or 0) if row else 0)
            rows.append([day.isoformat(), *values])
            day += timedelta(days=1)
        story.append(Paragraph("Workspace activity by day", styles["Heading2"]))
        story.append(Paragraph("Aggregate event counts only. No contact details or message content are included.", styles["BodyText"]))
        table = Table(rows, repeatRows=1)
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#243247")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#CBD5E1")),
            ("FONTSIZE", (0, 0), (-1, -1), 6),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ]))
        story.append(table)
    elif report_type == "campaign_delivery":
        outcomes = {key: 0 for key in CAMPAIGN_OUTCOMES}
        scanned = 0
        day = start
        while day <= end:
            for channel in CAMPAIGN_CHANNELS:
                remaining = MAX_CAMPAIGN_ANALYTICS_ROWS - scanned
                rows = list(session.execute(
                    "SELECT outcome FROM campaign_delivery_analytics_by_tenant_day "
                    "WHERE tenant_id=%s AND metric_day=%s AND channel=%s LIMIT %s",
                    (tenant_id, day, channel, remaining + 1),
                ))
                if len(rows) > remaining:
                    raise ValueError("Campaign report exceeds the 10,000-event scan limit")
                scanned += len(rows)
                for row in rows:
                    if row.outcome in outcomes:
                        outcomes[row.outcome] += 1
            day += timedelta(days=1)
        story.append(Paragraph("Campaign delivery outcomes", styles["Heading2"]))
        story.append(Paragraph(f"Events scanned: {scanned}", styles["BodyText"]))
        table = Table([["Outcome", "Count"]] + [[key.title(), value] for key, value in outcomes.items()], repeatRows=1)
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#243247")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBD5E1")),
            ("FONTSIZE", (0, 0), (-1, -1), 9),
        ]))
        story.append(table)
    elif report_type == "customer_lifecycle":
        counts = {key: set() for key in CUSTOMER_LIFECYCLE_EVENT_TYPES}
        first_month = start.replace(day=1)
        last_month = end.replace(day=1)
        month = first_month
        scanned = 0
        while month <= last_month:
            for event_type in CUSTOMER_LIFECYCLE_EVENT_TYPES:
                remaining = MAX_CUSTOMER_LIFECYCLE_EVENTS - scanned
                rows = list(session.execute(
                    "SELECT contact_id FROM customer_lifecycle_events_by_tenant_month "
                    "WHERE tenant_id=%s AND event_month=%s AND event_type=%s LIMIT %s",
                    (tenant_id, month, event_type, remaining + 1),
                ))
                if len(rows) > remaining:
                    raise ValueError("Customer lifecycle report exceeds the 20,000-event scan limit")
                scanned += len(rows)
                counts[event_type].update(row.contact_id for row in rows if row.contact_id)
            month = _month_offset(month, 1)
        story.append(Paragraph("Customer lifecycle funnel", styles["Heading2"]))
        table = Table(
            [["Stage", "Distinct contacts"]] +
            [[key.replace("_", " ").title(), len(value)] for key, value in counts.items()],
            repeatRows=1,
        )
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#243247")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBD5E1")),
            ("FONTSIZE", (0, 0), (-1, -1), 9),
        ]))
        story.append(table)
        story.append(Spacer(1, 3 * mm))
        story.append(Paragraph("Funnel stages are distinct contacts observed in each event type, not a strict sequential conversion path.", styles["BodyText"]))

    else:
        from .analytics_alerts import build_alert_analytics, load_alert_events_for_period

        sections = set(report_config.get("sections", DEFAULT_ALERT_MANAGEMENT_REPORT_SECTIONS))
        days = (end - start).days + 1
        events, scan_truncated = load_alert_events_for_period(
            session, tenant_id, start, end, ALERT_REPORT_PARTITION_LIMIT
        )
        metrics = build_alert_analytics(
            events, datetime.now(timezone.utc), days, scan_truncated
        )
        story.append(Paragraph(
            "Alert and SLA management summary",
            styles["Heading2"],
        ))
        story.append(Paragraph(
            f"Alert cohort: {len(events)} events. The report includes alerts created during the selected UTC period. "
            + ("The monthly partition sample reached its configured cap; totals are lower-bound values." if scan_truncated else "All rows within the configured partition scan limits were included."),
            styles["BodyText"],
        ))

        def add_report_table(rows, font_size=8):
            table = Table(rows, repeatRows=1, hAlign="LEFT")
            table.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#243247")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#CBD5E1")),
                ("FONTSIZE", (0, 0), (-1, -1), font_size),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 4),
                ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ]))
            story.append(table)
            story.append(Spacer(1, 4 * mm))

        if "summary" in sections:
            counts = metrics["status_counts"]
            summary_rows = [
                ["Measure", "Value"],
                ["Total alerts", str(metrics["total_alerts"])],
                ["Open", str(counts["open"])],
                ["Acknowledged", str(counts["acknowledged"])],
                ["Resolved", str(counts["resolved"])],
            ]
            summary_rows.extend(
                [[f"Alert type: {key.replace('_', ' ')}", str(value)]
                 for key, value in sorted(metrics["type_counts"].items())]
            )
            add_report_table(summary_rows)

        def sla_rows(label, value):
            return [
                ["Measure", label],
                ["Targeted alerts", str(value["targeted_alerts"])],
                ["Met", str(value["met"])],
                ["Breached", str(value["breached"])],
                ["Pending", str(value["pending"])],
                ["Not configured", str(value["not_configured"])],
                ["Compliance", f"{value['compliance_percent']}%" if value["compliance_percent"] is not None else "—"],
                ["Average completion", f"{value['average_seconds']}s" if value["average_seconds"] is not None else "—"],
                ["p50 completion", f"{value['p50_seconds']}s" if value["p50_seconds"] is not None else "—"],
                ["p90 completion", f"{value['p90_seconds']}s" if value["p90_seconds"] is not None else "—"],
            ]

        if "acknowledgement_sla" in sections:
            story.append(Paragraph("Acknowledgement SLA", styles["Heading3"]))
            add_report_table(sla_rows("Acknowledgement", metrics["acknowledgement_sla"]))
        if "resolution_sla" in sections:
            story.append(Paragraph("Resolution SLA", styles["Heading3"]))
            add_report_table(sla_rows("Resolution", metrics["resolution_sla"]))
        if "escalation_performance" in sections:
            escalation = metrics["escalation"]
            story.append(Paragraph("Escalation performance", styles["Heading3"]))
            add_report_table([
                ["Measure", "Value"],
                ["Scheduled", str(escalation["scheduled"])],
                ["Sent", str(escalation["sent"])],
                ["Cancelled before send", str(escalation["cancelled_before_send"])],
                ["Pending", str(escalation["pending"])],
                ["Overdue pending", str(escalation["overdue_pending"])],
                ["Average dispatch delay", f"{escalation['average_dispatch_delay_seconds']}s" if escalation["average_dispatch_delay_seconds"] is not None else "—"],
                ["p50 dispatch delay", f"{escalation['p50_dispatch_delay_seconds']}s" if escalation["p50_dispatch_delay_seconds"] is not None else "—"],
                ["p90 dispatch delay", f"{escalation['p90_dispatch_delay_seconds']}s" if escalation["p90_dispatch_delay_seconds"] is not None else "—"],
                ["Dispatched within 60s", f"{escalation['dispatch_on_time_percent']}%" if escalation["dispatch_on_time_percent"] is not None else "—"],
            ])
        if "daily_trend" in sections:
            story.append(Paragraph("Daily alert activity", styles["Heading3"]))
            daily_rows = [["UTC date", "Total", "Acknowledged", "Resolved", "Escalated"]]
            daily_rows.extend([
                [item["date"], str(item["total"]), str(item["acknowledged"]),
                 str(item["resolved"]), str(item["escalated"])]
                for item in metrics["daily"]
            ])
            add_report_table(daily_rows, 7)

        if "recent_events" in sections:
            story.append(Paragraph("Recent alert events", styles["Heading3"]))
            event_rows = [["Created (UTC)", "Type", "Severity", "State", "Acknowledged", "Resolved"]]
            for item in sorted(events, key=lambda value: value["_occurred_at"], reverse=True)[:50]:
                event_rows.append([
                    item["_occurred_at"].strftime("%Y-%m-%d %H:%M"),
                    item["alert_type"].replace("_", " "),
                    item["severity"],
                    item["status"],
                    item["acknowledged_at"].strftime("%Y-%m-%d %H:%M") if item["acknowledged_at"] else "—",
                    item["resolved_at"].strftime("%Y-%m-%d %H:%M") if item["resolved_at"] else "—",
                ])
            add_report_table(event_rows, 7)

        if "audit_log" in sections:
            story.append(Paragraph("Alert audit activity", styles["Heading3"]))
            first_month = _report_month(datetime.combine(start, datetime.min.time(), tzinfo=timezone.utc))
            last_month = _report_month(datetime.combine(end, datetime.min.time(), tzinfo=timezone.utc))
            audit_months = []
            month = first_month
            while month <= last_month:
                audit_months.append(month)
                month = _month_offset(month, 1)
            audit_rows = [["Time (UTC)", "Action", "Alert / rule", "Actor", "State"]]
            audit_scanned = 0
            for event_month in audit_months:
                rows = list(session.execute(
                    "SELECT event_id,rule_id,action,actor_id,status,occurred_at "
                    "FROM analytics_alert_audit_by_tenant_month "
                    "WHERE tenant_id=%s AND event_month=%s LIMIT %s",
                    (tenant_id, event_month, ALERT_REPORT_PARTITION_LIMIT),
                ))
                audit_scanned += len(rows)
                for row in rows:
                    at = row.occurred_at
                    if at and at.tzinfo is None:
                        at = at.replace(tzinfo=timezone.utc)
                    if at and start <= at.date() <= end:
                        ref = getattr(row, "event_id", None) or getattr(row, "rule_id", None)
                        audit_rows.append([
                            at.strftime("%Y-%m-%d %H:%M"),
                            str(row.action).replace("_", " "),
                            str(ref)[:8] if ref else "—",
                            str(row.actor_id)[:8] if getattr(row, "actor_id", None) else "System",
                            getattr(row, "status", None) or "—",
                        ])
            audit_rows = audit_rows[:ALERT_REPORT_PARTITION_LIMIT * len(audit_months) + 1]
            add_report_table(audit_rows, 7)
            story.append(Paragraph(
                f"Audit rows sampled: {audit_scanned}. Actor and event references are shortened; recipient addresses and alert message bodies are excluded.",
                styles["BodyText"],
            ))
    story.append(Spacer(1, 6 * mm))
    story.append(Paragraph(f"Generated at {datetime.now(timezone.utc).isoformat()}. Historical event coverage depends on when analytics instrumentation was enabled.", styles["Italic"]))
    document.build(story)
    return buffer.getvalue()


def _validate_pdf_report_request(report_type, start_date, end_date):
    if report_type not in REPORT_TYPES:
        raise HTTPException(404, "Unsupported analytics report type")
    start = _parse_report_date(start_date, "start_date")
    end = _parse_report_date(end_date, "end_date")
    if end < start:
        raise HTTPException(422, "end_date must be on or after start_date")
    if (end - start).days + 1 > MAX_PDF_DAYS:
        raise HTTPException(422, "PDF reports are limited to 366 days")
    if report_type == "alert_sla" and (end - start).days + 1 > ALERT_REPORT_MAX_DAYS:
        raise HTTPException(422, "Alert SLA reports are limited to 90 days")
    return start, end


def _report_storage_root():
    root = Path(os.getenv("VYTRON_REPORT_STORAGE_DIR", "/tmp/vytron-report-archive"))
    root.mkdir(parents=True, exist_ok=True)
    return root.resolve()


def _write_report_artifact(tenant_id, download_id, extension, content):
    relative_key = f"{tenant_id}/{download_id}.{extension}"
    from .object_storage import put_report_object
    content_type = "text/csv; charset=utf-8" if extension == "csv" else "application/pdf"
    object_uri = put_report_object(relative_key, content, content_type)
    if object_uri:
        return object_uri
    root = _report_storage_root()
    target = (root / relative_key).resolve()
    if root not in target.parents:
        raise RuntimeError("Invalid report artifact storage key")
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".tmp")
    try:
        temporary.write_bytes(content)
        os.replace(temporary, target)
    finally:
        if temporary.exists():
            temporary.unlink()
    return relative_key


def _record_report_download(
    session, tenant_id, actor_id, report_type, start, end, filename, content,
):
    """Store a generated file and record tenant-scoped download and expiry metadata."""
    generated_at = datetime.now(timezone.utc)
    retention_row = session.execute(
        "SELECT retention_days FROM analytics_report_retention_by_tenant WHERE tenant_id=%s",
        (tenant_id,),
    ).one()
    retention_days = int(
        getattr(retention_row, "retention_days", None) or REPORT_RETENTION_DEFAULT_DAYS
    )
    retention_days = max(1, min(REPORT_RETENTION_MAX_DAYS, retention_days))
    expires_at = generated_at + timedelta(days=retention_days)
    download_id = uuid4()
    extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else "bin"
    storage_key = _write_report_artifact(tenant_id, download_id, extension, content)
    month = _report_month(generated_at)
    shard = tenant_id.int % REPORT_SHARDS
    session.execute(
        "INSERT INTO analytics_report_downloads_by_tenant_month "
        "(tenant_id,download_month,downloaded_at,download_id,report_type,period_start,"
        "period_end,file_name,file_size_bytes,actor_id,storage_key,expires_at) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (
            tenant_id, month, generated_at, download_id, report_type, start, end,
            filename, len(content), actor_id, storage_key, expires_at,
        ),
    )
    session.execute(
        "INSERT INTO analytics_report_downloads_by_id "
        "(tenant_id,download_id,download_month,downloaded_at,report_type,period_start,"
        "period_end,file_name,file_size_bytes,actor_id,storage_key,expires_at) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (
            tenant_id, download_id, month, generated_at, report_type, start, end,
            filename, len(content), actor_id, storage_key, expires_at,
        ),
    )
    session.execute(
        "INSERT INTO analytics_report_expired_files_by_shard "
        "(shard,expires_at,tenant_id,download_id,download_month,downloaded_at,storage_key) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s)",
        (shard, expires_at, tenant_id, download_id, month, generated_at, storage_key),
    )
    session.execute(
        "INSERT INTO analytics_report_runs_by_tenant_month "
        "(tenant_id,run_month,started_at,run_id,report_id,report_name,report_type,"
        "trigger_type,scheduled_for,period_start,period_end,status,attempt_count,"
        "recipient_count,error_code,completed_at,actor_id) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (
            tenant_id, month, generated_at, download_id, download_id, filename,
            report_type, "manual", generated_at, start, end, "generated", 1,
            0, None, generated_at, actor_id,
        ),
    )
    record_report_audit_event(
        session, tenant_id, generated_at, "manual_download_generated",
        download_id, download_id, "generated", attempt_count=1,
    )
    return download_id, generated_at, expires_at


def _generate_report_download(request, user, report_type, start_date, end_date, report_config=None):
    start, end = _validate_pdf_report_request(report_type, start_date, end_date)
    report_config = _validated_report_config(report_type, report_config)
    session = request.app.state.cassandra_session
    tenant_id, actor_id = UUID(user["tenant_id"]), UUID(user["user_id"])
    try:
        content = generate_analytics_pdf(session, tenant_id, report_type, start, end, report_config)
    except ValueError as exc:
        raise HTTPException(413, str(exc))
    filename = f"vytron-{report_type}-{start.isoformat()}-to-{end.isoformat()}.pdf"
    _record_report_download(
        session, tenant_id, actor_id, report_type, start, end, filename, content
    )
    return content, filename


@router.get("/analytics/export/{report_type}.pdf")
def export_analytics_pdf(
    report_type: str,
    request: Request,
    start_date: str,
    end_date: str,
    user=Depends(current_user),
):
    content, filename = _generate_report_download(
        request, user, report_type, start_date, end_date
    )
    return StreamingResponse(
        iter([content]), media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/analytics/reports/generate")
def generate_analytics_report_on_demand(
    request: Request,
    body: dict,
    user=Depends(current_user),
):
    """Generate and download a bounded PDF immediately, recording its download request."""
    report_type = body.get("report_type")
    content, filename = _generate_report_download(
        request, user, report_type, body.get("start_date"), body.get("end_date"), body.get("report_config")
    )
    return StreamingResponse(
        iter([content]), media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/analytics/report-retention")
def get_analytics_report_retention(request: Request, user=Depends(owner)):
    tenant_id = UUID(user["tenant_id"])
    row = request.app.state.cassandra_session.execute(
        "SELECT retention_days,updated_at FROM analytics_report_retention_by_tenant "
        "WHERE tenant_id=%s",
        (tenant_id,),
    ).one()
    days = int(getattr(row, "retention_days", None) or REPORT_RETENTION_DEFAULT_DAYS) if row else REPORT_RETENTION_DEFAULT_DAYS
    return {"retention_days": days, "default_days": REPORT_RETENTION_DEFAULT_DAYS, "maximum_days": REPORT_RETENTION_MAX_DAYS}


@router.put("/analytics/report-retention")
def update_analytics_report_retention(request: Request, body: dict, user=Depends(owner)):
    days = body.get("retention_days")
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= REPORT_RETENTION_MAX_DAYS:
        raise HTTPException(422, "retention_days must be an integer between 1 and 365")
    tenant_id, actor_id = UUID(user["tenant_id"]), UUID(user["user_id"])
    now = datetime.now(timezone.utc)
    request.app.state.cassandra_session.execute(
        "INSERT INTO analytics_report_retention_by_tenant "
        "(tenant_id,retention_days,updated_by,updated_at) VALUES (%s,%s,%s,%s)",
        (tenant_id, days, actor_id, now),
    )
    return {"retention_days": days, "saved": True}


@router.get("/analytics/report-downloads/{download_id}/file")
def download_retained_report_file(
    download_id: str, request: Request, user=Depends(current_user)
):
    try:
        did = UUID(download_id)
    except ValueError:
        raise HTTPException(400, "Invalid report download ID")
    tenant_id = UUID(user["tenant_id"])
    row = request.app.state.cassandra_session.execute(
        "SELECT storage_key,expires_at,file_name FROM analytics_report_downloads_by_id "
        "WHERE tenant_id=%s AND download_id=%s",
        (tenant_id, did),
    ).one()
    if not row:
        raise HTTPException(404, "Report file was not found")
    expires_at = row.expires_at
    if expires_at is not None and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at and expires_at <= datetime.now(timezone.utc):
        raise HTTPException(410, "Report file has expired")
    return _report_artifact_response(row.storage_key, row.file_name, "Report file is no longer available")


@router.get("/analytics/report-downloads")
def list_analytics_report_downloads(
    request: Request,
    months: int = Query(3, ge=1, le=REPORT_HISTORY_MAX_MONTHS),
    limit: int = Query(100, ge=1, le=REPORT_HISTORY_MAX_LIMIT),
    user=Depends(owner),
):
    """Owner-only download history for aggregate CSV and PDF reports."""
    tenant_id = UUID(user["tenant_id"])
    session = request.app.state.cassandra_session
    current_month = _report_month(datetime.now(timezone.utc))
    items = []
    for offset in range(months):
        month = _month_offset(current_month, -offset)
        rows = session.execute(
            "SELECT download_id,report_type,period_start,period_end,file_name,"
            "file_size_bytes,actor_id,downloaded_at,expires_at "
            "FROM analytics_report_downloads_by_tenant_month "
            "WHERE tenant_id=%s AND download_month=%s LIMIT %s",
            (tenant_id, month, limit),
        )
        for row in rows:
            items.append({
                "download_id": str(row.download_id),
                "report_type": row.report_type,
                "file_format": (row.file_name.rsplit(".", 1)[-1].lower() if row.file_name and "." in row.file_name else "unknown"),
                "period_start": row.period_start.isoformat() if row.period_start else None,
                "period_end": row.period_end.isoformat() if row.period_end else None,
                "file_name": row.file_name,
                "file_size_bytes": int(row.file_size_bytes or 0),
                "actor_id": str(row.actor_id) if row.actor_id else None,
                "downloaded_at": row.downloaded_at.isoformat() if row.downloaded_at else None,
                "expires_at": getattr(row, "expires_at", None).isoformat() if getattr(row, "expires_at", None) else None,
            })
    items.sort(key=lambda item: item["downloaded_at"] or "", reverse=True)
    return {"items": items[:limit], "months": months, "limit": limit}


@router.get("/analytics/report-schedules")
def list_analytics_report_schedules(request: Request, user=Depends(owner)):
    tenant_id = UUID(user["tenant_id"])
    rows = request.app.state.cassandra_session.execute(
        "SELECT report_id,name,report_type,frequency,timezone,local_time,weekday,month_day,"
        "recipients_json,enabled,next_run_at,last_run_at,last_status,max_attempts,retry_delay_seconds,report_config_json "
        "FROM analytics_report_schedules_by_tenant WHERE tenant_id=%s",
        (tenant_id,),
    )
    return {"items": [{
        "report_id": str(row.report_id), "name": row.name,
        "report_type": row.report_type, "frequency": row.frequency,
        "timezone": row.timezone, "local_time": row.local_time,
        "weekday": row.weekday, "month_day": row.month_day,
        "recipients": json.loads(row.recipients_json or "[]"),
        "enabled": bool(row.enabled),
        "next_run_at": row.next_run_at.isoformat() if row.next_run_at else None,
        "last_run_at": row.last_run_at.isoformat() if row.last_run_at else None,
        "last_status": row.last_status,
        "max_attempts": int(getattr(row, "max_attempts", None) or 5),
        "retry_delay_seconds": int(getattr(row, "retry_delay_seconds", None) or 30),
        "report_config": json.loads(getattr(row, "report_config_json", None) or "{}"),
    } for row in rows]}


def _validated_report_schedule(session, tenant_id, body):
    name = str(body.get("name", "")).strip()
    report_type = body.get("report_type")
    frequency = body.get("frequency")
    timezone_name = str(body.get("timezone", "UTC"))
    local_time = str(body.get("local_time", "09:00"))
    weekday = body.get("weekday", 0)
    month_day = body.get("month_day", 1)
    max_attempts = body.get("max_attempts", 5)
    retry_delay_seconds = body.get("retry_delay_seconds", 30)
    recipients = body.get("recipients")
    recipient_emails = body.get("recipient_emails")
    if not name or len(name) > 100:
        raise HTTPException(422, "name must contain 1–100 characters")
    if report_type not in REPORT_TYPES or frequency not in REPORT_FREQUENCIES:
        raise HTTPException(422, "Unsupported report type or frequency")
    report_config = _validated_report_config(report_type, body.get("report_config"))
    if isinstance(max_attempts, bool) or not isinstance(max_attempts, int) or not 1 <= max_attempts <= 10:
        raise HTTPException(422, "max_attempts must be between 1 and 10")
    if isinstance(retry_delay_seconds, bool) or not isinstance(retry_delay_seconds, int) or not 30 <= retry_delay_seconds <= 3600:
        raise HTTPException(422, "retry_delay_seconds must be between 30 and 3600")
    if recipient_emails is not None:
        if not isinstance(recipient_emails, list) or not recipient_emails or len(recipient_emails) > 10:
            raise HTTPException(422, "Choose between 1 and 10 workspace member email addresses")
    elif not isinstance(recipients, list) or not recipients or len(recipients) > 10:
        raise HTTPException(422, "Choose between 1 and 10 tenant member recipients")
    try:
        hour, minute = (int(part) for part in local_time.split(":"))
        if len(local_time) != 5 or not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError()
        ZoneInfo(timezone_name)
    except (ValueError, TypeError, ZoneInfoNotFoundError):
        raise HTTPException(422, "timezone or local_time is invalid")
    if not isinstance(weekday, int) or isinstance(weekday, bool) or not 0 <= weekday <= 6:
        raise HTTPException(422, "weekday must be between 0 (Monday) and 6 (Sunday)")
    if not isinstance(month_day, int) or isinstance(month_day, bool) or not 1 <= month_day <= 28:
        raise HTTPException(422, "month_day must be between 1 and 28")
    if recipient_emails is not None:
        normalized_emails = list(dict.fromkeys(str(value).strip().lower() for value in recipient_emails))
        if len(normalized_emails) != len(recipient_emails) or any("@" not in value or len(value) > 254 for value in normalized_emails):
            raise HTTPException(422, "Recipient email addresses must be valid and unique")
        recipient_ids = []
        for email in normalized_emails:
            member = session.execute(
                "SELECT tenant_id,user_id FROM users_by_email WHERE email=%s",
                (email,),
            ).one()
            if not member or member.tenant_id != tenant_id:
                raise HTTPException(422, "Every recipient email must belong to this workspace")
            recipient_ids.append(member.user_id)
    else:
        try:
            recipient_ids = list(dict.fromkeys(UUID(str(value)) for value in recipients))
        except (TypeError, ValueError):
            raise HTTPException(422, "Each recipient must be a valid tenant user ID")
        if len(recipient_ids) != len(recipients):
            raise HTTPException(422, "Recipient IDs must be unique")
        for recipient_id in recipient_ids:
            if not session.execute(
                "SELECT user_id FROM users_by_tenant WHERE tenant_id=%s AND user_id=%s",
                (tenant_id, recipient_id),
            ).one():
                raise HTTPException(422, "Every recipient must be a member of this workspace")
    return {
        "name": name, "report_type": report_type, "frequency": frequency,
        "timezone": timezone_name, "local_time": local_time,
        "weekday": weekday, "month_day": month_day,
        "recipients_json": json.dumps([str(value) for value in recipient_ids]),
        "max_attempts": max_attempts,
        "retry_delay_seconds": retry_delay_seconds,
        "report_config_json": json.dumps(report_config, separators=(",", ":")),
    }


def _insert_report_due_index(session, tenant_id, report_id, next_run):
    session.execute(
        "INSERT INTO analytics_report_schedule_due_by_shard "
        "(shard,next_run_at,report_id,tenant_id,scheduled_for,attempts,trigger_type) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s)",
        (tenant_id.int % REPORT_SHARDS, next_run, report_id, tenant_id, next_run, 0, "scheduled"),
    )


def _delete_report_due_index(session, tenant_id, report_id, next_run):
    if next_run is None:
        return
    if next_run.tzinfo is None:
        next_run = next_run.replace(tzinfo=timezone.utc)
    session.execute(
        "DELETE FROM analytics_report_schedule_due_by_shard "
        "WHERE shard=%s AND next_run_at=%s AND report_id=%s",
        (tenant_id.int % REPORT_SHARDS, next_run, report_id),
    )


@router.post("/analytics/report-schedules", status_code=201)
def create_analytics_report_schedule(request: Request, body: dict, user=Depends(owner)):
    session = request.app.state.cassandra_session
    tenant_id, user_id = UUID(user["tenant_id"]), UUID(user["user_id"])
    values = _validated_report_schedule(session, tenant_id, body)
    now = datetime.now(timezone.utc)
    next_run = _next_report_run(
        now, values["frequency"], values["timezone"], values["local_time"],
        values["weekday"], values["month_day"],
    )
    report_id = uuid4()
    session.execute(
        "INSERT INTO analytics_report_schedules_by_tenant "
        "(tenant_id,report_id,name,report_type,frequency,timezone,local_time,weekday,month_day,"
        "recipients_json,enabled,next_run_at,created_by,updated_at,last_run_at,last_status,"
        "max_attempts,retry_delay_seconds,report_config_json) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (tenant_id,report_id,values["name"],values["report_type"],values["frequency"],
         values["timezone"],values["local_time"],values["weekday"],values["month_day"],
         values["recipients_json"],True,next_run,user_id,now,None,"scheduled",
         values["max_attempts"],values["retry_delay_seconds"],values["report_config_json"]),
    )
    _insert_report_due_index(session, tenant_id, report_id, next_run)
    return {"report_id": str(report_id), "next_run_at": next_run.isoformat(), "enabled": True}


@router.put("/analytics/report-schedules/{report_id}")
def update_analytics_report_schedule(report_id: str, request: Request, body: dict, user=Depends(owner)):
    try:
        rid = UUID(report_id)
    except ValueError:
        raise HTTPException(400, "Invalid report schedule ID")
    session = request.app.state.cassandra_session
    tenant_id = UUID(user["tenant_id"])
    current = session.execute(
        "SELECT next_run_at,enabled FROM analytics_report_schedules_by_tenant "
        "WHERE tenant_id=%s AND report_id=%s",
        (tenant_id, rid),
    ).one()
    if not current:
        raise HTTPException(404, "Report schedule not found")
    values = _validated_report_schedule(session, tenant_id, body)
    now = datetime.now(timezone.utc)
    enabled = bool(current.enabled)
    next_run = (
        _next_report_run(
            now, values["frequency"], values["timezone"], values["local_time"],
            values["weekday"], values["month_day"],
        ) if enabled else None
    )
    _delete_report_due_index(session, tenant_id, rid, current.next_run_at)
    session.execute(
        "UPDATE analytics_report_schedules_by_tenant SET name=%s,report_type=%s,"
        "frequency=%s,timezone=%s,local_time=%s,weekday=%s,month_day=%s,"
        "recipients_json=%s,max_attempts=%s,retry_delay_seconds=%s,report_config_json=%s,"
        "next_run_at=%s,updated_at=%s,last_status=%s "
        "WHERE tenant_id=%s AND report_id=%s",
        (
            values["name"], values["report_type"], values["frequency"],
            values["timezone"], values["local_time"], values["weekday"],
            values["month_day"], values["recipients_json"], values["max_attempts"],
            values["retry_delay_seconds"], values["report_config_json"], next_run, now,
            "scheduled" if enabled else "paused", tenant_id, rid,
        ),
    )
    if enabled:
        _insert_report_due_index(session, tenant_id, rid, next_run)
    return {
        "report_id": report_id, "enabled": enabled,
        "next_run_at": next_run.isoformat() if next_run else None,
    }


@router.post("/analytics/report-schedules/{report_id}/run-now", status_code=202)
def run_analytics_report_schedule_now(report_id: str, request: Request, user=Depends(owner)):
    try:
        rid = UUID(report_id)
    except ValueError:
        raise HTTPException(400, "Invalid report schedule ID")
    tenant_id = UUID(user["tenant_id"])
    session = request.app.state.cassandra_session
    row = session.execute(
        "SELECT next_run_at FROM analytics_report_schedules_by_tenant "
        "WHERE tenant_id=%s AND report_id=%s",
        (tenant_id, rid),
    ).one()
    if not row:
        raise HTTPException(404, "Report schedule not found")
    now = datetime.now(timezone.utc)
    due_at = now
    scheduled = row.next_run_at
    if scheduled is not None and scheduled.tzinfo is None:
        scheduled = scheduled.replace(tzinfo=timezone.utc)
    if scheduled == due_at:
        due_at = due_at + timedelta(seconds=1)
    session.execute(
        "INSERT INTO analytics_report_schedule_due_by_shard "
        "(shard,next_run_at,report_id,tenant_id,scheduled_for,attempts,trigger_type) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s)",
        (
            tenant_id.int % REPORT_SHARDS, due_at, rid, tenant_id,
            now, 0, "manual",
        ),
    )
    return {"report_id": report_id, "queued": True, "trigger_type": "manual"}


@router.post("/analytics/report-runs/{run_id}/retry", status_code=202)
def retry_analytics_report_run(
    run_id: str, request: Request, run_month: date, user=Depends(owner)
):
    """Queue a failed report for an owner-requested retry of its original period."""
    try:
        rid = UUID(run_id)
    except ValueError:
        raise HTTPException(400, "Invalid report run ID")
    if run_month.day != 1:
        raise HTTPException(422, "run_month must be the first day of a month")
    tenant_id = UUID(user["tenant_id"])
    session = request.app.state.cassandra_session
    rows = session.execute(
        "SELECT run_id,report_id,scheduled_for,status FROM analytics_report_runs_by_tenant_month "
        "WHERE tenant_id=%s AND run_month=%s LIMIT %s",
        (tenant_id, run_month, REPORT_HISTORY_MAX_LIMIT),
    )
    run = next((row for row in rows if row.run_id == rid), None)
    if not run:
        raise HTTPException(404, "Report run not found")
    if str(run.status or "").casefold() != "failed":
        raise HTTPException(409, "Only failed report runs can be retried")
    schedule = session.execute(
        "SELECT enabled FROM analytics_report_schedules_by_tenant WHERE tenant_id=%s AND report_id=%s",
        (tenant_id, run.report_id),
    ).one()
    if not schedule:
        raise HTTPException(404, "The report schedule no longer exists")
    now = datetime.now(timezone.utc).replace(microsecond=0)
    session.execute(
        "INSERT INTO analytics_report_schedule_due_by_shard "
        "(shard,next_run_at,report_id,tenant_id,scheduled_for,attempts,trigger_type) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s)",
        (tenant_id.int % REPORT_SHARDS, now, run.report_id, tenant_id,
         run.scheduled_for, 0, "retry"),
    )
    record_report_audit_event(
        session, tenant_id, now, "retry_queued", rid, run.report_id, "queued",
        attempt_count=0, recipient_count=0,
    )
    return {"run_id": run_id, "report_id": str(run.report_id), "queued": True, "trigger_type": "retry"}

@router.delete("/analytics/report-schedules/{report_id}")
def delete_analytics_report_schedule(report_id: str, request: Request, user=Depends(owner)):
    try:
        rid = UUID(report_id)
    except ValueError:
        raise HTTPException(400, "Invalid report schedule ID")
    session = request.app.state.cassandra_session
    tenant_id = UUID(user["tenant_id"])
    current = session.execute(
        "SELECT next_run_at FROM analytics_report_schedules_by_tenant "
        "WHERE tenant_id=%s AND report_id=%s",
        (tenant_id, rid),
    ).one()
    if not current:
        raise HTTPException(404, "Report schedule not found")
    _delete_report_due_index(session, tenant_id, rid, current.next_run_at)
    session.execute(
        "DELETE FROM analytics_report_schedules_by_tenant "
        "WHERE tenant_id=%s AND report_id=%s",
        (tenant_id, rid),
    )
    return {"report_id": report_id, "deleted": True}


@router.post("/analytics/report-schedules/{report_id}/enabled")
def set_analytics_report_schedule_enabled(
    report_id: str, request: Request, body: dict, user=Depends(owner)
):
    try:
        rid = UUID(report_id)
    except ValueError:
        raise HTTPException(400, "Invalid report schedule ID")
    enabled = body.get("enabled")
    if not isinstance(enabled, bool):
        raise HTTPException(422, "enabled must be a boolean")
    tenant_id = UUID(user["tenant_id"])
    session = request.app.state.cassandra_session
    row = session.execute(
        "SELECT next_run_at,report_type,frequency,timezone,local_time,weekday,month_day "
        "FROM analytics_report_schedules_by_tenant WHERE tenant_id=%s AND report_id=%s",
        (tenant_id, rid),
    ).one()
    if not row:
        raise HTTPException(404, "Report schedule not found")
    now = datetime.now(timezone.utc)
    next_run = row.next_run_at
    if next_run is not None and next_run.tzinfo is None:
        next_run = next_run.replace(tzinfo=timezone.utc)
    if enabled and not next_run or (enabled and next_run <= now):
        next_run = _next_report_run(
            now, row.frequency, row.timezone, row.local_time, row.weekday, row.month_day
        )
    session.execute(
        "UPDATE analytics_report_schedules_by_tenant SET enabled=%s,next_run_at=%s,updated_at=%s "
        "WHERE tenant_id=%s AND report_id=%s",
        (enabled,next_run,now,tenant_id,rid),
    )
    if enabled:
        _insert_report_due_index(session, tenant_id, rid, next_run)
    return {"report_id": report_id, "enabled": enabled, "next_run_at": next_run.isoformat() if next_run else None}

# Scheduled report execution history and privacy-safe delivery audit.


def _report_month(value):
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        value = value.astimezone(timezone.utc).date()
    return value.replace(day=1)


def record_report_audit_event(
    session, tenant_id, occurred_at, event_type, run_id, report_id,
    status, attempt_count=1, recipient_count=0, error_code=None,
):
    """Persist a privacy-safe delivery event; never store addresses or raw exceptions."""
    session.execute(
        "INSERT INTO analytics_report_delivery_audit_by_tenant_month "
        "(tenant_id,event_month,occurred_at,event_id,run_id,report_id,event_type,"
        "status,attempt_count,recipient_count,error_code) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (
            tenant_id, _report_month(occurred_at), occurred_at, uuid4(), run_id,
            report_id, event_type, status, int(attempt_count), int(recipient_count),
            error_code,
        ),
    )


def report_delivery_error_code(exc):
    """Map worker failures to safe categories without persisting provider text."""
    from smtplib import SMTPException

    message = str(exc).casefold()
    if "smtp_host" in message or "smtp" in message and "configured" in message:
        return "smtp_configuration"
    if "recipient" in message and ("active" in message or "email" in message):
        return "recipient_resolution"
    if isinstance(exc, ValueError):
        return "report_generation"
    if isinstance(exc, SMTPException):
        return "smtp_delivery"
    if isinstance(exc, OSError):
        return "smtp_connection"
    return "delivery_error"


@router.get("/analytics/report-runs")
def list_analytics_report_runs(
    request: Request,
    months: int = Query(3, ge=1, le=REPORT_HISTORY_MAX_MONTHS),
    limit: int = Query(50, ge=1, le=REPORT_HISTORY_MAX_LIMIT),
    status: str | None = None,
    trigger_type: str | None = None,
    report_id: str | None = None,
    user=Depends(owner),
):
    """Return bounded, tenant-scoped report attempts with optional exact filters."""
    if status is not None and status not in {"running", "sent", "failed", "retrying"}:
        raise HTTPException(422, "status must be running, sent, failed or retrying")
    if trigger_type is not None and trigger_type not in {"scheduled", "manual", "retry"}:
        raise HTTPException(422, "trigger_type must be scheduled, manual or retry")
    tenant_id = UUID(user["tenant_id"])
    try:
        report_filter = UUID(report_id) if report_id else None
    except ValueError:
        raise HTTPException(422, "report_id must be a valid UUID")
    session = request.app.state.cassandra_session
    current_month = _report_month(datetime.now(timezone.utc))
    items = []
    for offset in range(months):
        month = _month_offset(current_month, -offset)
        rows = session.execute(
            "SELECT run_id,report_id,report_name,report_type,trigger_type,scheduled_for,"
            "period_start,period_end,status,attempt_count,recipient_count,error_code,"
            "started_at,completed_at FROM analytics_report_runs_by_tenant_month "
            "WHERE tenant_id=%s AND run_month=%s LIMIT %s",
            (tenant_id, month, limit),
        )
        for row in rows:
            if status and str(row.status or "").casefold() != status:
                continue
            if trigger_type and str(row.trigger_type or "").casefold() != trigger_type:
                continue
            if report_filter and row.report_id != report_filter:
                continue
            items.append({
                "run_id": str(row.run_id),
                "report_id": str(row.report_id),
                "report_name": row.report_name,
                "report_type": row.report_type,
                "trigger_type": row.trigger_type,
                "scheduled_for": row.scheduled_for.isoformat() if row.scheduled_for else None,
                "period_start": row.period_start.isoformat() if row.period_start else None,
                "period_end": row.period_end.isoformat() if row.period_end else None,
                "status": row.status,
                "attempt_count": int(row.attempt_count or 0),
                "recipient_count": int(row.recipient_count or 0),
                "error_code": row.error_code,
                "started_at": row.started_at.isoformat() if row.started_at else None,
                "completed_at": row.completed_at.isoformat() if row.completed_at else None,
            })
    items.sort(key=lambda item: item["started_at"] or "", reverse=True)
    return {
        "items": items[:limit], "months": months, "limit": limit,
        "filters": {"status": status, "trigger_type": trigger_type,
                    "report_id": str(report_filter) if report_filter else None},
    }


@router.get("/analytics/export/report-runs.csv")
def export_analytics_report_runs_csv(
    request: Request,
    months: int = Query(3, ge=1, le=REPORT_HISTORY_MAX_MONTHS),
    status: str | None = Query(None, pattern="^(running|sent|failed|retrying)$"),
    trigger_type: str | None = Query(None, pattern="^(scheduled|manual|retry)$"),
    report_id: str | None = Query(None),
    user=Depends(owner),
):
    """Export the same bounded, filtered report history shown in the owner dashboard."""
    result = list_analytics_report_runs(
        request, months=months, limit=REPORT_HISTORY_MAX_LIMIT,
        status=status, trigger_type=trigger_type, report_id=report_id, user=user,
    )
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    columns = (
        "run_id", "report_id", "report_name", "report_type", "trigger_type",
        "scheduled_for", "period_start", "period_end", "status", "attempt_count",
        "recipient_count", "error_code", "started_at", "completed_at",
    )
    writer.writerow(columns)
    for item in result["items"]:
        writer.writerow([item.get(column) or "" for column in columns])
    filename = "vytron-report-execution-history.csv"
    return StreamingResponse(
        iter([output.getvalue()]), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/analytics/report-delivery-audit")
def list_analytics_report_delivery_audit(
    request: Request,
    months: int = Query(3, ge=1, le=REPORT_HISTORY_MAX_MONTHS),
    limit: int = Query(100, ge=1, le=REPORT_HISTORY_MAX_LIMIT),
    user=Depends(owner),
):
    """Return tenant-scoped delivery lifecycle events without recipient PII."""
    tenant_id = UUID(user["tenant_id"])
    session = request.app.state.cassandra_session
    current_month = _report_month(datetime.now(timezone.utc))
    items = []
    for offset in range(months):
        month = _month_offset(current_month, -offset)
        rows = session.execute(
            "SELECT event_id,run_id,report_id,event_type,status,attempt_count,"
            "recipient_count,error_code,occurred_at "
            "FROM analytics_report_delivery_audit_by_tenant_month "
            "WHERE tenant_id=%s AND event_month=%s LIMIT %s",
            (tenant_id, month, limit),
        )
        for row in rows:
            items.append({
                "event_id": str(row.event_id),
                "run_id": str(row.run_id),
                "report_id": str(row.report_id),
                "event_type": row.event_type,
                "status": row.status,
                "attempt_count": int(row.attempt_count or 0),
                "recipient_count": int(row.recipient_count or 0),
                "error_code": row.error_code,
                "occurred_at": row.occurred_at.isoformat() if row.occurred_at else None,
            })
    items.sort(key=lambda item: item["occurred_at"] or "", reverse=True)
    return {"items": items[:limit], "months": months, "limit": limit}


# Advanced analytics: whitelisted custom charts, expiring report shares and delivery health.
CUSTOM_CHART_TYPES = {"bar", "line", "pie"}
CUSTOM_CHART_RANGES = {7, 14, 30, 90}
CUSTOM_CHART_LIMIT = 50
SHARED_REPORT_MAX_DAYS = 30
SHARED_REPORT_DEFAULT_DAYS = 7


def _validated_custom_chart(body):
    name = body.get("name")
    metric = body.get("metric")
    chart_type = body.get("chart_type", "bar")
    days = body.get("days", 30)
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 60:
        raise HTTPException(422, "name must contain 1–60 characters")
    if not isinstance(metric, str) or metric not in METRICS:
        raise HTTPException(422, "metric must be one of the supported workspace analytics metrics")
    if not isinstance(chart_type, str) or chart_type not in CUSTOM_CHART_TYPES:
        raise HTTPException(422, "chart_type must be bar, line or pie")
    if isinstance(days, bool) or not isinstance(days, int) or days not in CUSTOM_CHART_RANGES:
        raise HTTPException(422, "days must be 7, 14, 30 or 90")
    return {"name": name.strip(), "metric": metric, "chart_type": chart_type, "days": days}


def _custom_chart_dict(row):
    return {
        "chart_id": str(row.chart_id),
        "name": row.name,
        "metric": row.metric,
        "metric_label": METRICS.get(row.metric, row.metric),
        "chart_type": row.chart_type,
        "days": int(row.days),
        "created_at": row.created_at.isoformat() if getattr(row, "created_at", None) else None,
        "updated_at": row.updated_at.isoformat() if getattr(row, "updated_at", None) else None,
    }


@router.get("/analytics/custom-charts")
def list_custom_analytics_charts(request: Request, user=Depends(current_user)):
    tenant_id = UUID(user["tenant_id"])
    rows = request.app.state.cassandra_session.execute(
        "SELECT chart_id,name,metric,chart_type,days,created_at,updated_at "
        "FROM analytics_custom_charts_by_tenant WHERE tenant_id=%s LIMIT %s",
        (tenant_id, CUSTOM_CHART_LIMIT),
    )
    return {"items": [_custom_chart_dict(row) for row in rows]}


@router.post("/analytics/custom-charts", status_code=201)
def create_custom_analytics_chart(request: Request, body: dict, user=Depends(owner)):
    values = _validated_custom_chart(body)
    tenant_id, actor_id = UUID(user["tenant_id"]), UUID(user["user_id"])
    now, chart_id = datetime.now(timezone.utc), uuid4()
    request.app.state.cassandra_session.execute(
        "INSERT INTO analytics_custom_charts_by_tenant "
        "(tenant_id,chart_id,name,metric,chart_type,days,created_by,created_at,updated_at) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (tenant_id, chart_id, values["name"], values["metric"], values["chart_type"],
         values["days"], actor_id, now, now),
    )
    return {"chart_id": str(chart_id), **values, "created_at": now.isoformat(), "saved": True}


@router.put("/analytics/custom-charts/{chart_id}")
def update_custom_analytics_chart(chart_id: str, request: Request, body: dict, user=Depends(owner)):
    try:
        cid = UUID(chart_id)
    except ValueError:
        raise HTTPException(400, "Invalid chart ID")
    values = _validated_custom_chart(body)
    tenant_id = UUID(user["tenant_id"])
    session = request.app.state.cassandra_session
    if not session.execute(
        "SELECT chart_id FROM analytics_custom_charts_by_tenant "
        "WHERE tenant_id=%s AND chart_id=%s",
        (tenant_id, cid),
    ).one():
        raise HTTPException(404, "Saved chart not found")
    now = datetime.now(timezone.utc)
    session.execute(
        "UPDATE analytics_custom_charts_by_tenant SET name=%s,metric=%s,chart_type=%s,"
        "days=%s,updated_at=%s WHERE tenant_id=%s AND chart_id=%s",
        (values["name"], values["metric"], values["chart_type"], values["days"],
         now, tenant_id, cid),
    )
    return {"chart_id": chart_id, **values, "updated_at": now.isoformat(), "saved": True}


@router.delete("/analytics/custom-charts/{chart_id}")
def delete_custom_analytics_chart(chart_id: str, request: Request, user=Depends(owner)):
    try:
        cid = UUID(chart_id)
    except ValueError:
        raise HTTPException(400, "Invalid chart ID")
    tenant_id = UUID(user["tenant_id"])
    request.app.state.cassandra_session.execute(
        "DELETE FROM analytics_custom_charts_by_tenant WHERE tenant_id=%s AND chart_id=%s",
        (tenant_id, cid),
    )
    return {"chart_id": chart_id, "deleted": True}


@router.get("/analytics/custom-charts/{chart_id}/data")
def get_custom_analytics_chart_data(chart_id: str, request: Request, user=Depends(current_user)):
    try:
        cid = UUID(chart_id)
    except ValueError:
        raise HTTPException(400, "Invalid chart ID")
    tenant_id = UUID(user["tenant_id"])
    session = request.app.state.cassandra_session
    row = session.execute(
        "SELECT name,metric,chart_type,days FROM analytics_custom_charts_by_tenant "
        "WHERE tenant_id=%s AND chart_id=%s",
        (tenant_id, cid),
    ).one()
    if not row:
        raise HTTPException(404, "Saved chart not found")
    if row.metric not in METRICS or row.chart_type not in CUSTOM_CHART_TYPES:
        raise HTTPException(409, "Saved chart contains an unsupported metric or chart type")
    days = int(row.days)
    if days not in CUSTOM_CHART_RANGES:
        raise HTTPException(409, "Saved chart contains an unsupported date range")
    today = datetime.now(timezone.utc).date()
    series = []
    for offset in reversed(range(days)):
        day = today - timedelta(days=offset)
        count_row = session.execute(
            "SELECT COUNT(*) AS total FROM analytics_events_by_tenant_day "
            "WHERE tenant_id=%s AND metric_day=%s AND metric=%s",
            (tenant_id, day, row.metric),
        ).one()
        series.append({
            "date": day.isoformat(),
            "value": int(getattr(count_row, "total", 0) or 0) if count_row else 0,
        })
    return {
        "chart_id": chart_id,
        "name": row.name,
        "metric": row.metric,
        "metric_label": METRICS[row.metric],
        "chart_type": row.chart_type,
        "days": days,
        "series": series,
        "timezone": "UTC",
    }


def _report_artifact_response(storage_key, file_name, missing_message):
    from .object_storage import get_object_bytes
    key = str(storage_key)
    extension = Path(file_name).suffix.lower()
    media_type = "text/csv; charset=utf-8" if extension == ".csv" else "application/pdf"
    if key.startswith("minio://"):
        try:
            content = get_object_bytes(key)
        except Exception as exc:
            raise HTTPException(410, missing_message) from exc
        return Response(
            content=content,
            media_type=media_type,
            headers={"Content-Disposition": f'attachment; filename="{file_name.replace(chr(34), "")}"'},
        )
    root = _report_storage_root()
    file_path = (root / key).resolve()
    if root not in file_path.parents or not file_path.is_file():
        raise HTTPException(410, missing_message)
    return FileResponse(file_path, media_type=media_type, filename=file_name)


def _shared_report_file_response(storage_key, file_name):
    return _report_artifact_response(storage_key, file_name, "Shared report file is no longer available")


@router.post("/analytics/shared-reports", status_code=201)
def create_shared_analytics_report(request: Request, body: dict, user=Depends(owner)):
    """Create a bearer link to an existing archived report; the raw token is returned once."""
    try:
        download_id = UUID(str(body.get("download_id", "")))
    except (TypeError, ValueError):
        raise HTTPException(422, "download_id must be a valid report download ID")
    expires_in_days = body.get("expires_in_days", SHARED_REPORT_DEFAULT_DAYS)
    if isinstance(expires_in_days, bool) or not isinstance(expires_in_days, int) or not 1 <= expires_in_days <= SHARED_REPORT_MAX_DAYS:
        raise HTTPException(422, "expires_in_days must be an integer between 1 and 30")

    tenant_id, actor_id = UUID(user["tenant_id"]), UUID(user["user_id"])
    session = request.app.state.cassandra_session
    artifact = session.execute(
        "SELECT storage_key,expires_at,file_name FROM analytics_report_downloads_by_id "
        "WHERE tenant_id=%s AND download_id=%s",
        (tenant_id, download_id),
    ).one()
    if not artifact:
        raise HTTPException(404, "Archived report was not found")
    now = datetime.now(timezone.utc)
    artifact_expiry = artifact.expires_at
    if artifact_expiry is not None and artifact_expiry.tzinfo is None:
        artifact_expiry = artifact_expiry.replace(tzinfo=timezone.utc)
    if artifact_expiry and artifact_expiry <= now:
        raise HTTPException(410, "Archived report has expired")
    if str(artifact.storage_key).startswith("minio://"):
        from .object_storage import object_exists
        if not object_exists(artifact.storage_key):
            raise HTTPException(410, "Archived report file is no longer available")
    else:
        root = _report_storage_root()
        path = (root / str(artifact.storage_key)).resolve()
        if root not in path.parents or not path.is_file():
            raise HTTPException(410, "Archived report file is no longer available")

    share_id = uuid4()
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    expires_at = now + timedelta(days=expires_in_days)
    if artifact_expiry and artifact_expiry < expires_at:
        expires_at = artifact_expiry
    file_name = artifact.file_name
    session.execute(
        "INSERT INTO analytics_shared_reports_by_token "
        "(token_hash,tenant_id,share_id,download_id,storage_key,file_name,created_at,expires_at,revoked) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (token_hash, tenant_id, share_id, download_id, artifact.storage_key,
         file_name, now, expires_at, False),
    )
    session.execute(
        "INSERT INTO analytics_shared_reports_by_tenant "
        "(tenant_id,share_id,download_id,file_name,created_at,expires_at,revoked,created_by,token_hash) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (tenant_id, share_id, download_id, file_name, now, expires_at,
         False, actor_id, token_hash),
    )
    return {
        "share_id": str(share_id),
        "share_path": f"/v1/analytics/shared-reports/{token}",
        "expires_at": expires_at.isoformat(),
        "warning": "Anyone with this link can access the archived report until it expires or is revoked.",
    }


@router.get("/analytics/shared-reports")
def list_shared_analytics_reports(
    request: Request,
    limit: int = Query(100, ge=1, le=200),
    user=Depends(owner),
):
    tenant_id = UUID(user["tenant_id"])
    rows = request.app.state.cassandra_session.execute(
        "SELECT share_id,download_id,file_name,created_at,expires_at,revoked,created_by "
        "FROM analytics_shared_reports_by_tenant WHERE tenant_id=%s LIMIT %s",
        (tenant_id, limit),
    )
    return {"items": [{
        "share_id": str(row.share_id),
        "download_id": str(row.download_id),
        "file_name": row.file_name,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "expires_at": row.expires_at.isoformat() if row.expires_at else None,
        "revoked": bool(row.revoked),
        "created_by": str(row.created_by) if row.created_by else None,
        "expired": bool(row.expires_at and (
            row.expires_at.replace(tzinfo=timezone.utc) if row.expires_at.tzinfo is None
            else row.expires_at
        ) <= datetime.now(timezone.utc)),
    } for row in rows]}


@router.delete("/analytics/shared-reports/{share_id}")
def revoke_shared_analytics_report(share_id: str, request: Request, user=Depends(owner)):
    try:
        sid = UUID(share_id)
    except ValueError:
        raise HTTPException(400, "Invalid shared report ID")
    tenant_id = UUID(user["tenant_id"])
    session = request.app.state.cassandra_session
    row = session.execute(
        "SELECT token_hash FROM analytics_shared_reports_by_tenant "
        "WHERE tenant_id=%s AND share_id=%s",
        (tenant_id, sid),
    ).one()
    if not row:
        raise HTTPException(404, "Shared report was not found")
    session.execute(
        "UPDATE analytics_shared_reports_by_token SET revoked=true "
        "WHERE token_hash=%s",
        (row.token_hash,),
    )
    session.execute(
        "UPDATE analytics_shared_reports_by_tenant SET revoked=true "
        "WHERE tenant_id=%s AND share_id=%s",
        (tenant_id, sid),
    )
    return {"share_id": share_id, "revoked": True}


@router.get("/analytics/shared-reports/{token}")
def download_shared_analytics_report(token: str, request: Request):
    """Public bearer endpoint. Tokens are stored only as SHA-256 hashes."""
    if not token or len(token) > 128:
        raise HTTPException(404, "Shared report was not found")
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    row = request.app.state.cassandra_session.execute(
        "SELECT storage_key,file_name,expires_at,revoked FROM analytics_shared_reports_by_token "
        "WHERE token_hash=%s",
        (token_hash,),
    ).one()
    if not row or row.revoked:
        raise HTTPException(404, "Shared report was not found")
    expires_at = row.expires_at
    if expires_at is not None and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at and expires_at <= datetime.now(timezone.utc):
        raise HTTPException(410, "Shared report link has expired")
    return _shared_report_file_response(row.storage_key, row.file_name)


@router.get("/analytics/report-delivery-monitor")
def report_delivery_monitor(request: Request, user=Depends(owner)):
    """Owner-only bounded queue and delivery health view; no addresses or secret values."""
    session = request.app.state.cassandra_session
    tenant_id = UUID(user["tenant_id"])
    now = datetime.now(timezone.utc)
    schedules = list(session.execute(
        "SELECT enabled,last_status FROM analytics_report_schedules_by_tenant WHERE tenant_id=%s",
        (tenant_id,),
    ))
    schedule_counts = {"enabled": 0, "paused": 0, "retrying": 0, "failed": 0}
    for schedule in schedules:
        schedule_counts["enabled" if schedule.enabled else "paused"] += 1
        status = str(schedule.last_status or "").casefold()
        if status == "retrying":
            schedule_counts["retrying"] += 1
        elif status == "failed":
            schedule_counts["failed"] += 1

    due_count = 0
    oldest_due = None
    queue_scan_truncated = False
    for shard in range(REPORT_SHARDS):
        due_rows = list(session.execute(
            "SELECT next_run_at FROM analytics_report_schedule_due_by_shard "
            "WHERE shard=%s AND next_run_at <= %s LIMIT %s",
            (shard, now, 100),
        ))
        due_count += len(due_rows)
        if len(due_rows) >= 100:
            queue_scan_truncated = True
        for due_row in due_rows:
            due_at = due_row.next_run_at
            if due_at.tzinfo is None:
                due_at = due_at.replace(tzinfo=timezone.utc)
            if oldest_due is None or due_at < oldest_due:
                oldest_due = due_at

    environment_id = os.getenv("VYTRON_ENVIRONMENT_ID", "default")[:80]
    heartbeat = session.execute(
        "SELECT last_seen_at,last_success_at,last_error_code,processed_count,expired_files_count "
        "FROM analytics_report_worker_heartbeat_by_environment WHERE environment_id=%s",
        (environment_id,),
    ).one()
    poll_seconds = max(5, int(os.getenv("VYTRON_REPORT_POLL_SECONDS", "30")))
    worker_seen_at = getattr(heartbeat, "last_seen_at", None) if heartbeat else None
    if worker_seen_at is not None and worker_seen_at.tzinfo is None:
        worker_seen_at = worker_seen_at.replace(tzinfo=timezone.utc)
    worker_age = max(0, int((now - worker_seen_at).total_seconds())) if worker_seen_at else None
    worker_healthy = worker_age is not None and worker_age <= max(90, poll_seconds * 3)

    recent_failures = 0
    current_month = _report_month(now)
    for offset in range(2):
        month = _month_offset(current_month, -offset)
        run_rows = session.execute(
            "SELECT status,started_at,error_code FROM analytics_report_runs_by_tenant_month "
            "WHERE tenant_id=%s AND run_month=%s LIMIT %s",
            (tenant_id, month, 200),
        )
        for run in run_rows:
            started_at = run.started_at
            if started_at.tzinfo is None:
                started_at = started_at.replace(tzinfo=timezone.utc)
            if started_at >= now - timedelta(days=7) and run.status == "failed":
                recent_failures += 1

    return {
        "generated_at": now.isoformat(),
        "schedules": {
            "total": len(schedules),
            **schedule_counts,
        },
        "queue": {
            "due_backlog": due_count,
            "oldest_due_at": oldest_due.isoformat() if oldest_due else None,
            "lag_seconds": max(0, int((now - oldest_due).total_seconds())) if oldest_due else 0,
            "scan_truncated": queue_scan_truncated,
            "shards_checked": REPORT_SHARDS,
        },
        "worker": {
            "healthy": worker_healthy,
            "last_seen_at": worker_seen_at.isoformat() if worker_seen_at else None,
            "age_seconds": worker_age,
            "last_success_at": getattr(heartbeat, "last_success_at", None).isoformat()
                if heartbeat and getattr(heartbeat, "last_success_at", None) else None,
            "last_error_code": getattr(heartbeat, "last_error_code", None) if heartbeat else None,
            "processed_count": int(getattr(heartbeat, "processed_count", 0) or 0) if heartbeat else 0,
            "expired_files_count": int(getattr(heartbeat, "expired_files_count", 0) or 0) if heartbeat else 0,
            "poll_seconds": poll_seconds,
        },
        "smtp_configured": bool(os.getenv("SMTP_HOST")),
        "recent_failed_runs_7d": recent_failures,
    }


MAX_AGENT_WORKLOAD_EVENTS = 20000
MAX_REVENUE_DEAL_ROWS = 10000
AGENT_WORKLOAD_METRICS = ("outbound_messages", "tasks_created", "deals_created")


@router.get("/analytics/agent-workload")
def analytics_agent_workload(
    request: Request,
    days: int = Query(30, ge=1, le=30),
    user=Depends(current_user),
):
    """Count attributable CRM actions by actor; inbound/system events are not agent work."""
    session = request.app.state.cassandra_session
    tenant_id = UUID(user["tenant_id"])
    today = datetime.now(timezone.utc).date()
    agents = {}
    unattributed = {metric: 0 for metric in AGENT_WORKLOAD_METRICS}
    scanned = 0

    for offset in range(days):
        day = today - timedelta(days=offset)
        for metric in AGENT_WORKLOAD_METRICS:
            remaining = MAX_AGENT_WORKLOAD_EVENTS - scanned
            if remaining <= 0:
                raise HTTPException(
                    413,
                    "Agent workload exceeds the 20,000-event scan budget; narrow the date range",
                )
            rows = list(session.execute(
                "SELECT actor_id,event_type FROM analytics_events_by_tenant_day "
                "WHERE tenant_id=%s AND metric_day=%s AND metric=%s LIMIT %s",
                (tenant_id,day,metric,remaining + 1),
            ))
            if len(rows) > remaining:
                raise HTTPException(
                    413,
                    "Agent workload exceeds the 20,000-event scan budget; narrow the date range",
                )
            scanned += len(rows)
            for row in rows:
                actor_id = getattr(row,"actor_id",None)
                if actor_id is None:
                    unattributed[metric] += 1
                    continue
                key = str(actor_id)
                aggregate = agents.setdefault(
                    key, {"actor_id": key, **{name: 0 for name in AGENT_WORKLOAD_METRICS}}
                )
                aggregate[metric] += 1

    results = []
    for item in agents.values():
        item["total_actions"] = sum(item[metric] for metric in AGENT_WORKLOAD_METRICS)
        results.append(item)
    results.sort(key=lambda item: (-item["total_actions"], item["actor_id"]))
    return {
        "days": days,
        "timezone": "UTC",
        "metric_definitions": {
            "outbound_messages": "Outbound message records attributed to an actor",
            "tasks_created": "Task records created by an actor",
            "deals_created": "Deal records created by an actor",
        },
        "agents": results[:50],
        "unattributed_events": unattributed,
        "scanned_events": scanned,
        "note": (
            "This is an activity count, not an employee productivity score. It excludes inbound "
            "messages and events without an actor ID. Historical actions before instrumentation "
            "are not inferred; deleted users may appear as actor IDs."
        ),
    }


@router.get("/analytics/revenue")
def analytics_revenue(
    request: Request,
    limit: int = Query(10000, ge=1, le=MAX_REVENUE_DEAL_ROWS),
    user=Depends(current_user),
):
    """Current CRM opportunity snapshot grouped by currency; not accounting revenue."""
    session = request.app.state.cassandra_session
    tenant_id = UUID(user["tenant_id"])
    rows = list(session.execute(
        "SELECT deal_id,value,currency,status,stage FROM deals_by_tenant "
        "WHERE tenant_id=%s LIMIT %s",
        (tenant_id,limit + 1),
    ))
    if len(rows) > limit:
        raise HTTPException(
            413,
            "Revenue snapshot exceeds the deal scan budget; reduce the requested row limit",
        )

    currencies = {}
    skipped_values = 0
    for row in rows:
        currency = str(getattr(row,"currency",None) or "UNSPECIFIED").upper()[:12]
        bucket = currencies.setdefault(
            currency,
            {
                "currency": currency,
                "won_deal_count": 0,
                "open_deal_count": 0,
                "lost_deal_count": 0,
                "won_deal_value": Decimal("0"),
                "open_pipeline_value": Decimal("0"),
                "lost_deal_value": Decimal("0"),
            },
        )
        raw_value = getattr(row,"value",None)
        try:
            value = Decimal(str(raw_value)) if raw_value is not None else Decimal("0")
            if not value.is_finite():
                raise InvalidOperation
        except (InvalidOperation, ValueError, TypeError):
            skipped_values += 1
            value = Decimal("0")

        state = " ".join(
            str(getattr(row,field,None) or "").casefold().replace("_"," ").split()
            for field in ("status","stage")
        )
        if "won" in state or "closed won" in state:
            bucket["won_deal_count"] += 1
            bucket["won_deal_value"] += value
        elif "lost" in state or "closed lost" in state:
            bucket["lost_deal_count"] += 1
            bucket["lost_deal_value"] += value
        else:
            bucket["open_deal_count"] += 1
            bucket["open_pipeline_value"] += value

    output = []
    for item in currencies.values():
        for field in ("won_deal_value","open_pipeline_value","lost_deal_value"):
            item[field] = str(item[field].quantize(Decimal("0.01")))
        output.append(item)
    output.sort(key=lambda item: item["currency"])
    return {
        "as_of": datetime.now(timezone.utc).isoformat(),
        "source": "deals_by_tenant",
        "currency_groups": output,
        "deal_count": len(rows),
        "skipped_invalid_values": skipped_values,
        "note": (
            "This is a current CRM deal-value snapshot, not recognized accounting revenue or "
            "cash collected. Won value is based on deal status or stage containing 'won'; open "
            "pipeline excludes won and lost deals. Values are never summed across currencies."
        ),
    }
