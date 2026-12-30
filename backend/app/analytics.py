from datetime import datetime, timedelta, timezone
from uuid import UUID
from fastapi import APIRouter, Depends, Query, Request
from .auth import current_user

router=APIRouter()
METRICS={
 "contacts_created":"Contacts created",
 "deals_created":"Deals created",
 "tasks_created":"Tasks created",
 "conversations_created":"Conversations created",
 "inbound_messages":"Inbound messages",
 "outbound_messages":"Outbound message records",
 "campaigns_created":"Campaigns created",
 "campaigns_scheduled":"Campaigns scheduled",
}


@router.get("/analytics/overview")
def analytics_overview(
    request:Request,
    days:int=Query(7,ge=1,le=30),
    user=Depends(current_user),
):
    session=request.app.state.cassandra_session
    tenant_id=UUID(user["tenant_id"])
    today=datetime.now(timezone.utc).date()
    series=[]
    totals={key:0 for key in METRICS}
    for offset in reversed(range(days)):
        day=today-timedelta(days=offset)
        values={}
        for metric in METRICS:
            row=session.execute(
                "SELECT COUNT(*) AS total FROM analytics_events_by_tenant_day WHERE tenant_id=%s AND metric_day=%s AND metric=%s",
                (tenant_id,day,metric),
            ).one()
            count=int(getattr(row,"total",0) or 0) if row else 0
            values[metric]=count
            totals[metric]+=count
        series.append({"date":day.isoformat(),**values})
    return {
        "timezone":"UTC",
        "days":days,
        "totals":totals,
        "labels":METRICS,
        "series":series,
        "note":"Metrics include events recorded after analytics instrumentation was enabled; older history is not inferred.",
    }
