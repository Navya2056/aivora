"""Turn a finished coding-agent session into one searchable memory."""

from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from app.auth import Principal
from app.db import SessionLocal
from app.memory.engine import memory_engine
from app.models import Memory

PERSONAL_PROJECT = "personal"
MAX_REQUESTS = 15
MAX_REQUEST_CHARS = 400
MAX_FINAL_CHARS = 1500


class SessionCapture(BaseModel):
    tool: str = Field(default="claude-code", max_length=40, pattern=r"^[A-Za-z0-9._-]+$")
    session_id: str = Field(..., min_length=1, max_length=120)
    cwd: Optional[str] = None
    title: str = Field(default="", max_length=500)
    requests: List[str] = Field(default_factory=list)
    files: List[str] = Field(default_factory=list)
    final_message: str = ""
    started_at: Optional[str] = None
    ended_at: Optional[str] = None


def _trim(text: str, limit: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def summarize(c: SessionCapture) -> str:
    lines = [f"Session: {_trim(c.title, 200) or '(untitled)'}",
             f"Tool: {c.tool} · Session id: {c.session_id}"]
    if c.cwd:
        lines.append(f"Folder: {c.cwd}")
    when = " → ".join(x for x in (c.started_at, c.ended_at) if x)
    if when:
        lines.append(f"When: {when}")
    reqs = [r for r in (c.requests or []) if r.strip()]
    if reqs:
        lines.append("")
        lines.append("What the user asked:")
        shown = reqs[:MAX_REQUESTS]
        lines += [f"- {_trim(r, MAX_REQUEST_CHARS)}" for r in shown]
        if len(reqs) > len(shown):
            lines.append(f"- … and {len(reqs) - len(shown)} more")
    files = sorted({f for f in (c.files or []) if f})
    if files:
        lines.append("")
        lines.append("Files edited:")
        lines += [f"- {f}" for f in files[:60]]
    if c.final_message.strip():
        lines.append("")
        lines.append("How it ended (last assistant message):")
        lines.append(_trim(c.final_message, MAX_FINAL_CHARS))
    return "\n".join(lines)


def _previous(project_id: str, session_tag: str) -> Optional[str]:
    db = SessionLocal()
    try:
        rows = (db.query(Memory).filter(Memory.project_id == project_id, Memory.superseded_by.is_(None))
                .order_by(Memory.created_at.desc()).all())
        for m in rows:
            if session_tag in (m.tags or []):
                return m.id
        return None
    finally:
        db.close()


def capture(c: SessionCapture, principal: Principal) -> Dict[str, Any]:
    from app.handoff.service import project_for_path

    project_id = PERSONAL_PROJECT
    if c.cwd:
        proj = project_for_path(c.cwd)
        if proj:
            project_id = proj.id
    if not principal.can_access_project(project_id):
        project_id = PERSONAL_PROJECT
    tag = f"session:{c.session_id}"
    saved = memory_engine.save({
        "project_id": project_id,
        "memory_type": "conversation",
        "subject": _trim(c.title, 200) or f"{c.tool} session",
        "content": summarize(c),
        "source": c.tool,
        "confidence": 0.8,
        "visibility": "shared",
        "tags": ["session", tag, c.tool],
        "supersedes_id": _previous(project_id, tag),
        "created_at": datetime.utcnow(),
    })
    return {"memory_id": saved["id"], "project_id": project_id, "replaced": saved.get("supersedes_id")}
