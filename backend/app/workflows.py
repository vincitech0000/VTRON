import json
import os
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4, uuid1
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from .auth import current_user, owner
from .workflow_events import enqueue_workflow_event

router=APIRouter()

def _tenant(user): return UUID(user["tenant_id"])
def _session(request): return request.app.state.cassandra_session
def _json(value):
    if isinstance(value,str):
        try: return json.loads(value)
        except Exception: return value
    return value

class WorkflowCreate(BaseModel):
    name: str=Field(min_length=2,max_length=160)
    description: str|None=Field(default=None,max_length=2000)
    trigger_type: str=Field(pattern="^(manual|contact.created|contact.updated|conversation.created|conversation.resolved|deal.stage_changed|task.overdue|scheduled)$")
    trigger_config: dict=Field(default_factory=dict)
    steps: list[dict]=Field(min_length=1,max_length=50)
class WorkflowUpdate(BaseModel):
    name: str|None=Field(default=None,min_length=2,max_length=160)
    description: str|None=Field(default=None,max_length=2000)
    trigger_type: str|None=Field(default=None,pattern="^(manual|contact.created|contact.updated|conversation.created|conversation.resolved|deal.stage_changed|task.overdue|scheduled)$")
    trigger_config: dict|None=None
    steps: list[dict]|None=Field(default=None,min_length=1,max_length=50)

def _validate_steps(steps, nested=False):
    allowed={"create_task","add_tag","send_notification","wait","condition"}
    for i,step in enumerate(steps):
        if not isinstance(step,dict) or step.get("type") not in allowed:
            raise HTTPException(422,f"Unsupported workflow step at index {i}")
        if step["type"]=="wait":
            seconds=step.get("seconds")
            if nested:
                raise HTTPException(422,"Wait steps are only allowed at the top workflow level")
            if not isinstance(seconds,int) or seconds<1 or seconds>2592000:
                raise HTTPException(422,f"Invalid wait duration at step {i}")
        if step["type"]=="condition":
            for branch in ("then_steps","else_steps"):
                branch_steps=step.get(branch,[])
                if not isinstance(branch_steps,list):
                    raise HTTPException(422,f"{branch} must be a list at step {i}")
                _validate_steps(branch_steps,nested=True)

@router.get("/workflows")
def list_workflows(request:Request,user=Depends(current_user)):
    rows=_session(request).execute("SELECT workflow_id,name,description,status,trigger_type,trigger_config_json,steps_json,version,created_at,updated_at FROM workflows_by_tenant WHERE tenant_id=%s LIMIT 500",(_tenant(user),))
    items=[]
    for row in rows:
        items.append({"workflow_id":str(row.workflow_id),"name":row.name,"description":row.description,"status":row.status,"trigger_type":row.trigger_type,"trigger_config":_json(row.trigger_config_json),"steps":_json(row.steps_json),"version":row.version,"created_at":str(row.created_at),"updated_at":str(row.updated_at)})
    return {"items":items}

@router.post("/workflows",status_code=201)
def create_workflow(body:WorkflowCreate,request:Request,user=Depends(current_user)):
    _validate_steps(body.steps)
    wid=uuid4(); now=datetime.now(timezone.utc)
    _session(request).execute("INSERT INTO workflows_by_tenant (tenant_id,workflow_id,name,description,status,trigger_type,trigger_config_json,steps_json,version,created_at,updated_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",(_tenant(user),wid,body.name,body.description,"draft",body.trigger_type,json.dumps(body.trigger_config),json.dumps(body.steps),1,now,now))
    return {"workflow_id":str(wid),"status":"draft","version":1}

@router.get("/workflows/{workflow_id}")
def get_workflow(workflow_id:str,request:Request,user=Depends(current_user)):
    try: wid=UUID(workflow_id)
    except ValueError: raise HTTPException(400,"Invalid workflow id")
    row=_session(request).execute("SELECT workflow_id,name,description,status,trigger_type,trigger_config_json,steps_json,version,created_at,updated_at FROM workflows_by_tenant WHERE tenant_id=%s AND workflow_id=%s",(_tenant(user),wid)).one()
    if not row: raise HTTPException(404,"Workflow not found")
    return {"workflow_id":str(row.workflow_id),"name":row.name,"description":row.description,"status":row.status,"trigger_type":row.trigger_type,"trigger_config":_json(row.trigger_config_json),"steps":_json(row.steps_json),"version":row.version,"created_at":str(row.created_at),"updated_at":str(row.updated_at)}

@router.patch("/workflows/{workflow_id}")
def update_workflow(workflow_id:str,body:WorkflowUpdate,request:Request,user=Depends(current_user)):
    try: wid=UUID(workflow_id)
    except ValueError: raise HTTPException(400,"Invalid workflow id")
    s=_session(request); tid=_tenant(user)
    old=s.execute("SELECT status,version FROM workflows_by_tenant WHERE tenant_id=%s AND workflow_id=%s",(tid,wid)).one()
    if not old: raise HTTPException(404,"Workflow not found")
    if old.status=="published": raise HTTPException(409,"Unpublish workflow before editing")
    data=body.model_dump(exclude_unset=True)
    if not data: raise HTTPException(422,"No update fields supplied")
    if "steps" in data: _validate_steps(data["steps"])
    fields={"name":"name","description":"description","trigger_type":"trigger_type","trigger_config":"trigger_config_json","steps":"steps_json"}
    assignments=[]; values=[]
    for key,value in data.items():
        col=fields[key]
        if key in ("trigger_config","steps"): value=json.dumps(value)
        assignments.append(col+"=%s"); values.append(value)
    now=datetime.now(timezone.utc); assignments.extend(["version=%s","updated_at=%s"]); values.extend([old.version+1,now,tid,wid])
    s.execute("UPDATE workflows_by_tenant SET "+",".join(assignments)+" WHERE tenant_id=%s AND workflow_id=%s",tuple(values))
    return {"workflow_id":workflow_id,"status":"draft","version":old.version+1}

@router.post("/workflows/{workflow_id}/publish")
def publish_workflow(workflow_id:str,request:Request,user=Depends(current_user)):
    try: wid=UUID(workflow_id)
    except ValueError: raise HTTPException(400,"Invalid workflow id")
    s=_session(request); tid=_tenant(user)
    row=s.execute("SELECT name,description,status,trigger_type,trigger_config_json,steps_json,version FROM workflows_by_tenant WHERE tenant_id=%s AND workflow_id=%s",(tid,wid)).one()
    if not row: raise HTTPException(404,"Workflow not found")
    if row.status=="published": return {"workflow_id":workflow_id,"status":"published","version":row.version}
    steps=_json(row.steps_json); _validate_steps(steps)
    snapshot={"name":row.name,"description":row.description,"trigger_type":row.trigger_type,"trigger_config":_json(row.trigger_config_json),"steps":steps}
    now=datetime.now(timezone.utc)
    s.execute("INSERT INTO workflow_versions_by_tenant (tenant_id,workflow_id,version,snapshot_json,published_at) VALUES (%s,%s,%s,%s,%s)",(tid,wid,row.version,json.dumps(snapshot),now))
    s.execute("UPDATE workflows_by_tenant SET status=%s,updated_at=%s WHERE tenant_id=%s AND workflow_id=%s",("published",now,tid,wid))
    if row.trigger_type == "scheduled":
        config = _json(row.trigger_config_json)
        try:
            interval = int((config or {}).get("interval_minutes", 1440))
        except (TypeError, ValueError):
            raise HTTPException(422, "scheduled interval_minutes must be an integer")
        if interval < 15 or interval > 43200:
            raise HTTPException(422, "scheduled interval_minutes must be between 15 and 43200")
        due_at = now + timedelta(minutes=interval)
        s.execute(
            "INSERT INTO workflow_schedule_due_by_shard (shard,due_at,tenant_id,workflow_id,version,interval_minutes) VALUES (%s,%s,%s,%s,%s,%s)",
            (tid.int % 16,due_at,tid,wid,row.version,interval),
        )
    return {"workflow_id":workflow_id,"status":"published","version":row.version}

@router.post("/workflows/{workflow_id}/unpublish")
def unpublish_workflow(workflow_id:str,request:Request,user=Depends(current_user)):
    try: wid=UUID(workflow_id)
    except ValueError: raise HTTPException(400,"Invalid workflow id")
    s=_session(request); tid=_tenant(user)
    row=s.execute("SELECT workflow_id FROM workflows_by_tenant WHERE tenant_id=%s AND workflow_id=%s",(tid,wid)).one()
    if not row: raise HTTPException(404,"Workflow not found")
    s.execute("UPDATE workflows_by_tenant SET status=%s,updated_at=%s WHERE tenant_id=%s AND workflow_id=%s",("draft",datetime.now(timezone.utc),tid,wid))
    return {"workflow_id":workflow_id,"status":"draft"}

@router.post("/workflows/{workflow_id}/run",status_code=202)
def run_workflow(workflow_id:str,request:Request,payload:dict|None=None,user=Depends(current_user)):
    try: wid=UUID(workflow_id)
    except ValueError: raise HTTPException(400,"Invalid workflow id")
    s=_session(request); tid=_tenant(user)
    row=s.execute("SELECT status,version FROM workflows_by_tenant WHERE tenant_id=%s AND workflow_id=%s",(tid,wid)).one()
    if not row: raise HTTPException(404,"Workflow not found")
    if row.status!="published": raise HTTPException(409,"Only published workflows can run")
    run_id=uuid1(); now=datetime.now(timezone.utc); run_payload=payload or {}
    s.execute("INSERT INTO workflow_runs_by_workflow (tenant_id,workflow_id,run_id,status,trigger_source,payload_json,workflow_version,started_at,finished_at,error_text) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",(tid,wid,run_id,"queued","manual",json.dumps(run_payload),row.version,now,None,None))
    event={"kind":"manual_run","tenant_id":str(tid),"workflow_id":str(wid),"run_id":str(run_id),"workflow_version":row.version,"payload":run_payload,"actor_id":user["user_id"]}
    enqueue_workflow_event(s,tid,event,f"manual:{tid}:{run_id}",now)
    return {"run_id":str(run_id),"workflow_id":workflow_id,"status":"queued","message":"Workflow run queued durably for Kafka delivery."}

@router.get("/workflows/{workflow_id}/runs")
def list_workflow_runs(workflow_id:str,request:Request,user=Depends(current_user)):
    try: wid=UUID(workflow_id)
    except ValueError: raise HTTPException(400,"Invalid workflow id")
    rows=_session(request).execute("SELECT run_id,status,trigger_source,payload_json,workflow_version,started_at,finished_at,error_text FROM workflow_runs_by_workflow WHERE tenant_id=%s AND workflow_id=%s LIMIT 100",(_tenant(user),wid))
    return {"items":[{"run_id":str(r.run_id),"status":r.status,"trigger_source":r.trigger_source,"payload":_json(r.payload_json),"workflow_version":r.workflow_version,"started_at":str(r.started_at),"finished_at":str(r.finished_at) if r.finished_at else None,"error":r.error_text} for r in rows]}


def _run_ids(workflow_id: str, run_id: str):
    try:
        return UUID(workflow_id), UUID(run_id)
    except ValueError:
        raise HTTPException(400, "Invalid workflow or run id")


def _load_run(session, tenant_id, workflow_id, run_id):
    row=session.execute(
        "SELECT run_id,status,trigger_source,payload_json,workflow_version,started_at,finished_at,error_text FROM workflow_runs_by_workflow WHERE tenant_id=%s AND workflow_id=%s AND run_id=%s",
        (tenant_id,workflow_id,run_id),
    ).one()
    if not row: raise HTTPException(404,"Workflow run not found")
    return row


@router.post("/workflows/{workflow_id}/runs/{run_id}/pause")
def pause_workflow_run(workflow_id:str,run_id:str,request:Request,user=Depends(owner)):
    wid,rid=_run_ids(workflow_id,run_id); s=_session(request); tid=_tenant(user)
    row=_load_run(s,tid,wid,rid)
    if row.status not in ("queued","running","waiting"):
        raise HTTPException(409,"Only queued, running or waiting runs can be paused")
    state=s.execute("SELECT status FROM workflow_run_state_by_id WHERE tenant_id=%s AND run_id=%s",(tid,rid)).one()
    if state:
        s.execute("UPDATE workflow_run_state_by_id SET status=%s,updated_at=%s WHERE tenant_id=%s AND run_id=%s",("paused",datetime.now(timezone.utc),tid,rid))
    s.execute("UPDATE workflow_runs_by_workflow SET status=%s,error_text=%s WHERE tenant_id=%s AND workflow_id=%s AND run_id=%s",("paused",None,tid,wid,rid))
    return {"run_id":run_id,"status":"paused"}


@router.post("/workflows/{workflow_id}/runs/{run_id}/resume",status_code=202)
def resume_workflow_run(workflow_id:str,run_id:str,request:Request,user=Depends(owner)):
    wid,rid=_run_ids(workflow_id,run_id); s=_session(request); tid=_tenant(user)
    row=_load_run(s,tid,wid,rid)
    if row.status!="paused": raise HTTPException(409,"Only paused runs can be resumed")
    state=s.execute("SELECT step_index,payload_json,actor_id FROM workflow_run_state_by_id WHERE tenant_id=%s AND run_id=%s",(tid,rid)).one()
    now=datetime.now(timezone.utc)
    if state:
        s.execute("UPDATE workflow_run_state_by_id SET status=%s,updated_at=%s WHERE tenant_id=%s AND run_id=%s",("queued",now,tid,rid))
    s.execute("UPDATE workflow_runs_by_workflow SET status=%s,finished_at=%s,error_text=%s WHERE tenant_id=%s AND workflow_id=%s AND run_id=%s",("queued",None,None,tid,wid,rid))
    event={"kind":"manual_run","tenant_id":str(tid),"workflow_id":str(wid),"run_id":str(rid),"workflow_version":row.workflow_version,"payload":_json(state.payload_json) if state else _json(row.payload_json),"actor_id":str(state.actor_id) if state and state.actor_id else None}
    enqueue_workflow_event(s,tid,event,f"resume:{tid}:{rid}:{now.isoformat()}",now)
    return {"run_id":run_id,"status":"queued"}


@router.post("/workflows/{workflow_id}/runs/{run_id}/cancel")
def cancel_workflow_run(workflow_id:str,run_id:str,request:Request,user=Depends(owner)):
    wid,rid=_run_ids(workflow_id,run_id); s=_session(request); tid=_tenant(user)
    row=_load_run(s,tid,wid,rid)
    if row.status in ("completed","failed","cancelled"):
        raise HTTPException(409,"Run is already terminal")
    now=datetime.now(timezone.utc)
    s.execute("UPDATE workflow_run_state_by_id SET status=%s,updated_at=%s,error_text=%s WHERE tenant_id=%s AND run_id=%s",("cancelled",now,"Cancelled by workspace owner",tid,rid))
    s.execute("UPDATE workflow_runs_by_workflow SET status=%s,finished_at=%s,error_text=%s WHERE tenant_id=%s AND workflow_id=%s AND run_id=%s",("cancelled",now,"Cancelled by workspace owner",tid,wid,rid))
    return {"run_id":run_id,"status":"cancelled"}


@router.post("/workflows/{workflow_id}/runs/{run_id}/retry",status_code=202)
def retry_workflow_run(workflow_id:str,run_id:str,request:Request,user=Depends(owner)):
    wid,rid=_run_ids(workflow_id,run_id); s=_session(request); tid=_tenant(user)
    row=_load_run(s,tid,wid,rid)
    if row.status!="failed": raise HTTPException(409,"Only failed runs can be retried")
    state=s.execute("SELECT step_index,payload_json,actor_id FROM workflow_run_state_by_id WHERE tenant_id=%s AND run_id=%s",(tid,rid)).one()
    if not state: raise HTTPException(409,"Run state is unavailable; cannot safely retry")
    now=datetime.now(timezone.utc)
    s.execute("UPDATE workflow_run_state_by_id SET status=%s,attempts=%s,updated_at=%s,error_text=%s WHERE tenant_id=%s AND run_id=%s",("queued",0,now,None,tid,rid))
    s.execute("UPDATE workflow_runs_by_workflow SET status=%s,finished_at=%s,error_text=%s WHERE tenant_id=%s AND workflow_id=%s AND run_id=%s",("queued",None,None,tid,wid,rid))
    event={"kind":"manual_run","tenant_id":str(tid),"workflow_id":str(wid),"run_id":str(rid),"workflow_version":row.workflow_version,"payload":_json(state.payload_json),"actor_id":str(state.actor_id) if state.actor_id else None}
    enqueue_workflow_event(s,tid,event,f"retry:{tid}:{rid}:{now.isoformat()}",now)
    dead_letter = s.execute(
        "SELECT retry_count FROM workflow_dead_letters_by_tenant WHERE tenant_id=%s AND run_id=%s",
        (tid,rid),
    ).one()
    retry_count = int(dead_letter.retry_count or 0) + 1 if dead_letter else 1
    s.execute(
        "UPDATE workflow_dead_letters_by_tenant SET status=%s,retry_count=%s,resolved_at=%s WHERE tenant_id=%s AND run_id=%s",
        ("requeued",retry_count,None,tid,rid),
    )
    return {"run_id":run_id,"status":"queued","resumes_from_step":int(state.step_index or 0)}


@router.get("/workflow-dead-letters")
def list_workflow_dead_letters(request:Request,limit:int=Query(100,ge=1,le=500),user=Depends(owner)):
    tid=_tenant(user)
    rows=_session(request).execute(
        "SELECT run_id,workflow_id,failed_at,trigger_source,attempts,error_text,payload_json,status,retry_count,resolved_at "
        "FROM workflow_dead_letters_by_tenant WHERE tenant_id=%s LIMIT %s",(tid,limit)
    )
    return {"items":[{"run_id":str(r.run_id),"workflow_id":str(r.workflow_id),
        "failed_at":r.failed_at.isoformat() if r.failed_at else None,"trigger_source":r.trigger_source,
        "attempts":r.attempts,"error":r.error_text,"payload":_json(r.payload_json),
        "status":r.status,"retry_count":r.retry_count,"resolved_at":r.resolved_at.isoformat() if r.resolved_at else None}
        for r in rows]}



@router.get("/workflow-worker-status")
def workflow_worker_status(request:Request,user=Depends(owner)):
    """Expose the workflow scheduler lease and heartbeat to workspace owners."""
    session=_session(request)
    environment_id=os.getenv("VYTRON_ENVIRONMENT_ID","default")[:80]
    heartbeat=session.execute(
        "SELECT worker_id,last_seen_at,last_success_at,last_error_code "
        "FROM workflow_worker_heartbeat_by_environment WHERE environment_id=%s",
        (environment_id,),
    ).one()
    lease=session.execute(
        "SELECT worker_id,lease_until,updated_at FROM workflow_scheduler_leases_by_name WHERE lease_name=%s",
        ("workflow-scheduler",),
    ).one()
    now=datetime.now(timezone.utc)
    stale_after=min(max(int(os.getenv("VYTRON_WORKFLOW_HEARTBEAT_STALE_SECONDS","60")),15),600)

    last_seen=getattr(heartbeat,"last_seen_at",None) if heartbeat else None
    if last_seen and last_seen.tzinfo is None:
        last_seen=last_seen.replace(tzinfo=timezone.utc)
    lease_until=getattr(lease,"lease_until",None) if lease else None
    if lease_until and lease_until.tzinfo is None:
        lease_until=lease_until.replace(tzinfo=timezone.utc)

    age_seconds=(now-last_seen).total_seconds() if last_seen else None
    heartbeat_fresh=age_seconds is not None and age_seconds <= stale_after
    lease_active=lease_until is not None and lease_until > now
    error_code=getattr(heartbeat,"last_error_code",None) if heartbeat else None
    healthy=heartbeat_fresh and lease_active and not error_code
    return {
        "status":"ready" if healthy else "degraded",
        "environment_id":environment_id,
        "heartbeat":{
            "worker_id":getattr(heartbeat,"worker_id",None) if heartbeat else None,
            "last_seen_at":last_seen.isoformat() if last_seen else None,
            "last_success_at":getattr(heartbeat,"last_success_at",None).isoformat()
                if heartbeat and getattr(heartbeat,"last_success_at",None) else None,
            "age_seconds":round(age_seconds,1) if age_seconds is not None else None,
            "stale_after_seconds":stale_after,
            "last_error_code":error_code,
            "fresh":heartbeat_fresh,
        },
        "scheduler_lease":{
            "worker_id":getattr(lease,"worker_id",None) if lease else None,
            "lease_until":lease_until.isoformat() if lease_until else None,
            "updated_at":getattr(lease,"updated_at",None).isoformat()
                if lease and getattr(lease,"updated_at",None) else None,
            "active":lease_active,
        },
        "checked_at":now.isoformat(),
    }
