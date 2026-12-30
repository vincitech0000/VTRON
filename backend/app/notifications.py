from datetime import datetime, timezone
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from .auth import current_user

router=APIRouter()


@router.get("/notifications")
def list_notifications(request:Request,limit:int=Query(50,ge=1,le=100),user=Depends(current_user)):
    tenant_id,user_id=UUID(user["tenant_id"]),UUID(user["user_id"])
    rows=request.app.state.cassandra_session.execute(
        "SELECT notification_id,created_at,title,body,read_at FROM notifications_by_tenant WHERE tenant_id=%s AND user_id=%s LIMIT %s",
        (tenant_id,user_id,limit),
    )
    items=[]
    for row in rows:
        items.append({
            "notification_id":str(row.notification_id),
            "created_at":row.created_at.isoformat() if row.created_at else None,
            "title":row.title,
            "body":row.body,
            "read_at":row.read_at.isoformat() if row.read_at else None,
        })
    return {"items":items}


@router.post("/notifications/{notification_id}/read")
def mark_notification_read(notification_id:str,request:Request,user=Depends(current_user)):
    try: nid=UUID(notification_id)
    except ValueError: raise HTTPException(400,"Invalid notification id")
    tenant_id,user_id=UUID(user["tenant_id"]),UUID(user["user_id"])
    session=request.app.state.cassandra_session
    row=session.execute(
        "SELECT created_at FROM notifications_by_id WHERE tenant_id=%s AND user_id=%s AND notification_id=%s",
        (tenant_id,user_id,nid),
    ).one()
    if not row: raise HTTPException(404,"Notification not found")
    now=datetime.now(timezone.utc)
    session.execute(
        "UPDATE notifications_by_tenant SET read_at=%s WHERE tenant_id=%s AND user_id=%s AND created_at=%s AND notification_id=%s",
        (now,tenant_id,user_id,row.created_at,nid),
    )
    session.execute(
        "UPDATE notifications_by_id SET read_at=%s WHERE tenant_id=%s AND user_id=%s AND notification_id=%s",
        (now,tenant_id,user_id,nid),
    )
    return {"notification_id":notification_id,"read_at":now.isoformat()}
