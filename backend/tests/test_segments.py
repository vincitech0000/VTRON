import json
from types import SimpleNamespace
from uuid import uuid4
import pytest
from fastapi import HTTPException
from app.segments import _matches, resolve_segment


def test_segment_match_all_and_any():
    contact=SimpleNamespace(status="active",email="a@example.com",phone=None,tags={"vip","trial"})
    assert _matches(contact,{"match":"all","conditions":[{"field":"status","op":"eq","value":"active"},{"field":"tags","op":"contains","value":"vip"}]})
    assert _matches(contact,{"match":"any","conditions":[{"field":"status","op":"eq","value":"inactive"},{"field":"tags","op":"contains","value":"vip"}]})
    assert not _matches(contact,{"match":"all","conditions":[{"field":"email","op":"exists","value":True},{"field":"phone","op":"exists","value":True}]})


def test_segment_resolution_is_tenant_scoped():
    tid,sid=uuid4(),uuid4()
    segment=SimpleNamespace(segment_id=sid,name="VIP",definition_json=json.dumps({"match":"all","conditions":[{"field":"tags","op":"contains","value":"vip"}]}))
    contacts=[SimpleNamespace(contact_id=uuid4(),full_name="A",email="a@example.com",phone=None,status="active",tags={"vip"})]
    class Result:
        def __init__(self,rows): self.rows=rows
        def one(self): return self.rows[0] if self.rows else None
        def __iter__(self): return iter(self.rows)
    class Session:
        def execute(self,q,p):
            assert p[0]==tid
            if "segments_by_tenant" in q: return Result([segment])
            return Result(contacts)
    row,matched=resolve_segment(Session(),tid,str(sid))
    assert row.segment_id==sid and len(matched)==1


def test_segment_not_found():
    class Result:
        def one(self): return None
    class Session:
        def execute(self,q,p): return Result()
    with pytest.raises(HTTPException) as exc:
        resolve_segment(Session(),uuid4(),str(uuid4()))
    assert exc.value.status_code==404
