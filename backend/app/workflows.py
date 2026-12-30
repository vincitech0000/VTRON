import json
from datetime import datetime, timezone
from uuid import UUID, uuid4, uuid1
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from .auth import current_user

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
    trigger_type: str=Field(pattern="^(manual|contact.created|contact.updated|conversation.created|conversation.resolved|deal.stage_changed|task.overdue|campaign.completed|schedule)$")
    trigger_config: dict=Field(default_factory=dict)
    steps: list[dict]=Field(min_length=1,max_length=50)
class WorkflowUpdate(BaseModel):
    name: str|None=Field(default=None,min_length=2,max_length=160)
    description: str|None=Field(default=None,max_length=2000)
    trigger_type: str|None=Field(default=None,pattern="^(manual|contact.created|contact.updated|conversation.created|conversation.resolved|deal.stage_changed|task.overdue|campaign.completed|schedule)$")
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
    row=s.execute("SELECT status,steps_json FROM workflows_by_tenant WHERE tenant_id=%s AND workflow_id=%s",(tid,wid)).one()
    if not row: raise HTTPException(404,"Workflow not found")
    if row.status=="published": return {"workflow_id":workflow_id,"status":"published"}
    steps=_json(row.steps_json); _validate_steps(steps)
    s.execute("UPDATE workflows_by_tenant SET status=%s,updated_at=%s WHERE tenant_id=%s AND workflow_id=%s",("published",datetime.now(timezone.utc),tid,wid))
    return {"workflow_id":workflow_id,"status":"published"}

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
    producer=getattr(request.app.state,"kafka_producer",None)
    if producer is None:
        raise HTTPException(503,"Kafka workflow queue is not configured")
    run_id=uuid1(); now=datetime.now(timezone.utc); run_payload=payload or {}
    s.execute("INSERT INTO workflow_runs_by_workflow (tenant_id,workflow_id,run_id,status,trigger_source,payload_json,workflow_version,started_at,finished_at,error_text) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",(tid,wid,run_id,"queued","manual",json.dumps(run_payload),row.version,now,None,None))
    event={"kind":"manual_run","tenant_id":str(tid),"workflow_id":str(wid),"run_id":str(run_id),"workflow_version":row.version,"payload":run_payload,"actor_id":user["user_id"]}
    try:
        producer.send("vytron.workflow.events",key=str(run_id),value=event).get(timeout=10)
    except Exception as exc:
        s.execute("UPDATE workflow_runs_by_workflow SET status=%s,finished_at=%s,error_text=%s WHERE tenant_id=%s AND workflow_id=%s AND run_id=%s",("failed",datetime.now(timezone.utc),"Kafka publish failed",tid,wid,run_id))
        raise HTTPException(503,"Could not publish workflow run to Kafka") from exc
    return {"run_id":str(run_id),"workflow_id":workflow_id,"status":"queued","message":"Workflow run published to Kafka."}

@router.get("/workflows/{workflow_id}/runs")
def list_workflow_runs(workflow_id:str,request:Request,user=Depends(current_user)):
    try: wid=UUID(workflow_id)
    except ValueError: raise HTTPException(400,"Invalid workflow id")
    rows=_session(request).execute("SELECT run_id,status,trigger_source,payload_json,workflow_version,started_at,finished_at,error_text FROM workflow_runs_by_workflow WHERE tenant_id=%s AND workflow_id=%s LIMIT 100",(_tenant(user),wid))
    return {"items":[{"run_id":str(r.run_id),"status":r.status,"trigger_source":r.trigger_source,"payload":_json(r.payload_json),"workflow_version":r.workflow_version,"started_at":str(r.started_at),"finished_at":str(r.finished_at) if r.finished_at else None,"error":r.error_text} for r in rows]}
