"""Tenant-scoped, read-only operations view for durable campaign send attempts.

The endpoint deliberately omits provider idempotency keys and recipient data.
It never retries or changes a provider attempt.
"""
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from .auth import workspace_admin

router = APIRouter()


def list_dispatch_attempts(session, tenant_id: UUID, dispatch_id: UUID, limit: int = 50):
    if not 1 <= limit <= 200:
        raise ValueError("limit must be between 1 and 200")
    rows = session.execute(
        "SELECT attempt_number,provider,state,started_at,finished_at,"
        "provider_message_id,error_code FROM campaign_dispatch_attempts_by_dispatch "
        "WHERE tenant_id=%s AND dispatch_id=%s LIMIT %s",
        (tenant_id, dispatch_id, limit),
    )
    items = []
    for row in rows:
        item = {}
        for field in (
            "attempt_number", "provider", "state", "started_at",
            "finished_at", "provider_message_id", "error_code",
        ):
            value = getattr(row, field, None)
            if isinstance(value, datetime):
                value = value.isoformat()
            item[field] = value
        items.append(item)
    return {"dispatch_id": str(dispatch_id), "items": items}


@router.get("/campaign-provider-attempts/{dispatch_id}")
def get_campaign_provider_attempts(
    dispatch_id: str,
    request: Request,
    limit: int = Query(50, ge=1, le=200),
    user=Depends(workspace_admin),
):
    try:
        parsed_dispatch_id = UUID(dispatch_id)
    except (TypeError, ValueError):
        raise HTTPException(400, "Invalid dispatch id")
    return list_dispatch_attempts(
        request.app.state.cassandra_session,
        UUID(user["tenant_id"]),
        parsed_dispatch_id,
        limit,
    )
