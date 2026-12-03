"""Central Memory Engine: structured storage, duplicate detection, provenance."""

from typing import Any, Dict, List, Optional

from sqlalchemy import desc

from app.config import settings
from app.db import SessionLocal
from app.memory.embeddings import cosine, get_embedding_provider
from app.models import Memory


def _to_out(m: Memory) -> Dict[str, Any]:
    return {
        "id": m.id,
        "project_id": m.project_id,
        "memory_type": m.memory_type,
        "subject": m.subject,
        "content": m.content,
        "source": m.source,
        "confidence": m.confidence,
        "visibility": m.visibility,
        "tags": m.tags or [],
        "created_at": m.created_at.isoformat() if m.created_at else None,
        "updated_at": m.updated_at.isoformat() if m.updated_at else None,
        "supersedes_id": m.supersedes_id,
    }


class MemoryEngine:
    def save(self, candidate: Dict[str, Any]) -> Dict[str, Any]:
        """Validate, deduplicate, and persist a memory candidate.

        candidate keys: project_id, memory_type, subject, content, source,
        confidence, visibility, tags, supersedes_id (optional).
        """
        from app.memory.redact import redact

        db = SessionLocal()
        try:
            now = candidate.get("updated_at") or candidate.get("created_at")
            memory = Memory(
                project_id=candidate["project_id"],
                memory_type=candidate.get("memory_type") or "knowledge",
                subject=redact(candidate.get("subject") or "")[:255],
                content=redact(candidate["content"]),
                source=candidate.get("source") or "agent",
                confidence=float(candidate.get("confidence") or settings.MEMORY_DEFAULT_CONFIDENCE),
                visibility=candidate.get("visibility") or "shared",
                tags=candidate.get("tags") or [],
                created_at=candidate.get("created_at") or now or None,
                updated_at=now or None,
                supersedes_id=candidate.get("supersedes_id"),
                embedding=None,
            )
            db.add(memory)
            db.commit()
            db.refresh(memory)

            # Embed asynchronously-ish: compute right after commit.
            vec = get_embedding_provider().embed(memory.content)
            memory.embedding = vec
            db.commit()

            # Duplicate detection: a near-identical active memory in the same project is
            # superseded by the new one, so searches only return the latest version.
            old_id = memory.supersedes_id
            if not old_id:
                dup = self._find_duplicate(db, memory)
                old_id = dup.id if dup else None
            if old_id:
                old = db.query(Memory).filter(Memory.id == old_id, Memory.project_id == memory.project_id).first()
                if old and old.id != memory.id:
                    memory.supersedes_id = old.id
                    old.superseded_by = memory.id
                    db.commit()

            return _to_out(memory)
        finally:
            db.close()

    def _find_duplicate(self, db, memory: Memory):
        if not memory.embedding:
            return None
        rows = (
            db.query(Memory)
            .filter(Memory.project_id == memory.project_id)
            .filter(Memory.superseded_by.is_(None))
            .filter(Memory.id != memory.id)
            .all()
        )
        best = None
        best_sim = 0.0
        for r in rows:
            if not r.embedding:
                continue
            sim = cosine(memory.embedding, r.embedding)
            if sim > best_sim:
                best_sim = sim
                best = r
        if best and best_sim >= settings.MEMORY_SIMILARITY_THRESHOLD:
            return best
        return None

    def find_by_id(self, memory_id: str) -> Optional[Dict[str, Any]]:
        db = SessionLocal()
        try:
            m = db.query(Memory).filter(Memory.id == memory_id).first()
            return _to_out(m) if m else None
        finally:
            db.close()

    def list(self, principal, project_id: Optional[str] = None, memory_type: Optional[str] = None, tags: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        from app.memory.retrieval import can_read

        db = SessionLocal()
        try:
            q = db.query(Memory).filter(Memory.superseded_by.is_(None))
            if project_id:
                q = q.filter(Memory.project_id == project_id)
            if memory_type:
                q = q.filter(Memory.memory_type == memory_type)
            rows = q.order_by(Memory.created_at.desc()).all()
            out = [_to_out(r) for r in rows if can_read(principal, r)]
            if tags:
                out = [o for o in out if set(tags) & set(o.get("tags") or [])]
            return out
        finally:
            db.close()



memory_engine = MemoryEngine()
