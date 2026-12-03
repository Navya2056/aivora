"""AIVORA REST API v1. Every route needs a bearer token (owner or agent)."""

from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import PlainTextResponse, StreamingResponse

from app.agents.registry import registry
from app.auth import Principal, current_principal, require_owner, require_project
from app.communication.hub import hub
from app.desktop import apps as desktop_apps
from app.events import bus, sse_stream
from app.handoff import runner, service
from app.ingestion.notifications import ingest as ingest_notifications, list_notifications
from app.memory.engine import memory_engine
from app.memory.retrieval import build_context
from app.models import Approval
from app.orchestrator import executor
from app.orchestrator.tasks import task_manager
from app.db import SessionLocal
from app.schemas import (
    AgentCreate, AgentOut, AgentUpdate, AgentWithToken, ApprovalOut, ContextPackage, ConversationOut, DesktopAppOut, DispatchRequest,
    HandoffUpsert, MemoryCreate, MemoryOut, MemorySearchRequest, MessageCreate, NotificationIngestRequest,
    NotificationOut, ProjectCreate, StepUpdate, TaskCreate, TaskOut, TaskStepOut,
)

router = APIRouter(prefix="/api/v1", tags=["v1"])


@router.get("/health")
def health() -> dict:
    return {"status": "ok", "service": "AIVORA"}


@router.get("/whoami")
def whoami(p: Principal = Depends(current_principal)) -> dict:
    if not p.is_owner:
        registry.touch(p.id)
    return {"id": p.id, "is_owner": p.is_owner, "project_ids": p.project_ids, "execution_level": p.execution_level}


# ------------------------------------------------------------------ agents (owner manages)
@router.post("/agents", response_model=AgentWithToken)
def create_agent(payload: AgentCreate, rotate_token: bool = True, _: Principal = Depends(require_owner)):
    try:
        agent = registry.register(payload.name, payload.agent_type, payload.capabilities, payload.project_ids,
                                  payload.execution_level, rotate_token=rotate_token)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    bus.emit(agent["id"], "agent.registered", f"Agent registered: {agent['name']}")
    return AgentWithToken(**agent)


@router.get("/agents", response_model=List[AgentOut])
def list_agents(p: Principal = Depends(current_principal)):
    agents = registry.list_agents()
    if not p.is_owner:
        agents = [a for a in agents if a["id"] == p.id or set(a["project_ids"]) & set(p.project_ids)]
    return [AgentOut(**a) for a in agents]


@router.get("/agents/{agent_id}", response_model=AgentOut)
def get_agent(agent_id: str, p: Principal = Depends(current_principal)):
    a = registry.get_agent(agent_id)
    if not a or not (p.is_owner or a["id"] == p.id or set(a["project_ids"]) & set(p.project_ids)):
        raise HTTPException(status_code=404, detail="Agent not found")
    return AgentOut(**a)


@router.patch("/agents/{agent_id}", response_model=AgentOut)
def update_agent(agent_id: str, payload: AgentUpdate, _: Principal = Depends(require_owner)):
    try:
        a = registry.update(agent_id, status=payload.status, project_ids=payload.project_ids, execution_level=payload.execution_level)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    if not a:
        raise HTTPException(status_code=404, detail="Agent not found")
    bus.emit(agent_id, "agent.updated", f"Agent updated by owner: {agent_id}")
    return AgentOut(**a)


@router.post("/agents/{agent_id}/disconnect", response_model=AgentOut)
def disconnect_agent(agent_id: str, p: Principal = Depends(current_principal)):
    if not p.is_owner and p.id != agent_id:
        raise HTTPException(status_code=403, detail="Agents can only disconnect themselves")
    a = registry.update(agent_id, status="offline")
    if not a:
        raise HTTPException(status_code=404, detail="Agent not found")
    bus.emit(agent_id, "agent.disconnected", f"Agent disconnected: {agent_id}")
    return AgentOut(**a)


@router.post("/agents/{agent_id}/revoke")
def revoke_agent(agent_id: str, _: Principal = Depends(require_owner)) -> dict:
    if not registry.revoke(agent_id):
        raise HTTPException(status_code=404, detail="Agent not found")
    bus.emit(agent_id, "agent.revoked", f"Agent token revoked: {agent_id}")
    return {"revoked": agent_id}


# ------------------------------------------------------------------ messages
@router.post("/messages")
def send_message(message: MessageCreate, p: Principal = Depends(current_principal)) -> dict:
    recipient = registry.get_agent(message.recipient_id)
    if not recipient or not (p.is_owner or set(recipient["project_ids"]) & set(p.project_ids)):
        raise HTTPException(status_code=404, detail="Recipient not found")
    sender = message.sender_id if (p.is_owner and message.sender_id) else p.id
    return hub.send(sender_id=sender, recipient_id=message.recipient_id, content=message.content, task_id=message.task_id)


@router.get("/conversations", response_model=List[ConversationOut])
def list_conversations(agent_id: Optional[str] = None, p: Principal = Depends(current_principal)):
    who = agent_id if p.is_owner else p.id
    return [ConversationOut(**c) for c in hub.conversations_for(who)]


@router.get("/conversations/{conversation_id}/messages")
def get_messages(conversation_id: str, p: Principal = Depends(current_principal)) -> List[dict]:
    if not p.is_owner and not hub.is_participant(conversation_id, p.id):
        raise HTTPException(status_code=404, detail="Conversation not found")
    return hub.messages(conversation_id)


# ------------------------------------------------------------------ memory
@router.post("/memories", response_model=MemoryOut)
def save_memory(memory: MemoryCreate, p: Principal = Depends(current_principal)):
    require_project(p, memory.project_id)
    data = memory.model_dump()
    data["source"] = memory.source if p.is_owner else p.id  # provenance can't be forged
    saved = memory_engine.save(data)
    bus.emit(data["source"], "memory.saved", f"Memory saved in {memory.project_id}: {memory.subject or memory.content[:80]}")
    return MemoryOut(**saved)


@router.post("/memories/search", response_model=ContextPackage)
def search_memories(req: MemorySearchRequest, p: Principal = Depends(current_principal)):
    return build_context(p, req.project_id, req.query, req.top_k)


@router.post("/memories/recall")
def recall_memories(body: dict = Body(...), p: Principal = Depends(current_principal)) -> dict:
    """Search every project the caller can access; each hit carries its project_id."""
    from app.memory.retrieval import recall

    query = (body.get("query") or "").strip()
    if not query:
        raise HTTPException(status_code=422, detail="query required")
    top_k = max(1, min(int(body.get("top_k") or 8), 50))
    return {"query": query, "memories": [h.model_dump(mode="json") for h in recall(p, query, top_k)]}


@router.post("/sessions/capture")
def capture_session(body: dict = Body(...), p: Principal = Depends(require_owner)) -> dict:
    """Save a finished Claude Code / OpenCode session as one memory (called by the SessionEnd hook)."""
    from app.memory.sessions import SessionCapture, capture

    try:
        data = SessionCapture(**body)
    except Exception as e:
        raise HTTPException(status_code=422, detail=str(e))
    result = capture(data, p)
    bus.emit(data.tool, "memory.session_captured", f"Session saved to {result['project_id']}: {data.title[:80]}")
    return result


@router.get("/memories", response_model=List[MemoryOut])
def list_memories(project_id: Optional[str] = None, memory_type: Optional[str] = None, tags: Optional[str] = None,
                  p: Principal = Depends(current_principal)):
    tag_list = [t.strip() for t in (tags or "").split(",") if t.strip()] or None
    return [MemoryOut(**m) for m in memory_engine.list(p, project_id=project_id, memory_type=memory_type, tags=tag_list)]


# ------------------------------------------------------------------ tasks
@router.post("/tasks", response_model=TaskOut)
def create_task(task: TaskCreate, p: Principal = Depends(current_principal)):
    created = task_manager.create(task, p)
    if created.status.value == "running":  # autonomous tasks start without approval
        executor.enqueue(created.id)
    return created


@router.get("/tasks", response_model=List[TaskOut])
def list_tasks(status: Optional[str] = None, assignee_id: Optional[str] = None, approval_state: Optional[str] = None,
               p: Principal = Depends(current_principal)):
    tasks = task_manager.list(p, status=status, assignee_id=assignee_id)
    return [t for t in tasks if not approval_state or t.approval_state.value == approval_state]


@router.get("/tasks/{task_id}", response_model=TaskOut)
def get_task(task_id: str, p: Principal = Depends(current_principal)):
    return task_manager.get_visible(task_id, p)


@router.get("/tasks/{task_id}/steps", response_model=List[TaskStepOut])
def get_task_steps(task_id: str, limit: int = 200, p: Principal = Depends(current_principal)):
    task_manager.get_visible(task_id, p)
    return executor.list_steps(task_id, limit=limit)


@router.post("/tasks/{task_id}/approve", response_model=TaskOut)
def approve_task(task_id: str, p: Principal = Depends(require_owner)):
    t = task_manager.approve(task_id, p)
    if not t:
        raise HTTPException(status_code=404, detail="Task not found")
    executor.enqueue(task_id)
    return t


@router.post("/tasks/{task_id}/reject", response_model=TaskOut)
def reject_task(task_id: str, p: Principal = Depends(require_owner)):
    t = task_manager.reject(task_id, p)
    if not t:
        raise HTTPException(status_code=404, detail="Task not found")
    return t


@router.post("/tasks/{task_id}/cancel", response_model=TaskOut)
def cancel_task(task_id: str, p: Principal = Depends(current_principal)):
    t = task_manager.cancel(task_id, p)
    if not t:
        raise HTTPException(status_code=404, detail="Task not found")
    executor.cancel(task_id)
    return t


@router.post("/tasks/{task_id}/complete", response_model=TaskOut)
def complete_task(task_id: str, action: dict = Body(default={}), p: Principal = Depends(current_principal)):
    t = task_manager.complete(task_id, p, action.get("summary"))
    if not t:
        raise HTTPException(status_code=404, detail="Task not found")
    return t


# ------------------------------------------------------------------ companion
@router.post("/ingest/notifications")
def ingest_desktop_notifications(data: NotificationIngestRequest, _: Principal = Depends(require_owner)) -> dict:
    """Read the local notification inbox, classify new items, and create supervised tasks."""
    return ingest_notifications(data, _)


@router.get("/notifications", response_model=List[NotificationOut])
def list_desktop_notifications(limit: int = 50, _: Principal = Depends(require_owner)):
    return list_notifications(_, limit=limit)


@router.get("/approvals", response_model=List[ApprovalOut])
def list_approvals(p: Principal = Depends(current_principal)):
    db = SessionLocal()
    try:
        from app.models import Task
        rows = (
            db.query(Approval)
            .join(Task, Task.id == Approval.task_id)
            .order_by(Approval.status.asc(), Approval.decided_at.desc())
            .all()
        )
        return [a for a in rows if p.can_access_project(
            db.query(Task.project_id).filter(Task.id == a.task_id).scalar()
        )]
    finally:
        db.close()


@router.post("/approvals/{approval_id}/decide", response_model=ApprovalOut)
def decide_approval(approval_id: str, action: dict = Body(...), p: Principal = Depends(require_owner)):
    decision = str(action.get("decision", "")).lower()
    if decision not in ("approve", "reject"):
        raise HTTPException(status_code=422, detail="decision must be approve or reject")
    db = SessionLocal()
    try:
        appr = db.query(Approval).filter(Approval.id == approval_id).first()
        if not appr or appr.status != "pending":
            raise HTTPException(status_code=404, detail="Pending approval not found")
        task_id = appr.task_id
    finally:
        db.close()

    task = task_manager.approve(task_id, p) if decision == "approve" else task_manager.reject(task_id, p)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    db = SessionLocal()
    try:
        appr = db.query(Approval).filter(Approval.id == approval_id).first()
        if appr:
            appr.decision_comment = str(action.get("comment") or "")[:2000] or None
            db.commit()
            db.refresh(appr)
        result_appr = appr
    finally:
        db.close()

    # Start the executor only after this request has finished writing, so its
    # thread cannot race this request on the shared SQLite connection.
    if decision == "approve":
        executor.enqueue(task_id)
    return result_appr


# ------------------------------------------------------------------ desktop apps
@router.post("/desktop/apps/sync")
def sync_desktop_apps(p: Principal = Depends(require_owner)) -> dict:
    """Re-scan the OS for installed applications (including ones installed since last sync)."""
    return desktop_apps.sync_catalog(p)


@router.get("/desktop/apps", response_model=List[DesktopAppOut])
def list_desktop_apps(search: str = "", limit: int = 200, p: Principal = Depends(current_principal)):
    return desktop_apps.list_apps(p, search=search, limit=limit)


@router.post("/desktop/apps/launch")
def launch_desktop_app(data: dict = Body(...), p: Principal = Depends(require_owner)) -> dict:
    """Launch an application by name or id. Only catalog .exe targets are accepted."""
    name = str(data.get("name") or data.get("app") or "")
    if not name:
        raise HTTPException(status_code=422, detail="name is required")
    args = data.get("args") or []
    if not isinstance(args, list):
        raise HTTPException(status_code=422, detail="args must be a list")
    return desktop_apps.launch(name, p, args=args)


# ------------------------------------------------------------------ projects
@router.post("/projects")
def upsert_project(data: ProjectCreate, _: Principal = Depends(require_owner)) -> dict:
    return service.upsert_project(data)


@router.get("/projects")
def list_projects(p: Principal = Depends(current_principal)) -> List[dict]:
    return service.list_projects(p)


# ------------------------------------------------------------------ hand-offs
@router.put("/handoffs")
def upsert_handoff(data: HandoffUpsert, p: Principal = Depends(current_principal)) -> dict:
    return service.upsert_handoff(data, p)


@router.get("/handoffs/current")
def get_current_handoff(project_id: str, p: Principal = Depends(current_principal)) -> dict:
    require_project(p, project_id)
    h = service.current_handoff(project_id)
    if not h:
        raise HTTPException(status_code=404, detail="No open hand-off")
    return service.handoff_to_dict(h)


@router.post("/handoffs/{handoff_id}/steps")
def update_step(handoff_id: str, upd: StepUpdate, p: Principal = Depends(current_principal)) -> dict:
    return service.update_step(handoff_id, upd, p)


@router.post("/handoffs/{handoff_id}/close")
def close_handoff(handoff_id: str, p: Principal = Depends(current_principal)) -> dict:
    service.close_handoff(handoff_id, p)
    return {"closed": handoff_id}


@router.post("/handoffs/dispatch")
def dispatch(req: DispatchRequest, p: Principal = Depends(require_owner)) -> dict:
    """Start the stand-in. Owner-only: the hook script runs with the owner's token."""
    project_id = req.project_id
    if not project_id and req.repo_path:
        proj = service.project_for_path(req.repo_path)
        if not proj and req.auto_register:
            proj = service.auto_register(req.repo_path)
        if not proj and req.create_repo and req.session:
            from app.handoff import gitops

            for folder in gitops.work_folder_candidates(req.session.get("files") or [], req.session.get("cwd") or req.repo_path):
                repo, why = gitops.safe_init(str(folder))  # highest folder first; a refusal (size) tries one level down
                bus.emit(None, "repo.created" if repo else "repo.refused", why)
                if repo:
                    proj = service.auto_register(repo)
                    break
        if proj:
            project_id = proj.id
        elif req.recent_hours:
            # The lead's session may run outside the repo (e.g. in the home folder): fall back to the
            # open brief it updated most recently, if that was recent enough to be the current work.
            recent = service.most_recent_open_handoff(req.recent_hours)
            if recent:
                project_id = recent.project_id
        if not project_id:
            raise HTTPException(status_code=404, detail=f"No AIVORA project for {req.repo_path} and no recent open brief")
    if not project_id:
        raise HTTPException(status_code=422, detail="project_id or repo_path required")
    if req.session:
        proj = service.get_project(project_id)
        if proj and proj.repo_path:
            service.auto_handoff(proj, req.session)
    if not project_id:
        raise HTTPException(status_code=422, detail="project_id or repo_path required")
    return runner.dispatch(project_id, trigger=req.trigger, agent_id=req.agent_id, model=req.model)


@router.get("/models")
def models(_: Principal = Depends(require_owner)) -> dict:
    """The stand-in model chains: default, per project, and what each expands to right now."""
    from app.handoff.runner import available_models, default_chain, expand_chain

    avail = available_models()
    default = default_chain()
    projects = {p["id"]: p.get("standin_model") or None for p in service.list_projects(_)}
    return {
        "available": avail,
        "default": default,
        "default_expanded": expand_chain(default, avail),
        "projects": {pid: {"chain": ch or "(default)", "expanded": expand_chain(ch or default, avail)} for pid, ch in projects.items()},
    }


# ------------------------------------------------------------------ runs, ledger, report
@router.get("/runs")
def list_runs(project_id: Optional[str] = None, unseen: bool = False, p: Principal = Depends(current_principal)) -> List[dict]:
    return service.list_runs(p, project_id, unseen)


@router.get("/runs/{run_id}/log", response_class=PlainTextResponse)
def run_log(run_id: str, tail: int = 200, p: Principal = Depends(current_principal)) -> str:
    runs = [r for r in service.list_runs(p) if r["id"] == run_id]
    if not runs or not runs[0]["log_path"]:
        raise HTTPException(status_code=404, detail="Run not found")
    try:
        with open(runs[0]["log_path"], encoding="utf-8", errors="replace") as f:
            return "".join(f.readlines()[-tail:])
    except OSError:
        return ""


@router.post("/runs/{run_id}/cancel")
def cancel_run(run_id: str, _: Principal = Depends(require_owner)) -> dict:
    return runner.cancel(run_id)


@router.post("/runs/{run_id}/mark-merged")
def mark_merged(run_id: str, _: Principal = Depends(require_owner)) -> dict:
    from app.db import SessionLocal
    from app.models import Run

    db = SessionLocal()
    try:
        r = db.query(Run).filter(Run.id == run_id).first()
        if not r:
            raise HTTPException(status_code=404, detail="Run not found")
        r.merged = True
        db.commit()
        return service.run_to_dict(r)
    finally:
        db.close()


@router.get("/ledger")
def get_ledger(project_id: Optional[str] = None, agent_id: Optional[str] = None, since: Optional[datetime] = None,
               p: Principal = Depends(current_principal)) -> List[dict]:
    return service.ledger(p, project_id, agent_id, since)


@router.post("/ledger/record")
def record_own_changes(body: dict = Body(...), p: Principal = Depends(current_principal)) -> List[dict]:
    """An agent records its own commits (base..head) so others can see who changed what."""
    project_id = body.get("project_id")
    require_project(p, project_id)
    proj = service.get_project(project_id)
    if not proj or not proj.repo_path:
        raise HTTPException(status_code=422, detail="Project has no repo")
    agent_id = body.get("agent_id") if p.is_owner and body.get("agent_id") else p.id
    return service.record_changes(project_id, agent_id, proj.repo_path, body["base"], body.get("head", "HEAD"),
                                  branch=body.get("branch"))


@router.get("/report", response_class=PlainTextResponse)
def report(project_id: Optional[str] = None, unseen: bool = True, ack: bool = False,
           p: Principal = Depends(current_principal)) -> str:
    text = service.report_markdown(p, project_id, unseen)
    if ack:
        service.mark_seen([r["id"] for r in service.list_runs(p, project_id, unseen)])
    return text


# ------------------------------------------------------------------ events
@router.get("/events/recent")
def recent_events(limit: int = 100, _: Principal = Depends(require_owner)) -> List[dict]:
    return bus.recent(limit)


@router.get("/events")
async def events(request: Request, token: Optional[str] = None):
    # EventSource can't send headers, so the dashboard passes the owner token as a query parameter.
    from app.auth import principal_from_token

    p = principal_from_token(token) or principal_from_token((request.headers.get("authorization") or "")[7:])
    if not p or not p.is_owner:
        raise HTTPException(status_code=401, detail="Owner token required")
    return StreamingResponse(sse_stream(request), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
