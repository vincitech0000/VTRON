from datetime import datetime, timedelta, timezone
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from .auth import current_user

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
