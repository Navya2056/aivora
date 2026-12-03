"""Permission engine: manual / supervised / autonomous execution control.

State lives in the database (tasks.approval_state), so approvals survive a restart.

- manual / supervised: every task needs an owner approval before it may run.
- autonomous: a task may start without approval only if the *creating agent* has
  been granted the autonomous level by the owner. Agents cannot raise their own level.
"""

from typing import Any, Dict, Optional

from app.db import SessionLocal
from app.models import Task

APPROVAL_REQUIRED_ACTIONS = {"task.execute", "task.deploy", "task.delete", "task.merge", "app.launch"}
# Never allowed for any agent, whatever the mode. Only the human does these.
ALWAYS_DENIED_ACTIONS = {"task.deploy", "git.push", "server.write", "permissions.change"}


class PermissionDecision:
    def __init__(self, allowed: bool, requires_approval: bool, level: str, reason: str):
        self.allowed = allowed
        self.requires_approval = requires_approval
        self.level = level
        self.reason = reason

    def to_dict(self) -> Dict[str, Any]:
        return {"allowed": self.allowed, "requires_approval": self.requires_approval, "level": self.level, "reason": self.reason}


class PermissionEngine:
    @staticmethod
    def effective_mode(requested: str, creator_level: str) -> str:
        """An agent can ask for autonomous mode but only gets it if the owner granted that level."""
        if requested == "autonomous" and creator_level != "autonomous":
            return "supervised"
        return requested

    def can_execute(self, task_id: str) -> bool:
        db = SessionLocal()
        try:
            t = db.query(Task).filter(Task.id == task_id).first()
            return bool(t and t.status == "running" and t.approval_state in ("approved", "not_required"))
        finally:
            db.close()

    def check(self, level: str, action: str, task_id: Optional[str] = None) -> PermissionDecision:
        if action in ALWAYS_DENIED_ACTIONS:
            return PermissionDecision(False, False, level, f"{action} is reserved for the human owner")
        if action in APPROVAL_REQUIRED_ACTIONS:
            if task_id and self.can_execute(task_id):
                return PermissionDecision(True, False, level, f"Execution approved for task {task_id}")
            return PermissionDecision(False, True, level, f"Approval required for {action} (level: {level})")
        return PermissionDecision(True, False, level, f"Allowed: {action}")


permission_engine = PermissionEngine()
