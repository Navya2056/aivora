"""Task orchestrator: creation, delegation, approval workflow, lifecycle.

Rules enforced here:
- the creator must belong to the task's project, and the assignee must exist and belong to it;
- autonomous mode is downgraded to supervised unless the creator holds the autonomous level;
- only pending tasks can be approved or rejected (a rejected task can't be revived);
- finished tasks can't be cancelled or completed again;
- only the assignee (or the owner) can complete a task.
"""

from datetime import datetime
from typing import List, Optional

from fastapi import HTTPException

from app.auth import Principal
from app.db import SessionLocal
from app.events import bus
from app.models import Agent, Approval, Task
from app.permissions.engine import permission_engine
from app.schemas import ApprovalState, ExecutionMode, TaskCreate, TaskOut, TaskStatus

TERMINAL = {TaskStatus.COMPLETED.value, TaskStatus.FAILED.value, TaskStatus.CANCELLED.value}


class TaskManager:
    def create(self, task: TaskCreate, principal: Principal) -> TaskOut:
        if not principal.can_access_project(task.project_id):
            raise HTTPException(status_code=404, detail="Project not found")
        db = SessionLocal()
        try:
            assignee = db.query(Agent).filter(Agent.id == task.assignee_id, Agent.revoked.is_(False)).first()
            if not assignee or task.project_id not in (assignee.project_ids or []):
                raise HTTPException(status_code=422, detail="Assignee does not exist or is not in this project")

            requested = task.execution_mode.value if hasattr(task.execution_mode, "value") else str(task.execution_mode)
            mode = permission_engine.effective_mode(requested, principal.execution_level)
            approval_required = mode != ExecutionMode.AUTONOMOUS.value
            now = datetime.utcnow()
            t = Task(
                title=task.title,
                description=task.description or "",
                project_id=task.project_id,
                creator_id=principal.id,
                assignee_id=task.assignee_id,
                status=TaskStatus.PENDING.value if approval_required else TaskStatus.RUNNING.value,
                execution_mode=mode,
                approval_state=ApprovalState.PENDING_APPROVAL.value if approval_required else ApprovalState.NOT_REQUIRED.value,
                created_at=now,
                updated_at=now,
                started_at=None if approval_required else now,
            )
            db.add(t)
            db.commit()
            db.refresh(t)
            if approval_required:
                db.add(Approval(
                    task_id=t.id,
                    action=f"task.execute:{task.title}",
                    status="pending",
                    payload={"task_id": t.id, "title": task.title, "project_id": task.project_id,
                             "assignee_id": task.assignee_id, "execution_mode": mode, "requested_mode": requested},
                ))
                db.commit()
                bus.emit(task.assignee_id, "task.approval_requested", f"Task awaiting approval: {task.title}", task_id=t.id)
            else:
                bus.emit(task.assignee_id, "task.started", f"Autonomous task started: {task.title}", task_id=t.id)
            return self._to_out(t)
        finally:
            db.close()

    def get(self, task_id: str) -> Optional[TaskOut]:
        db = SessionLocal()
        try:
            t = db.query(Task).filter(Task.id == task_id).first()
            return self._to_out(t) if t else None
        finally:
            db.close()

    def get_visible(self, task_id: str, principal: Principal) -> TaskOut:
        t = self.get(task_id)
        if not t or not principal.can_access_project(t.project_id):
            raise HTTPException(status_code=404, detail="Task not found")
        return t

    def list(self, principal: Principal, status: Optional[str] = None, assignee_id: Optional[str] = None) -> List[TaskOut]:
        db = SessionLocal()
        try:
            q = db.query(Task)
            if status:
                q = q.filter(Task.status == status)
            if assignee_id:
                q = q.filter(Task.assignee_id == assignee_id)
            rows = q.order_by(Task.created_at.desc()).all()
            return [self._to_out(t) for t in rows if principal.can_access_project(t.project_id)]
        finally:
            db.close()

    def _decide(self, task_id: str, approver: Principal, approve: bool) -> Optional[TaskOut]:
        db = SessionLocal()
        try:
            t = db.query(Task).filter(Task.id == task_id).first()
            if not t:
                return None
            if t.approval_state != ApprovalState.PENDING_APPROVAL.value or t.status != TaskStatus.PENDING.value:
                raise HTTPException(status_code=409, detail=f"Task is {t.status}/{t.approval_state}; only pending tasks can be decided")
            now = datetime.utcnow()
            if approve:
                t.approval_state, t.status, t.started_at = ApprovalState.APPROVED.value, TaskStatus.RUNNING.value, now
            else:
                t.approval_state, t.status, t.finished_at = ApprovalState.REJECTED.value, TaskStatus.CANCELLED.value, now
            t.updated_at = now
            appr = db.query(Approval).filter(Approval.task_id == t.id, Approval.status == "pending").first()
            if appr:
                appr.status = "approved" if approve else "rejected"
                appr.decided_at = now
                appr.decided_by = approver.id
            db.commit()
            db.refresh(t)
            kind = "task.approved" if approve else "task.rejected"
            bus.emit(t.assignee_id, kind, f"Task {'approved' if approve else 'rejected'}: {t.title}", task_id=t.id)
            return self._to_out(t)
        finally:
            db.close()

    def approve(self, task_id: str, approver: Principal) -> Optional[TaskOut]:
        return self._decide(task_id, approver, True)

    def reject(self, task_id: str, approver: Principal) -> Optional[TaskOut]:
        return self._decide(task_id, approver, False)

    def cancel(self, task_id: str, principal: Principal) -> Optional[TaskOut]:
        db = SessionLocal()
        try:
            t = db.query(Task).filter(Task.id == task_id).first()
            if not t or not principal.can_access_project(t.project_id):
                return None
            if not principal.is_owner and principal.id not in (t.creator_id, t.assignee_id):
                raise HTTPException(status_code=403, detail="Only the creator, assignee or owner can cancel")
            if t.status in TERMINAL:
                raise HTTPException(status_code=409, detail=f"Task already {t.status}")
            t.status = TaskStatus.CANCELLED.value
            t.finished_at = t.updated_at = datetime.utcnow()
            db.commit()
            db.refresh(t)
            bus.emit(principal.id, "task.cancelled", f"Task cancelled: {t.title}", task_id=t.id)
            return self._to_out(t)
        finally:
            db.close()

    def complete(self, task_id: str, principal: Principal, summary: Optional[str] = None) -> Optional[TaskOut]:
        db = SessionLocal()
        try:
            t = db.query(Task).filter(Task.id == task_id).first()
            if not t or not principal.can_access_project(t.project_id):
                return None
            if not principal.is_owner and principal.id != t.assignee_id:
                raise HTTPException(status_code=403, detail="Only the assignee or owner can complete a task")
            if t.status != TaskStatus.RUNNING.value:
                raise HTTPException(status_code=409, detail=f"Task is {t.status}; only running tasks can be completed")
            t.status = TaskStatus.COMPLETED.value
            t.result_summary = summary or t.result_summary
            t.finished_at = t.updated_at = datetime.utcnow()
            db.commit()
            db.refresh(t)
            bus.emit(t.assignee_id, "task.completed", f"Task completed: {t.title}", task_id=t.id)
            return self._to_out(t)
        finally:
            db.close()

    def fail(self, task_id: str, principal: Principal, summary: Optional[str] = None) -> Optional[TaskOut]:
        """Mark a running task as failed. Used by the executor, never by agents."""
        db = SessionLocal()
        try:
            t = db.query(Task).filter(Task.id == task_id).first()
            if not t or not principal.can_access_project(t.project_id):
                return None
            if t.status not in (TaskStatus.RUNNING.value, TaskStatus.PENDING.value):
                raise HTTPException(status_code=409, detail=f"Task is {t.status}; cannot fail it")
            t.status = TaskStatus.FAILED.value
            t.result_summary = (summary or "Execution failed")[:2000]
            t.finished_at = t.updated_at = datetime.utcnow()
            db.commit()
            db.refresh(t)
            bus.emit(t.assignee_id, "task.failed", f"Task failed: {t.title}", task_id=t.id)
            return self._to_out(t)
        finally:
            db.close()

    @staticmethod
    def _to_out(t: Optional[Task]) -> Optional[TaskOut]:
        if not t:
            return None
        return TaskOut(
            id=t.id, title=t.title, description=t.description or "", project_id=t.project_id,
            creator_id=t.creator_id, assignee_id=t.assignee_id, status=TaskStatus(t.status),
            execution_mode=ExecutionMode(t.execution_mode), approval_state=ApprovalState(t.approval_state),
            result_summary=t.result_summary, created_at=t.created_at, updated_at=t.updated_at,
            started_at=t.started_at, finished_at=t.finished_at,
        )


task_manager = TaskManager()
