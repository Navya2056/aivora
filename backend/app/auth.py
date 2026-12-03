"""Authentication: one owner token (the human) + one bearer token per agent.

Identity always comes from the token, never from an id the caller types into a
request body. Agents cannot register themselves, grant themselves projects,
raise their own execution level or approve tasks: those are owner-only.
"""

import hashlib
import hmac
import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

from fastapi import Depends, Header, HTTPException

from app.config import settings

OWNER_ID = "owner"


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_token(prefix: str) -> str:
    return f"{prefix}_{secrets.token_urlsafe(32)}"


def owner_token_path() -> Path:
    return settings.data_dir / "owner.token"


def get_or_create_owner_token() -> str:
    env = os.environ.get("AIVORA_OWNER_TOKEN")
    if env:
        return env
    p = owner_token_path()
    if p.exists():
        return p.read_text(encoding="utf-8").strip()
    tok = new_token("own")
    p.write_text(tok, encoding="utf-8")
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass
    return tok


@dataclass
class Principal:
    id: str
    is_owner: bool = False
    project_ids: List[str] = field(default_factory=list)
    execution_level: str = "supervised"

    def can_access_project(self, project_id: str) -> bool:
        return self.is_owner or project_id in self.project_ids


def principal_from_token(token: Optional[str]) -> Optional[Principal]:
    if not token:
        return None
    if hmac.compare_digest(token, get_or_create_owner_token()):
        return Principal(id=OWNER_ID, is_owner=True, execution_level="autonomous")
    from app.db import SessionLocal
    from app.models import Agent

    db = SessionLocal()
    try:
        agent = db.query(Agent).filter(Agent.token_hash == hash_token(token)).first()
        if not agent or agent.revoked:
            return None
        return Principal(
            id=agent.id,
            project_ids=list(agent.project_ids or []),
            execution_level=agent.execution_level or "supervised",
        )
    finally:
        db.close()


def _bearer(authorization: Optional[str]) -> Optional[str]:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return None


def current_principal(authorization: Optional[str] = Header(default=None)) -> Principal:
    p = principal_from_token(_bearer(authorization))
    if not p:
        raise HTTPException(status_code=401, detail="Missing or invalid bearer token")
    return p


def require_owner(p: Principal = Depends(current_principal)) -> Principal:
    if not p.is_owner:
        raise HTTPException(status_code=403, detail="Owner token required")
    return p


def require_project(p: Principal, project_id: str) -> None:
    # Same 404 whether the project is missing or forbidden: no probing by guessing ids.
    if not p.can_access_project(project_id):
        raise HTTPException(status_code=404, detail="Project not found")
