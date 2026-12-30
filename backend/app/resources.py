import json
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from uuid import UUID, uuid4
from fastapi import APIRouter, Depends, HTTPException, Request, Query
from pydantic import BaseModel, Field
from .auth import current_user, owner

router=APIRouter()
JSON_FIELDS={"custom_fields","audience_json","content_json","stages_json","options_json","checklist_json","dependencies_json","notifications_json","recurrence_json","trigger_config_json","conditions_json","actions_json","metadata_json"}
RESOURCE={
 "contacts":("contacts_by_tenant","contact_id",{"full_name","email","phone","status","tags","custom_fields"}),
 "deals":("deals_by_tenant","deal_id",{"title","contact_id","pipeline","stage","value","currency","status"}),
 "tasks":("tasks_by_tenant","task_id",{"title","description","assignee_id","due_at","priority","status","contact_id"}),
 "campaigns":("campaigns_by_tenant","campaign_id",{"name","channel","status","audience_json","content_json","scheduled_at"}),
 "templates":("templates_by_tenant","template_id",{"name","channel","category","body","status"}),
 "tags":("tags_by_tenant","tag_id",{"name","color"}),
 "task_templates":("task_templates_by_tenant","task_template_id",{"name","category","description","priority","default_assignee_id","due_in_minutes","checklist_json","dependencies_json","notifications_json","recurrence_json","trigger_config_json","approval_required","metadata_json"}),
 "canned_replies":("canned_replies_by_tenant","reply_id",{"title","body","shortcut","category"}),
 "custom_fields":("custom_fields_by_tenant","field_id",{"name","field_type","required","options_json","visibility"}),
 "pipelines":("pipelines_by_tenant","pipeline_id",{"name","stages_json","is_default"}),
 "automations":("automations_by_tenant","automation_id",{"name","trigger_type","trigger_config_json","conditions_json","actions_json","status"}),
}
UUID_FIELDS={"contact_id","assignee_id","default_assignee_id"}
TIME_FIELDS={"due_at","scheduled_at"}

def _coerce(key,value):
    if key in JSON_FIELDS and isinstance(value,(dict,list)):
        return json.dumps(value)
    if key=="tags" and isinstance(value,list):
        return set(value)
    if key in UUID_FIELDS and value:
        try: return UUID(str(value))
        except (ValueError,TypeError): raise HTTPException(422,f"{key} must be a UUID")
    if key=="value" and value is not None:
        try: return Decimal(str(value))
        except InvalidOperation: raise HTTPException(422,"value must be numeric")
    if key in TIME_FIELDS and isinstance(value,str):
        try: return datetime.fromisoformat(value.replace("Z","+00:00"))
        except ValueError: raise HTTPException(422,f"{key} must be an ISO-8601 timestamp")
    if key=="due_in_minutes" and value is not None:
        try: value=int(value)
        except (ValueError,TypeError): raise HTTPException(422,"due_in_minutes must be an integer")
        if value<0: raise HTTPException(422,"due_in_minutes cannot be negative")
        return value
    return value

class ResourceInput(BaseModel):
    data: dict=Field(default_factory=dict)

def _serialize(row):
    result={}
    for k in row._fields:
        v=getattr(row,k)
        if isinstance(v,(UUID,datetime,Decimal)): v=str(v)
        elif isinstance(v,set): v=sorted(v)
        result[k]=v
    for k in JSON_FIELDS:
        if result.get(k):
            try: result[k]=json.loads(result[k])
            except Exception: pass
    return result

def _audit(s,tid,uid,action,kind,rid):
    now=datetime.now(timezone.utc)
    s.execute("INSERT INTO audit_by_tenant (tenant_id,event_day,occurred_at,actor_id,action,resource_type,resource_id,details) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",(UUID(str(tid)),now.date(),now,UUID(str(uid)),action,kind,UUID(str(rid)),"{}"))

def _contact_exists(s,tid,cid):
    if cid and not s.execute("SELECT contact_id FROM contacts_by_tenant WHERE tenant_id=%s AND contact_id=%s",(tid,cid)).one():
        raise HTTPException(404,"Contact not found in this workspace")

def _index_deal(s,tid,cid,rid,data,now):
    if not cid: return
    s.execute("INSERT INTO deals_by_contact (tenant_id,contact_id,deal_id,title,pipeline,stage,value,currency,status,updated_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",(tid,cid,rid,data.get("title"),data.get("pipeline"),data.get("stage"),_coerce("value",data.get("value")) if data.get("value") is not None else None,data.get("currency"),data.get("status"),now))

def _index_task(s,tid,cid,rid,data,now):
    if not cid: return
    s.execute("INSERT INTO tasks_by_contact (tenant_id,contact_id,task_id,title,description,assignee_id,due_at,priority,status,updated_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",(tid,cid,rid,data.get("title"),data.get("description"),_coerce("assignee_id",data.get("assignee_id")) if data.get("assignee_id") else None,_coerce("due_at",data.get("due_at")) if data.get("due_at") else None,data.get("priority"),data.get("status"),now))
    s.execute("INSERT INTO task_contact_by_id (tenant_id,task_id,contact_id) VALUES (%s,%s,%s)",(tid,rid,cid))

def _activity(s,tid,cid,event,title,description,rid,uid=None):
    if cid:
        from .customer360 import record_activity
        record_activity(s,tid,cid,event,title,description,related_id=rid,actor_id=uid)

@router.get("/audit/events")
def audit_events(request:Request,user=Depends(owner),limit:int=Query(50,ge=1,le=200)):
    today=datetime.now(timezone.utc).date()
    rows=request.app.state.cassandra_session.execute("SELECT * FROM audit_by_tenant WHERE tenant_id=%s AND event_day=%s LIMIT %s",(UUID(user["tenant_id"]),today,limit))
    return {"items":[_serialize(r) for r in rows]}

@router.get("/{resource}")
def list_resources(resource:str,request:Request,user=Depends(current_user),limit:int=Query(50,ge=1,le=200)):
    if resource not in RESOURCE: raise HTTPException(404,"Unknown resource")
    table,_,_=RESOURCE[resource]
    rows=request.app.state.cassandra_session.execute(f"SELECT * FROM {table} WHERE tenant_id=%s LIMIT %s",(UUID(user["tenant_id"]),limit))
    return {"items":[_serialize(r) for r in rows]}

@router.post("/{resource}",status_code=201)
def create_resource(resource:str,body:ResourceInput,request:Request,user=Depends(current_user)):
    if resource not in RESOURCE: raise HTTPException(404,"Unknown resource")
    table,idcol,allowed=RESOURCE[resource]; data=body.data
    if set(data)-allowed: raise HTTPException(422,{"unknown_fields":sorted(set(data)-allowed)})
    s=request.app.state.cassandra_session
    rid,tid,uid=uuid4(),UUID(user["tenant_id"]),UUID(user["user_id"])
    now=datetime.now(timezone.utc)
    contact_id=_coerce("contact_id",data.get("contact_id")) if data.get("contact_id") else None
    if resource in ("deals","tasks"): _contact_exists(s,tid,contact_id)
    columns=["tenant_id",idcol]; values=[tid,rid]
    for key,value in data.items():
        if resource=="tasks" and key=="contact_id": continue
        columns.append(key); values.append(_coerce(key,value))
    columns.append("created_at"); values.append(now)
    if resource!="tags": columns.append("updated_at"); values.append(now)
    placeholders=",".join(["%s"]*len(values))
    s.execute(f"INSERT INTO {table} ({','.join(columns)}) VALUES ({placeholders})",tuple(values))
    if resource=="deals" and contact_id:
        _index_deal(s,tid,contact_id,rid,data,now)
        _activity(s,tid,contact_id,"deal_created","Deal created",data.get("title"),rid,uid)
    elif resource=="tasks" and contact_id:
        _index_task(s,tid,contact_id,rid,data,now)
        _activity(s,tid,contact_id,"task_created","Task created",data.get("title"),rid,uid)
    elif resource=="contacts":
        _activity(s,tid,rid,"contact_created","Contact created",data.get("full_name"),rid,uid)
    _audit(s,tid,uid,"create",resource,rid)
    return {"id":str(rid),"resource":resource,"data":data}

@router.get("/{resource}/{resource_id}")
def get_resource(resource:str,resource_id:str,request:Request,user=Depends(current_user)):
    if resource not in RESOURCE: raise HTTPException(404,"Unknown resource")
    try: rid=UUID(resource_id)
    except ValueError: raise HTTPException(400,"Invalid resource id")
    table,idcol,_=RESOURCE[resource]
    row=request.app.state.cassandra_session.execute(f"SELECT * FROM {table} WHERE tenant_id=%s AND {idcol}=%s",(UUID(user["tenant_id"]),rid)).one()
    if not row: raise HTTPException(404,"Not found")
    return _serialize(row)

@router.patch("/{resource}/{resource_id}")
def update_resource(resource:str,resource_id:str,body:ResourceInput,request:Request,user=Depends(current_user)):
    if resource not in RESOURCE: raise HTTPException(404,"Unknown resource")
    try: rid=UUID(resource_id)
    except ValueError: raise HTTPException(400,"Invalid resource id")
    table,idcol,allowed=RESOURCE[resource]; data=body.data
    if not data or set(data)-allowed: raise HTTPException(422,"Empty or invalid update fields")
    s=request.app.state.cassandra_session; tid=UUID(user["tenant_id"])
    current=s.execute(f"SELECT * FROM {table} WHERE tenant_id=%s AND {idcol}=%s",(tid,rid)).one()
    if not current: raise HTTPException(404,"Not found")
    old_contact=None
    if resource=="deals": old_contact=current.contact_id
    elif resource=="tasks":
        mapping=s.execute("SELECT contact_id FROM task_contact_by_id WHERE tenant_id=%s AND task_id=%s",(tid,rid)).one()
        old_contact=mapping.contact_id if mapping else None
    new_contact=None
    if resource in ("deals","tasks"):
        new_contact=_coerce("contact_id",data["contact_id"]) if "contact_id" in data and data["contact_id"] else (None if "contact_id" in data else old_contact)
        _contact_exists(s,tid,new_contact)
    assignments=[]; values=[]
    for key,value in data.items():
        if resource=="tasks" and key=="contact_id": continue
        assignments.append(f"{key}=%s"); values.append(_coerce(key,value))
    now=datetime.now(timezone.utc)
    if resource!="tags": assignments.append("updated_at=%s"); values.append(now)
    if assignments:
        values.extend([tid,rid])
        s.execute(f"UPDATE {table} SET {','.join(assignments)} WHERE tenant_id=%s AND {idcol}=%s",tuple(values))
    if resource in ("deals","tasks"):
        if old_contact and old_contact!=new_contact:
            index_table="deals_by_contact" if resource=="deals" else "tasks_by_contact"
            key_col="deal_id" if resource=="deals" else "task_id"
            s.execute(f"DELETE FROM {index_table} WHERE tenant_id=%s AND contact_id=%s AND {key_col}=%s",(tid,old_contact,rid))
        merged={k:getattr(current,k,None) for k in ("title","pipeline","stage","value","currency","status","description","assignee_id","due_at","priority")}
        merged.update(data)
        if resource=="deals":
            if new_contact: _index_deal(s,tid,new_contact,rid,merged,now)
        else:
            if new_contact: _index_task(s,tid,new_contact,rid,merged,now)
            else: s.execute("DELETE FROM task_contact_by_id WHERE tenant_id=%s AND task_id=%s",(tid,rid))
        if new_contact: _activity(s,tid,new_contact,resource[:-1]+"_updated",resource[:-1].capitalize()+" updated",merged.get("title"),rid,UUID(user["user_id"]))
    _audit(s,tid,user["user_id"],"update",resource,rid)
    return {"id":resource_id,"status":"updated"}

@router.delete("/{resource}/{resource_id}")
def delete_resource(resource:str,resource_id:str,request:Request,user=Depends(current_user)):
    if user["role"] not in ("owner","admin"): raise HTTPException(403,"Admin role required")
    if resource not in RESOURCE: raise HTTPException(404,"Unknown resource")
    try: rid=UUID(resource_id)
    except ValueError: raise HTTPException(400,"Invalid resource id")
    table,idcol,_=RESOURCE[resource]; s=request.app.state.cassandra_session; tid=UUID(user["tenant_id"])
    current=s.execute(f"SELECT * FROM {table} WHERE tenant_id=%s AND {idcol}=%s",(tid,rid)).one()
    if not current: raise HTTPException(404,"Not found")
    if resource=="deals" and current.contact_id:
        s.execute("DELETE FROM deals_by_contact WHERE tenant_id=%s AND contact_id=%s AND deal_id=%s",(tid,current.contact_id,rid))
    elif resource=="tasks":
        mapping=s.execute("SELECT contact_id FROM task_contact_by_id WHERE tenant_id=%s AND task_id=%s",(tid,rid)).one()
        if mapping:
            s.execute("DELETE FROM tasks_by_contact WHERE tenant_id=%s AND contact_id=%s AND task_id=%s",(tid,mapping.contact_id,rid))
            s.execute("DELETE FROM task_contact_by_id WHERE tenant_id=%s AND task_id=%s",(tid,rid))
    s.execute(f"DELETE FROM {table} WHERE tenant_id=%s AND {idcol}=%s",(tid,rid))
    _audit(s,tid,user["user_id"],"delete",resource,rid)
    return {"id":resource_id,"status":"deleted"}
