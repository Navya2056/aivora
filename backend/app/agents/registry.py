"""Agent registry: which agents exist, their projects, execution level and status.

Only the owner registers agents. Registering returns the agent's bearer token
once; AIVORA stores only its hash.
"""

from datetime import datetime
from typing import Any, Dict, List, Optional

from app.auth import hash_token, new_token
from app.db import SessionLocal
from app.models import Agent

EXECUTION_LEVELS = ("manual", "supervised", "autonomous")


class AgentRegistry:
    def list_agents(self) -> List[Dict[str, Any]]:
        db = SessionLocal()
        try:
            return [self._to_dict(r) for r in db.query(Agent).all()]
        finally:
            db.close()

    def get_agent(self, agent_id: str) -> Optional[Dict[str, Any]]:
        db = SessionLocal()
        try:
            row = db.query(Agent).filter(Agent.id == agent_id).first()
            return self._to_dict(row) if row else None
        finally:
            db.close()

    def register(
        self,
        name: str,
        agent_type: str,
        capabilities: List[str],
        project_ids: List[str],
        execution_level: str = "supervised",
        rotate_token: bool = True,
    ) -> Dict[str, Any]:
        """Create or update an agent. Returns the agent dict plus a fresh `token` when rotated."""
        if execution_level not in EXECUTION_LEVELS:
            raise ValueError(f"execution_level must be one of {EXECUTION_LEVELS}")
        db = SessionLocal()
        try:
            now = datetime.utcnow()
            agent = db.query(Agent).filter(Agent.name == name).first()
            if not agent:
                agent = Agent(id=name, name=name, created_at=now)
                db.add(agent)
                rotate_token = True
            agent.agent_type = agent_type
            agent.capabilities = capabilities
            agent.project_ids = project_ids
            agent.execution_level = execution_level
            agent.status = "online"
            agent.revoked = False
            agent.last_seen_at = now
            token = None
            if rotate_token:
                token = new_token("agt")
                agent.token_hash = hash_token(token)
            db.commit()
            db.refresh(agent)
            out = self._to_dict(agent)
            if token:
                out["token"] = token
            return out
        finally:
            db.close()

    def update(
        self,
        agent_id: str,
        status: Optional[str] = None,
        project_ids: Optional[List[str]] = None,
        execution_level: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        db = SessionLocal()
        try:
            agent = db.query(Agent).filter(Agent.id == agent_id).first()
            if not agent:
                return None
            if status is not None:
                agent.status = status
            if project_ids is not None:
                agent.project_ids = project_ids
            if execution_level is not None:
                if execution_level not in EXECUTION_LEVELS:
                    raise ValueError(f"execution_level must be one of {EXECUTION_LEVELS}")
                agent.execution_level = execution_level
            agent.last_seen_at = datetime.utcnow()
            db.commit()
            db.refresh(agent)
            return self._to_dict(agent)
        finally:
            db.close()

    def touch(self, agent_id: str) -> None:
        db = SessionLocal()
        try:
            agent = db.query(Agent).filter(Agent.id == agent_id).first()
            if agent:
                agent.last_seen_at = datetime.utcnow()
                if agent.status == "offline":
                    agent.status = "online"
                db.commit()
        finally:
            db.close()

    def revoke(self, agent_id: str) -> bool:
        db = SessionLocal()
        try:
            agent = db.query(Agent).filter(Agent.id == agent_id).first()
            if not agent:
                return False
            agent.revoked = True
            agent.status = "offline"
            agent.token_hash = None
            db.commit()
            return True
        finally:
            db.close()

    @staticmethod
    def _to_dict(row: Optional[Agent]) -> Optional[Dict[str, Any]]:
        if not row:
            return None
        return {
            "id": row.id,
            "name": row.name,
            "agent_type": row.agent_type,
            "capabilities": row.capabilities or [],
            "status": row.status,
            "project_ids": row.project_ids or [],
            "execution_level": row.execution_level or "supervised",
            "revoked": bool(row.revoked),
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "last_seen_at": row.last_seen_at.isoformat() if row.last_seen_at else None,
        }


registry = AgentRegistry()
