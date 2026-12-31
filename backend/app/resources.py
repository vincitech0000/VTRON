import json
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from uuid import UUID, uuid1, uuid4
from fastapi import APIRouter, Depends, HTTPException, Request, Query
from pydantic import BaseModel, Field
from cassandra.query import BatchStatement
from .auth import current_user, owner
from .telemetry import record_analytics_event
from .telemetry import record_customer_lifecycle_event
from .workflow_events import publish_workflow_trigger

router=APIRouter()
JSON_FIELDS={"custom_fields","audience_json","content_json","stages_json","options_json","checklist_json","dependencies_json","notifications_json","recurrence_json","trigger_config_json","conditions_json","actions_json","metadata_json"}
RESOURCE={
 "contacts":("contacts_by_tenant","contact_id",{"full_name","email","phone","status","tags","custom_fields"}),
 "deals":("deals_by_tenant","deal_id",{"title","contact_id","pipeline","stage","value","currency","status"}),
 "tasks":("tasks_by_tenant","task_id",{"title","description","contact_id","assignee_id","due_at","priority","status"}),
 "campaigns":("campaigns_by_tenant","campaign_id",{"name","channel","status","audience_json","content_json","scheduled_at"}),
 "templates":("templates_by_tenant","template_id",{"name","channel","category","subject","body","status"}),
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

def _template_update_requires_reapproval(found, prepared):
    if str(getattr(found,"status","") or "").casefold() != "approved":
        return False
    if "status" in prepared:
        return False
    version_fields = ("name","channel","category","subject","body")
    return any(
        key in prepared and prepared[key] != getattr(found,key,None)
        for key in version_fields
    )


class ResourceInput(BaseModel): data: dict=Field(default_factory=dict)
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

def _customer_event(s, tid, cid, event_type, title, description, resource_type, rid, actor):
    s.execute(
        "INSERT INTO customer_activity_by_contact (tenant_id,contact_id,event_id,occurred_at,event_type,title,description,resource_type,resource_id,actor_id) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (tid, cid, uuid1(), datetime.now(timezone.utc), event_type, title, description, resource_type, rid, actor),
    )

def _validate_contact(s, tid, cid):
    if cid is None:
        return
    found = s.execute("SELECT contact_id FROM contacts_by_tenant WHERE tenant_id=%s AND contact_id=%s", (tid, cid)).one()
    if not found:
        raise HTTPException(404, "Contact not found in this workspace")


def _maintain_task_due_index(s, tid, task_id, data):
    due_at = data.get("due_at")
    status = str(data.get("status") or "open").casefold()
    if due_at and status in {"open", "pending", "in_progress", "in progress"}:
        s.execute(
            "INSERT INTO tasks_due_by_shard (shard,due_at,tenant_id,task_id,contact_id,title,status) VALUES (%s,%s,%s,%s,%s,%s,%s)",
            (tid.int % 16,due_at,tid,task_id,data.get("contact_id"),data.get("title"),status),
        )

def _customer_index_event_statement(tid, cid, resource, rid, action, updated_at, data=None):
    if resource not in ("deals", "tasks"):
        return None
    event_id = uuid4()
    created_at = datetime.now(timezone.utc)
    query = (
        "INSERT INTO customer360_index_outbox_by_shard "
        "(shard,created_at,event_id,tenant_id,contact_id,resource_type,resource_id,action,updated_at,payload_json) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)"
    )
    params = (
        tid.int % 16, created_at, event_id, tid, cid, resource, rid, action,
        updated_at, json.dumps(data or {}, default=str),
    )
    return query, params


def _enqueue_customer_index_event(s, tid, cid, resource, rid, action, updated_at, data=None):
    statement = _customer_index_event_statement(tid, cid, resource, rid, action, updated_at, data)
    if statement:
        s.execute(*statement)


def _add_customer_index_event_to_batch(batch, tid, cid, resource, rid, action, updated_at, data=None):
    statement = _customer_index_event_statement(tid, cid, resource, rid, action, updated_at, data)
    if statement:
        batch.add(*statement)


def _maintain_customer_index(s, resource, tid, rid, data, now, actor, event_type, enqueue_outbox=True):
    cid = data.get("contact_id")
    if cid is None or resource not in ("deals", "tasks"):
        return
    _validate_contact(s, tid, cid)
    if enqueue_outbox:
        _enqueue_customer_index_event(s, tid, cid, resource, rid, "upsert", now, data)
    if resource == "deals":
        s.execute(
            "INSERT INTO deals_by_contact (tenant_id,contact_id,updated_at,deal_id,title,pipeline,stage,value,currency,status) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (tid, cid, now, rid, data.get("title"), data.get("pipeline"), data.get("stage"), data.get("value"), data.get("currency"), data.get("status")),
        )
    else:
        s.execute(
            "INSERT INTO tasks_by_contact (tenant_id,contact_id,updated_at,task_id,title,assignee_id,due_at,priority,status) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (tid, cid, now, rid, data.get("title"), data.get("assignee_id"), data.get("due_at"), data.get("priority"), data.get("status")),
        )
    _customer_event(s, tid, cid, event_type, data.get("title") or resource.title(), event_type + " " + resource[:-1], resource, rid, actor)

def _audit(s,tid,uid,action,kind,rid):
    now=datetime.now(timezone.utc)
    s.execute("INSERT INTO audit_by_tenant (tenant_id,event_day,occurred_at,actor_id,action,resource_type,resource_id,details) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",(UUID(tid),now.date(),now,UUID(uid),action,kind,UUID(rid),"{}"))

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
    if resource == "templates" and user["role"] not in {"owner","admin"}:
        raise HTTPException(403,"Workspace owner or admin role required to manage templates")
    table,idcol,allowed=RESOURCE[resource]; data=body.data
    if set(data)-allowed: raise HTTPException(422,{"unknown_fields":sorted(set(data)-allowed)})
    if resource == "templates":
        if data.get("status","draft") not in {"draft","approved"}:
            raise HTTPException(422,"Template status must be draft or approved")
        if data.get("channel") == "email" and data.get("status") == "approved":
            if not str(data.get("subject") or "").strip() or not str(data.get("body") or "").strip():
                raise HTTPException(422,"An Email template needs a subject and body before approval")
    rid,tid,uid=uuid4(),UUID(user["tenant_id"]),UUID(user["user_id"]); now=datetime.now(timezone.utc)
    prepared={key:_coerce(key,value) for key,value in data.items()}
    if resource in ("deals","tasks"):
        _validate_contact(request.app.state.cassandra_session, tid, prepared.get("contact_id"))
    columns=["tenant_id",idcol]; values=[tid,rid]
    for key,value in prepared.items():
        columns.append(key); values.append(value)
    columns.append("created_at"); values.append(now)
    if resource!="tags": columns.append("updated_at"); values.append(now)
    placeholders=",".join(["%s"]*len(values))
    insert_query=f"INSERT INTO {table} ({','.join(columns)}) VALUES ({placeholders})"
    session=request.app.state.cassandra_session
    customer_index_outboxed=False
    if resource in ("deals","tasks") and prepared.get("contact_id") is not None:
        batch=BatchStatement()
        batch.add(insert_query,tuple(values))
        _add_customer_index_event_to_batch(
            batch,tid,prepared["contact_id"],resource,rid,"upsert",now,prepared
        )
        session.execute(batch)
        customer_index_outboxed=True
    else:
        session.execute(insert_query,tuple(values))
    if resource=="contacts":
        _customer_event(session,tid,rid,"created",data.get("full_name") or "Contact created","Contact created","contact",rid,uid)
        record_customer_lifecycle_event(
            session, tid, rid, "contact_created", "contact", rid, now,
            {**prepared, "created_at": now},
        )
        publish_workflow_trigger(request,tid,"contact.created","contact",rid,now,{"contact_id":str(rid),"full_name":data.get("full_name"),"email":data.get("email"),"status":data.get("status")},uid)
    _maintain_customer_index(session,resource,tid,rid,prepared,now,uid,"created",enqueue_outbox=not customer_index_outboxed)
    if resource == "tasks":
        _maintain_task_due_index(session,tid,rid,prepared)
    if resource == "deals" and prepared.get("contact_id"):
        record_customer_lifecycle_event(
            session, tid, prepared["contact_id"], "deal_created", "deal", rid, now,
        )
        won_states = {"won", "closed_won", "closed won", "successful"}
        if str(prepared.get("stage") or "").casefold() in won_states or str(prepared.get("status") or "").casefold() in won_states:
            record_customer_lifecycle_event(
                session, tid, prepared["contact_id"], "deal_won", "deal", rid, now,
            )
    metric={"contacts":"contacts_created","deals":"deals_created","tasks":"tasks_created"}.get(resource)
    if metric:
        record_analytics_event(session,tid,metric,resource+".created",resource,rid,now,uid)
    _audit(session,str(tid),str(uid),"create",resource,str(rid))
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
    if resource == "templates" and user["role"] not in {"owner","admin"}:
        raise HTTPException(403,"Workspace owner or admin role required to manage templates")
    try: rid=UUID(resource_id)
    except ValueError: raise HTTPException(400,"Invalid resource id")
    table,idcol,allowed=RESOURCE[resource]; data=body.data
    if not data or set(data)-allowed: raise HTTPException(422,"Empty or invalid update fields")
    if resource == "templates" and "status" in data and data["status"] not in {"draft","approved"}:
        raise HTTPException(422,"Template status must be draft or approved")
    assignments=[]; values=[]
    prepared={key:_coerce(key,value) for key,value in data.items()}
    for key,value in prepared.items():
        assignments.append(f"{key}=%s"); values.append(value)
    update_time=datetime.now(timezone.utc)
    if resource!="tags": assignments.append("updated_at=%s"); values.append(update_time)
    values.extend([UUID(user["tenant_id"]),rid]); s=request.app.state.cassandra_session
    found=s.execute(f"SELECT * FROM {table} WHERE tenant_id=%s AND {idcol}=%s",(UUID(user["tenant_id"]),rid)).one()
    if not found: raise HTTPException(404,"Not found")
    if resource == "templates":
        if _template_update_requires_reapproval(found,prepared):
            prepared["status"] = "draft"
            assignments.append("status=%s")
            values.insert(len(values)-2, "draft")
        next_channel = prepared.get("channel",getattr(found,"channel",None))
        next_subject = prepared.get("subject",getattr(found,"subject",None))
        next_body = prepared.get("body",getattr(found,"body",None))
        next_status = prepared.get("status",getattr(found,"status",None))
        if next_channel == "email" and next_status == "approved" and (
            not str(next_subject or "").strip() or not str(next_body or "").strip()
        ):
            raise HTTPException(422,"An Email template needs a subject and body before approval")
    tid=UUID(user["tenant_id"])
    old_contact=getattr(found,"contact_id",None) if resource in ("deals","tasks") else None
    merged={key:getattr(found,key,None) for key in found._fields}
    merged.update(prepared)
    merged["updated_at"]=update_time
    new_contact=merged.get("contact_id") if resource in ("deals","tasks") else None
    if resource in ("deals","tasks") and "contact_id" in prepared and new_contact is not None:
        _validate_contact(s,tid,new_contact)

    update_query=f"UPDATE {table} SET {','.join(assignments)} WHERE tenant_id=%s AND {idcol}=%s"
    if resource in ("deals","tasks") and (old_contact is not None or new_contact is not None):
        batch=BatchStatement()
        batch.add(update_query,tuple(values))
        if old_contact is not None:
            _add_customer_index_event_to_batch(
                batch,tid,old_contact,resource,rid,"delete",getattr(found,"updated_at",None)
            )
        if new_contact is not None:
            _add_customer_index_event_to_batch(
                batch,tid,new_contact,resource,rid,"upsert",update_time,merged
            )
        s.execute(batch)
    else:
        s.execute(update_query,tuple(values))

    if resource == "tasks" and getattr(found,"due_at",None):
        s.execute(
            "DELETE FROM tasks_due_by_shard WHERE shard=%s AND due_at=%s AND task_id=%s",
            (tid.int % 16,found.due_at,rid),
        )
    if resource == "tasks":
        _maintain_task_due_index(s,tid,rid,merged)
    if old_contact is not None:
        index_table="deals_by_contact" if resource=="deals" else "tasks_by_contact"
        index_id="deal_id" if resource=="deals" else "task_id"
        s.execute(
            f"DELETE FROM {index_table} WHERE tenant_id=%s AND contact_id=%s AND updated_at=%s AND {index_id}=%s",
            (tid,old_contact,getattr(found,"updated_at",None),rid),
        )
        if new_contact != old_contact:
            _customer_event(
                s,tid,old_contact,"unlinked",getattr(found,"title",resource.title()),
                resource[:-1].title()+" unlinked from contact",resource[:-1],rid,UUID(user["user_id"]),
            )
    if resource in ("deals","tasks") and new_contact is not None:
        _maintain_customer_index(
            s,resource,tid,rid,merged,update_time,UUID(user["user_id"]),"updated",
            enqueue_outbox=False,
        )
    if resource in ("contacts","deals","tasks"):
        record_analytics_event(s,tid,resource+"_updated",resource+".updated",resource,rid,update_time,UUID(user["user_id"]))
    if resource=="contacts":
        publish_workflow_trigger(request,tid,"contact.updated","contact",rid,update_time,{"contact_id":str(rid),"full_name":prepared.get("full_name",getattr(found,"full_name",None)),"status":prepared.get("status",getattr(found,"status",None))},UUID(user["user_id"]))
    if resource == "deals":
        old_won = str(getattr(found, "stage", "") or "").casefold() in {"won", "closed_won", "closed won", "successful"} or str(getattr(found, "status", "") or "").casefold() in {"won", "closed_won", "closed won", "successful"}
        merged_deal = {key: getattr(found, key, None) for key in found._fields}
        merged_deal.update(prepared)
        new_won = str(merged_deal.get("stage") or "").casefold() in {"won", "closed_won", "closed won", "successful"} or str(merged_deal.get("status") or "").casefold() in {"won", "closed_won", "closed won", "successful"}
        if new_won and not old_won and merged_deal.get("contact_id"):
            record_customer_lifecycle_event(
                s, tid, merged_deal["contact_id"], "deal_won", "deal", rid, update_time,
            )
    if resource=="deals" and "stage" in prepared and prepared["stage"] != getattr(found,"stage",None):
        publish_workflow_trigger(request,tid,"deal.stage_changed","deal",rid,update_time,{"deal_id":str(rid),"contact_id":str(prepared.get("contact_id",getattr(found,"contact_id",None))) if prepared.get("contact_id",getattr(found,"contact_id",None)) else None,"stage":prepared["stage"]},UUID(user["user_id"]))
    _audit(s,user["tenant_id"],user["user_id"],"update",resource,resource_id)
    return {"id":resource_id,"status":"updated"}
@router.delete("/{resource}/{resource_id}")
def delete_resource(resource:str,resource_id:str,request:Request,user=Depends(current_user)):
    if user["role"] not in ("owner","admin"): raise HTTPException(403,"Admin role required")
    if resource not in RESOURCE: raise HTTPException(404,"Unknown resource")
    try: rid=UUID(resource_id)
    except ValueError: raise HTTPException(400,"Invalid resource id")
    table,idcol,_=RESOURCE[resource]; s=request.app.state.cassandra_session
    tid=UUID(user["tenant_id"])
    found=s.execute(f"SELECT * FROM {table} WHERE tenant_id=%s AND {idcol}=%s",(tid,rid)).one()
    if not found: raise HTTPException(404,"Not found")
    delete_query=f"DELETE FROM {table} WHERE tenant_id=%s AND {idcol}=%s"
    if resource in ("deals","tasks") and getattr(found,"contact_id",None) is not None:
        index_table="deals_by_contact" if resource=="deals" else "tasks_by_contact"
        index_id="deal_id" if resource=="deals" else "task_id"
        batch=BatchStatement()
        batch.add(delete_query,(tid,rid))
        _add_customer_index_event_to_batch(
            batch,tid,found.contact_id,resource,rid,"delete",getattr(found,"updated_at",None)
        )
        s.execute(batch)
        s.execute(
            f"DELETE FROM {index_table} WHERE tenant_id=%s AND contact_id=%s AND updated_at=%s AND {index_id}=%s",
            (tid,found.contact_id,getattr(found,"updated_at",None),rid),
        )
        _customer_event(
            s,tid,found.contact_id,"deleted",getattr(found,"title",resource.title()),
            resource+" deleted",resource,rid,UUID(user["user_id"]),
        )
    else:
        s.execute(delete_query,(tid,rid))
    if resource == "tasks" and getattr(found,"due_at",None):
        s.execute(
            "DELETE FROM tasks_due_by_shard WHERE shard=%s AND due_at=%s AND task_id=%s",
            (tid.int % 16,found.due_at,rid),
        )
    if resource in ("contacts","deals","tasks"):
        record_analytics_event(s,tid,resource+"_deleted",resource+".deleted",resource,rid,datetime.now(timezone.utc),UUID(user["user_id"]))
    _audit(s,user["tenant_id"],user["user_id"],"delete",resource,resource_id)
    return {"id":resource_id,"status":"deleted"}
