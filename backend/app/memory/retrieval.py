"""Memory retrieval with access control and hybrid scoring."""

from datetime import datetime
from typing import Any, List

from app.auth import Principal
from app.db import SessionLocal
from app.memory.embeddings import cosine, get_embedding_provider
from app.models import Memory
from app.schemas import ContextPackage, MemoryHit, MemoryOut

_STRATEGY = "hybrid"  # vector similarity + keyword overlap + recency + confidence


def _keywords(text: str) -> set:
    return {t.lower().strip("_-.,:;!?()\"' ") for t in text.lower().replace("_", " ").split() if len(t) > 2}


def _recency(memory: Memory) -> float:
    """1.0 for brand new, decaying to 0 over 30 days."""
    if not memory.created_at:
        return 0.0
    age_days = (datetime.utcnow() - memory.created_at).total_seconds() / 86400.0
    return max(0.0, 1.0 - min(age_days, 30.0) / 30.0)


def can_read(principal: Principal, memory: Memory) -> bool:
    if principal.is_owner:
        return True
    if memory.visibility == "private":
        return memory.source == principal.id
    return principal.can_access_project(memory.project_id)


def search_memories(principal: Principal, project_id: str, query: str, top_k: int = 5) -> List[MemoryHit]:
    if not principal.can_access_project(project_id):
        return []
    db = SessionLocal()
    try:
        rows = (
            db.query(Memory)
            .filter(Memory.project_id == project_id)
            .filter(Memory.superseded_by.is_(None))
            .all()
        )
        query_vec = get_embedding_provider().embed(query)
        query_keys = _keywords(query)
        hits: List[Any] = []
        for m in rows:
            if not can_read(principal, m):
                continue
            sim = cosine(query_vec, m.embedding) if m.embedding else 0.0
            overlap = len(query_keys & _keywords(m.content + " " + (m.subject or ""))) / max(1, len(query_keys)) if query_keys else 0.0
            score = 0.6 * sim + 0.3 * overlap + 0.1 * (float(m.confidence or 0.0) * _recency(m))
            if sim <= 0 and overlap <= 0:
                continue
            hits.append((m, score))
        hits.sort(key=lambda h: h[1], reverse=True)
        return [MemoryHit(memory=MemoryOut(**m.to_dict()), score=round(s, 4)) for m, s in hits[:top_k]]
    finally:
        db.close()


def accessible_projects(principal: Principal) -> List[str]:
    """Every project id the caller can read memories from."""
    if not principal.is_owner:
        return list(principal.project_ids)
    db = SessionLocal()
    try:
        return [r[0] for r in db.query(Memory.project_id).distinct().all()]
    finally:
        db.close()


def recall(principal: Principal, query: str, top_k: int = 8) -> List[MemoryHit]:
    """Search all of the caller's projects at once (e.g. 'personal' + every repo project)."""
    hits: List[MemoryHit] = []
    for pid in accessible_projects(principal):
        hits.extend(search_memories(principal, pid, query, top_k))
    hits.sort(key=lambda h: h.score, reverse=True)
    return hits[:top_k]


def build_context(principal: Principal, project_id: str, query: str, top_k: int = 5) -> ContextPackage:
    hits = search_memories(principal, project_id, query, top_k)
    sources = [f"{h.memory.source}:{h.memory.created_at}" for h in hits if h.memory.source]
    return ContextPackage(query=query, project_id=project_id, memories=hits, sources=sources, strategy=_STRATEGY)
