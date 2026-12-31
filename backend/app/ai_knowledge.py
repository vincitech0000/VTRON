import json
import math
import re
from collections import Counter
from datetime import datetime, timezone
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from .auth import current_user

router = APIRouter()
DOCUMENT_LIMIT = 300
TOKEN_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]{1,}")
STOPWORDS = {"the","and","for","that","with","this","from","have","has","are","was","were","you","your","our","but","not","can","will","would","could","what","when","where","how","why","who","into","about","please","help","need"}


class KnowledgeDocumentInput(BaseModel):
    title: str = Field(min_length=2, max_length=160)
    body: str = Field(min_length=20, max_length=12000)
    tags: list[str] = Field(default_factory=list, max_length=10)


class KnowledgeSearchInput(BaseModel):
    query: str = Field(min_length=2, max_length=300)
    limit: int = Field(default=5, ge=1, le=8)


def _tokens(value):
    return [token for token in TOKEN_PATTERN.findall(str(value or "").casefold()) if token not in STOPWORDS]


def search_knowledge_documents(session, tenant_id: UUID, query: str, limit: int = 5):
    """Bounded lexical retrieval; reads only documents partitioned by tenant."""
    rows = list(session.execute(
        "SELECT document_id,title,body,tags_json,status,updated_at "
        "FROM ai_knowledge_documents_by_tenant WHERE tenant_id=%s LIMIT %s",
        (tenant_id, DOCUMENT_LIMIT),
    ))
    terms = set(_tokens(query))
    if not terms:
        return []
    ranked = []
    for row in rows:
        if str(getattr(row, "status", "active") or "active").casefold() != "active":
            continue
        title = str(getattr(row, "title", "") or "")
        body = str(getattr(row, "body", "") or "")
        try:
            tags = json.loads(getattr(row, "tags_json", "[]") or "[]")
        except (TypeError, ValueError):
            tags = []
        if not isinstance(tags, list):
            tags = []
        title_counts = Counter(_tokens(title))
        tag_counts = Counter(_tokens(" ".join(str(tag) for tag in tags)))
        body_counts = Counter(_tokens(body))
        score = sum(
            4.0 * math.log1p(title_counts[token])
            + 3.0 * math.log1p(tag_counts[token])
            + math.log1p(body_counts[token])
            for token in terms
        )
        if score <= 0:
            continue
        folded = body.casefold()
        positions = [folded.find(token) for token in terms if folded.find(token) >= 0]
        start = max(0, min(positions) - 180) if positions else 0
        updated_at = getattr(row, "updated_at", None)
        ranked.append({
            "document_id": str(row.document_id),
            "title": title,
            "tags": [str(tag) for tag in tags[:10]],
            "excerpt": body[start:start + 900],
            "score": round(score, 3),
            "updated_at": updated_at.isoformat() if updated_at else None,
        })
    ranked.sort(key=lambda item: (item["score"], item["updated_at"] or ""), reverse=True)
    return ranked[:max(1, min(int(limit), 8))]


def _require_manager(user):
    if user.get("role") not in {"owner", "admin"}:
        raise HTTPException(403, "Workspace owner or admin role required to manage knowledge documents")


def _clean_tags(values):
    tags = []
    seen = set()
    for value in values:
        tag = " ".join(str(value).split()).strip()
        key = tag.casefold()
        if tag and len(tag) <= 40 and key not in seen:
            tags.append(tag)
            seen.add(key)
    return tags


@router.get("/ai/knowledge")
def list_knowledge_documents(request: Request, user=Depends(current_user)):
    rows = request.app.state.cassandra_session.execute(
        "SELECT document_id,title,tags_json,status,created_at,updated_at "
        "FROM ai_knowledge_documents_by_tenant WHERE tenant_id=%s LIMIT %s",
        (UUID(user["tenant_id"]), DOCUMENT_LIMIT),
    )
    items = []
    for row in rows:
        try:
            tags = json.loads(getattr(row, "tags_json", "[]") or "[]")
        except (TypeError, ValueError):
            tags = []
        items.append({
            "document_id": str(row.document_id),
            "title": row.title,
            "tags": tags if isinstance(tags, list) else [],
            "status": getattr(row, "status", "active") or "active",
            "created_at": getattr(row, "created_at", None).isoformat()
                if getattr(row, "created_at", None) else None,
            "updated_at": getattr(row, "updated_at", None).isoformat()
                if getattr(row, "updated_at", None) else None,
        })
    items.sort(key=lambda item: item["updated_at"] or "", reverse=True)
    return {"items": items, "limit": DOCUMENT_LIMIT}


@router.post("/ai/knowledge", status_code=201)
def create_knowledge_document(body: KnowledgeDocumentInput, request: Request, user=Depends(current_user)):
    _require_manager(user)
    tenant_id, actor_id = UUID(user["tenant_id"]), UUID(user["user_id"])
    session = request.app.state.cassandra_session
    existing = list(session.execute(
        "SELECT document_id FROM ai_knowledge_documents_by_tenant WHERE tenant_id=%s LIMIT %s",
        (tenant_id, DOCUMENT_LIMIT),
    ))
    if len(existing) >= DOCUMENT_LIMIT:
        raise HTTPException(409, "Workspace knowledge limit reached (300 documents); delete an old document before adding another")
    now, document_id = datetime.now(timezone.utc), uuid4()
    title, tags = body.title.strip(), _clean_tags(body.tags)
    session.execute(
        "INSERT INTO ai_knowledge_documents_by_tenant "
        "(tenant_id,document_id,title,body,tags_json,status,created_by,created_at,updated_by,updated_at) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (tenant_id,document_id,title,body.body.strip(),json.dumps(tags),"active",actor_id,now,actor_id,now),
    )
    return {"document_id": str(document_id), "title": title, "tags": tags, "status": "active"}


@router.get("/ai/knowledge/{document_id}")
def get_knowledge_document(document_id: str, request: Request, user=Depends(current_user)):
    try:
        did = UUID(document_id)
    except ValueError:
        raise HTTPException(400, "Invalid knowledge document ID")
    row = request.app.state.cassandra_session.execute(
        "SELECT document_id,title,body,tags_json,status,created_at,updated_at "
        "FROM ai_knowledge_documents_by_tenant WHERE tenant_id=%s AND document_id=%s",
        (UUID(user["tenant_id"]),did),
    ).one()
    if not row:
        raise HTTPException(404, "Knowledge document not found")
    try:
        tags = json.loads(getattr(row, "tags_json", "[]") or "[]")
    except (TypeError, ValueError):
        tags = []
    return {
        "document_id": str(row.document_id),
        "title": row.title,
        "body": row.body,
        "tags": tags if isinstance(tags, list) else [],
        "status": getattr(row, "status", "active") or "active",
    }


@router.put("/ai/knowledge/{document_id}")
def update_knowledge_document(document_id: str, body: KnowledgeDocumentInput, request: Request, user=Depends(current_user)):
    _require_manager(user)
    try:
        did = UUID(document_id)
    except ValueError:
        raise HTTPException(400, "Invalid knowledge document ID")
    tenant_id = UUID(user["tenant_id"])
    session = request.app.state.cassandra_session
    existing = session.execute(
        "SELECT document_id FROM ai_knowledge_documents_by_tenant WHERE tenant_id=%s AND document_id=%s",
        (tenant_id,did),
    ).one()
    if not existing:
        raise HTTPException(404, "Knowledge document not found")
    now, tags = datetime.now(timezone.utc), _clean_tags(body.tags)
    session.execute(
        "UPDATE ai_knowledge_documents_by_tenant SET title=%s,body=%s,tags_json=%s,status=%s,updated_by=%s,updated_at=%s "
        "WHERE tenant_id=%s AND document_id=%s",
        (body.title.strip(),body.body.strip(),json.dumps(tags),"active",UUID(user["user_id"]),now,tenant_id,did),
    )
    return {"document_id": str(did), "title": body.title.strip(), "tags": tags, "status": "active"}


@router.delete("/ai/knowledge/{document_id}")
def delete_knowledge_document(document_id: str, request: Request, user=Depends(current_user)):
    _require_manager(user)
    try:
        did = UUID(document_id)
    except ValueError:
        raise HTTPException(400, "Invalid knowledge document ID")
    tenant_id = UUID(user["tenant_id"])
    session = request.app.state.cassandra_session
    existing = session.execute(
        "SELECT document_id FROM ai_knowledge_documents_by_tenant WHERE tenant_id=%s AND document_id=%s",
        (tenant_id,did),
    ).one()
    if not existing:
        raise HTTPException(404, "Knowledge document not found")
    session.execute(
        "DELETE FROM ai_knowledge_documents_by_tenant WHERE tenant_id=%s AND document_id=%s",
        (tenant_id,did),
    )
    return {"deleted": True, "document_id": str(did)}


@router.post("/ai/knowledge/search")
def search_knowledge(body: KnowledgeSearchInput, request: Request, user=Depends(current_user)):
    items = search_knowledge_documents(
        request.app.state.cassandra_session, UUID(user["tenant_id"]), body.query, body.limit
    )
    return {"items": items, "tenant_scoped": True}
