from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.ai_knowledge import (
    KnowledgeDocumentInput,
    KnowledgeSearchInput,
    create_knowledge_document,
    search_knowledge,
    search_knowledge_documents,
    update_knowledge_document,
    delete_knowledge_document,
)


def _row(title, body, tags, document_id=None, updated_at=None, status="active"):
    return SimpleNamespace(
        document_id=document_id or uuid4(),
        title=title,
        body=body,
        tags_json=tags,
        status=status,
        updated_at=updated_at or datetime.now(timezone.utc),
        created_at=updated_at or datetime.now(timezone.utc),
        created_by=uuid4(),
    )


class KnowledgeSession:
    def __init__(self, rows=None, existing=True):
        self.rows = rows or []
        self.existing = existing
        self.calls = []

    def execute(self, query, params):
        self.calls.append((query, params))
        if "SELECT document_id,title,body,tags_json,status,updated_at" in query:
            return self.rows
        if "SELECT document_id FROM ai_knowledge_documents_by_tenant" in query and "LIMIT" in query:
            return self.rows
        if "SELECT document_id FROM ai_knowledge_documents_by_tenant" in query:
            return SimpleNamespace(one=lambda: SimpleNamespace(document_id=params[1]) if self.existing else None)
        return None


def test_knowledge_retrieval_ranks_title_and_tags_above_body_matches():
    tenant_id = uuid4()
    exact = _row("Refund policy", "Customers may request a refund within 14 days.", '["billing","refund"]')
    weak = _row("Customer help", "Our support team can assist with refund questions.", "[]")
    archived = _row("Refund policy archive", "refund refund refund", "[]", status="archived")
    session = KnowledgeSession([weak, archived, exact])
    results = search_knowledge_documents(session, tenant_id, "refund policy", 5)
    assert results[0]["document_id"] == str(exact.document_id)
    assert all(item["document_id"] != str(archived.document_id) for item in results)
    assert session.calls[0][1] == (tenant_id, 300)


def test_knowledge_search_is_tenant_scoped_and_bounded():
    tenant_id = uuid4()
    doc = _row("Shipping", "Shipping usually takes five business days.", '["delivery"]')
    session = KnowledgeSession([doc])
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))
    result = search_knowledge(
        KnowledgeSearchInput(query="shipping delivery", limit=2),
        request,
        user={"tenant_id": str(tenant_id), "role": "agent"},
    )
    assert result["tenant_scoped"] is True
    assert result["items"][0]["document_id"] == str(doc.document_id)
    assert session.calls[0][1] == (tenant_id, 300)


def test_knowledge_create_is_owner_admin_only():
    tenant_id, actor_id = uuid4(), uuid4()
    session = KnowledgeSession([])
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))
    with pytest.raises(HTTPException) as exc:
        create_knowledge_document(
            KnowledgeDocumentInput(title="Returns", body="A complete explanation of the return policy."),
            request,
            user={"tenant_id": str(tenant_id), "user_id": str(actor_id), "role": "agent"},
        )
    assert exc.value.status_code == 403
    assert session.calls == []


def test_knowledge_create_writes_workspace_scoped_document():
    tenant_id, actor_id = uuid4(), uuid4()
    session = KnowledgeSession([])
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))
    result = create_knowledge_document(
        KnowledgeDocumentInput(title="Returns", body="Customers may return eligible goods within 14 days.", tags=["Returns", "returns", "Policy"]),
        request,
        user={"tenant_id": str(tenant_id), "user_id": str(actor_id), "role": "owner"},
    )
    insert = next(call for call in session.calls if "INSERT INTO ai_knowledge_documents_by_tenant" in call[0])
    assert result["status"] == "active"
    assert result["tags"] == ["Returns", "Policy"]
    assert insert[1][0] == tenant_id
    assert insert[1][6] == actor_id


def test_knowledge_update_and_delete_require_tenant_owned_existing_document():
    tenant_id, actor_id, document_id = uuid4(), uuid4(), uuid4()
    session = KnowledgeSession(existing=True)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))
    body = KnowledgeDocumentInput(title="Refunds", body="Refunds are processed after the returned item is checked.")
    updated = update_knowledge_document(
        str(document_id), body, request,
        user={"tenant_id": str(tenant_id), "user_id": str(actor_id), "role": "admin"},
    )
    deleted = delete_knowledge_document(
        str(document_id), request,
        user={"tenant_id": str(tenant_id), "user_id": str(actor_id), "role": "admin"},
    )
    assert updated["document_id"] == str(document_id)
    assert deleted["deleted"] is True
    update = next(call for call in session.calls if "UPDATE ai_knowledge_documents_by_tenant" in call[0])
    delete = next(call for call in session.calls if "DELETE FROM ai_knowledge_documents_by_tenant" in call[0])
    assert update[1][-2:] == (tenant_id, document_id)
    assert delete[1] == (tenant_id, document_id)


def test_knowledge_search_rejects_invalid_request_length():
    with pytest.raises(Exception):
        KnowledgeSearchInput(query="x")



def test_knowledge_search_does_not_cross_tenant_partition():
    tenant_id = uuid4()
    session = KnowledgeSession([])
    results = search_knowledge_documents(session, tenant_id, "refund", 3)
    assert results == []
    assert session.calls[0][1][0] == tenant_id


def test_knowledge_manager_rejects_missing_or_other_tenant_document():
    tenant_id, actor_id, document_id = uuid4(), uuid4(), uuid4()
    session = KnowledgeSession(existing=False)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))
    with pytest.raises(HTTPException) as exc:
        update_knowledge_document(
            str(document_id),
            KnowledgeDocumentInput(title="Policy", body="This is a sufficiently long policy replacement body."),
            request,
            user={"tenant_id": str(tenant_id), "user_id": str(actor_id), "role": "owner"},
        )
    assert exc.value.status_code == 404
