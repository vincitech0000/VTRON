import csv
import io
import json
from datetime import date, datetime, timedelta, timezone
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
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
        for metric in METRICS:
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
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/analytics/dashboard-preferences")
def get_dashboard_preferences(request: Request, user=Depends(current_user)):
    session = request.app.state.cassandra_session
    tenant_id = UUID(user["tenant_id"])
    row = session.execute(
        "SELECT widgets_json,updated_at FROM analytics_dashboard_preferences_by_tenant "
        "WHERE tenant_id=%s",
        (tenant_id,),
    ).one()
    if not row:
        return {"widgets": ["workspace_activity", "campaign_delivery", "customer_lifecycle"]}
    try:
        widgets = json.loads(row.widgets_json or "[]")
    except (TypeError, ValueError):
        widgets = ["workspace_activity", "campaign_delivery", "customer_lifecycle"]
    return {"widgets": [item for item in widgets if item in DASHBOARD_WIDGETS]}


@router.put("/analytics/dashboard-preferences")
def update_dashboard_preferences(
    request: Request,
    body: dict,
    user=Depends(owner),
):
    widgets = body.get("widgets")
    if not isinstance(widgets, list) or not widgets or len(widgets) > len(DASHBOARD_WIDGETS):
        raise HTTPException(422, "widgets must be a non-empty list of supported dashboard widgets")
    if any(not isinstance(item, str) or item not in DASHBOARD_WIDGETS for item in widgets):
        raise HTTPException(422, "widgets contains an unsupported dashboard widget")
    if len(set(widgets)) != len(widgets):
        raise HTTPException(422, "widgets must not contain duplicates")
    tenant_id = UUID(user["tenant_id"])
    request.app.state.cassandra_session.execute(
        "INSERT INTO analytics_dashboard_preferences_by_tenant "
        "(tenant_id,widgets_json,updated_by,updated_at) VALUES (%s,%s,%s,%s)",
        (tenant_id, json.dumps(widgets), UUID(user["user_id"]), datetime.now(timezone.utc)),
    )
    return {"widgets": widgets, "saved": True}
