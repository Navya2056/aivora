"""Projects, hand-off briefs and the change ledger."""

from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from app.auth import Principal
from app.db import SessionLocal
from app.events import bus
from app.handoff import gitops
from app.models import Change, Handoff, Project, Run
from app.schemas import HandoffUpsert, ProjectCreate, StepUpdate


# ----------------------------------------------------------------- projects
def project_to_dict(p: Project) -> Dict[str, Any]:
    return {"id": p.id, "name": p.name, "description": p.description, "repo_path": p.repo_path, "rules": p.rules or [],
            "standin_agent_id": p.standin_agent_id, "standin_model": p.standin_model,
            "created_at": p.created_at.isoformat() if p.created_at else None}


def upsert_project(data: ProjectCreate) -> Dict[str, Any]:
    repo = None
    if data.repo_path:
        if not gitops.is_repo(data.repo_path):
            raise HTTPException(status_code=422, detail=f"Not a git repository: {data.repo_path}")
        repo = gitops.toplevel(data.repo_path)
    db = SessionLocal()
    try:
        p = db.query(Project).filter(Project.id == data.id).first() or Project(id=data.id, created_at=datetime.utcnow())
        p.name, p.description, p.repo_path, p.rules = data.name, data.description, repo, data.rules
        p.standin_agent_id, p.standin_model = data.standin_agent_id, data.standin_model
        db.merge(p)
        db.commit()
        return project_to_dict(db.query(Project).filter(Project.id == data.id).first())
    finally:
        db.close()


def list_projects(principal: Principal) -> List[Dict[str, Any]]:
    db = SessionLocal()
    try:
        return [project_to_dict(p) for p in db.query(Project).all() if principal.can_access_project(p.id)]
    finally:
        db.close()


def get_project(project_id: str) -> Optional[Project]:
    db = SessionLocal()
    try:
        return db.query(Project).filter(Project.id == project_id).first()
    finally:
        db.close()


def project_for_path(path: str) -> Optional[Project]:
    """Find the project whose repo contains `path` (used by hooks that only know the cwd)."""
    try:
        target = Path(gitops.toplevel(path)).resolve()
    except Exception:
        target = Path(path).resolve()
    db = SessionLocal()
    try:
        for p in db.query(Project).filter(Project.repo_path.isnot(None)).all():
            if Path(p.repo_path).resolve() == target:
                return p
        return None
    finally:
        db.close()


# ----------------------------------------------------------------- hand-offs
def handoff_to_dict(h: Handoff) -> Dict[str, Any]:
    return {"id": h.id, "project_id": h.project_id, "author_id": h.author_id, "goal": h.goal, "context": h.context,
            "steps": h.steps or [], "rules": h.rules or [], "allowed_paths": h.allowed_paths or [], "checks": h.checks or [],
            "status": h.status, "created_at": h.created_at.isoformat() if h.created_at else None,
            "updated_at": h.updated_at.isoformat() if h.updated_at else None}


def current_handoff(project_id: str) -> Optional[Handoff]:
    db = SessionLocal()
    try:
        return (db.query(Handoff).filter(Handoff.project_id == project_id, Handoff.status != "closed")
                .order_by(Handoff.updated_at.desc()).first())
    finally:
        db.close()


def auto_register(repo_path: str, lead_id: str = "claude", standin_id: str = "opencode") -> Optional[Project]:
    """Register a git repo as a project (id from the folder name) and add the lead + stand-in agents to it."""
    import re

    from app.models import Agent

    if not gitops.is_repo(repo_path):
        return None
    top = gitops.toplevel(repo_path)
    existing = project_for_path(top)
    if existing:
        return existing
    base = re.sub(r"[^a-z0-9._-]+", "-", Path(top).name.lower()).strip("-") or "project"
    db = SessionLocal()
    try:
        pid, n = base, 2
        while db.query(Project).filter(Project.id == pid).first():
            pid, n = f"{base}-{n}", n + 1
        db.add(Project(id=pid, name=Path(top).name, description="Auto-registered at hand-off", repo_path=top,
                       rules=[], standin_agent_id=standin_id, created_at=datetime.utcnow()))
        for aid in (lead_id, standin_id):
            a = db.query(Agent).filter(Agent.id == aid).first()
            if a:
                a.project_ids = sorted(set(a.project_ids or []) | {pid})
            else:  # no token: it is created only so it can be assigned; the owner rotates a token if needed
                db.add(Agent(id=aid, name=aid, agent_type=aid, capabilities=["coding"], status="offline",
                             project_ids=[pid], created_at=datetime.utcnow()))
        db.commit()
        bus.emit(None, "project.auto_registered", f"Project {pid} registered for {top}")
        return db.query(Project).filter(Project.id == pid).first()
    finally:
        db.close()


def _clip(text: str, limit: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def auto_handoff(project: Project, session: Dict[str, Any], lead_id: str = "claude", explicit_within_hours: float = 6):
    """Build the brief from Claude's transcript, unless Claude wrote an explicit brief recently."""
    from datetime import timedelta

    current = current_handoff(project.id)
    if current and current.author_id != f"{lead_id} (auto)" and current.updated_at >= datetime.utcnow() - timedelta(hours=explicit_within_hours):
        return handoff_to_dict(current)  # Claude's own brief is more precise
    repo = Path(project.repo_path)

    def rel(p: str) -> str:
        try:
            return Path(p).resolve().relative_to(repo).as_posix()
        except Exception:
            return p

    requests = [r for r in session.get("requests") or [] if r.strip()]
    goal = "Finish the work Claude was doing when it hit its usage limit."
    if requests:
        goal += f"\n\nThe user's latest request:\n{_clip(requests[-1], 2000)}"
    ctx = []
    if session.get("title"):
        ctx.append(f"Session: {session['title']}")
    if len(requests) > 1:
        ctx.append("What the user asked earlier in the session (oldest first):")
        ctx += [f"- {_clip(r, 800)}" for r in requests[:-1]]
    msgs = [m for m in session.get("recent_assistant") or [] if m.strip()]
    if msgs:
        ctx.append("\nClaude's last messages (oldest first; the last one is where it stopped):")
        ctx += [f"---\n{_clip(m, 1500)}" for m in msgs]
    files = [rel(f) for f in session.get("files") or []]
    if files:
        ctx.append("\nFiles Claude edited in this session (its unsaved edits are already in your folder):")
        ctx += [f"- {f}" for f in files[-40:]]
    plan = [{"text": _clip(s.get("text", ""), 500), "status": s.get("status", "todo")} for s in session.get("plan") or [] if s.get("text")]
    if not plan or all(s["status"] == "done" for s in plan):
        plan.append({"text": "From the conversation above, work out what Claude had not finished yet and finish it. "
                             "If nothing is left, change nothing and say so in your report.", "status": "todo"})
    from app.auth import Principal
    from app.schemas import HandoffStep, HandoffUpsert

    data = HandoffUpsert(project_id=project.id, goal=goal, context="\n".join(ctx), steps=[HandoffStep(**s) for s in plan],
                         rules=["This brief was built automatically from Claude's session transcript. Follow the user's requests "
                                "and Claude's task list; where they are unclear, do less, not more, and explain in your report."],
                         allowed_paths=[], checks=[])
    h = upsert_handoff(data, Principal(id=f"{lead_id} (auto)", project_ids=[project.id]))
    return h


def most_recent_open_handoff(within_hours: float) -> Optional[Handoff]:
    from datetime import timedelta

    db = SessionLocal()
    try:
        cutoff = datetime.utcnow() - timedelta(hours=within_hours)
        return (db.query(Handoff).filter(Handoff.status == "open", Handoff.updated_at >= cutoff)
                .order_by(Handoff.updated_at.desc()).first())
    finally:
        db.close()


def upsert_handoff(data: HandoffUpsert, author: Principal) -> Dict[str, Any]:
    """Create or replace the open brief for a project. The lead calls this as it works."""
    if not author.can_access_project(data.project_id):
        raise HTTPException(status_code=404, detail="Project not found")
    db = SessionLocal()
    try:
        now = datetime.utcnow()
        h = (db.query(Handoff).filter(Handoff.project_id == data.project_id, Handoff.status == "open")
             .order_by(Handoff.updated_at.desc()).first())
        if not h:
            h = Handoff(project_id=data.project_id, created_at=now)
            db.add(h)
        h.author_id = author.id
        h.goal, h.context = data.goal, data.context
        h.steps = [s.model_dump() for s in data.steps]
        h.rules, h.allowed_paths, h.checks = data.rules, data.allowed_paths, data.checks
        h.status, h.updated_at = "open", now
        db.commit()
        db.refresh(h)
        bus.emit(author.id, "handoff.updated", f"Hand-off brief updated: {data.goal[:100]}", task_id=h.id)
        return handoff_to_dict(h)
    finally:
        db.close()


def update_step(handoff_id: str, upd: StepUpdate, who: Principal) -> Dict[str, Any]:
    db = SessionLocal()
    try:
        h = db.query(Handoff).filter(Handoff.id == handoff_id).first()
        if not h or not who.can_access_project(h.project_id):
            raise HTTPException(status_code=404, detail="Hand-off not found")
        steps = list(h.steps or [])
        if upd.index >= len(steps):
            raise HTTPException(status_code=422, detail="No such step")
        steps[upd.index] = {**steps[upd.index], "status": upd.status, "note": upd.note, "by": who.id}
        h.steps, h.updated_at = steps, datetime.utcnow()
        db.commit()
        return handoff_to_dict(h)
    finally:
        db.close()


def close_handoff(handoff_id: str, who: Principal) -> None:
    db = SessionLocal()
    try:
        h = db.query(Handoff).filter(Handoff.id == handoff_id).first()
        if not h or not who.can_access_project(h.project_id):
            raise HTTPException(status_code=404, detail="Hand-off not found")
        h.status, h.updated_at = "closed", datetime.utcnow()
        db.commit()
    finally:
        db.close()


# ----------------------------------------------------------------- ledger
def record_changes(project_id: str, agent_id: str, repo: str, base: str, head: str, *, run_id=None, handoff_id=None,
                   branch=None, allowed_paths: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    files = gitops.diff_files(repo, base, head)
    db = SessionLocal()
    try:
        out = []
        for f in files:
            outside = not gitops.in_scope(f["path"], allowed_paths or [])
            db.add(Change(project_id=project_id, agent_id=agent_id, run_id=run_id, handoff_id=handoff_id, commit=head,
                          branch=branch, path=f["path"], change_type=f["change_type"], lines_added=f["lines_added"],
                          lines_removed=f["lines_removed"], outside_scope=outside, created_at=datetime.utcnow()))
            out.append({**f, "outside_scope": outside})
        db.commit()
        return out
    finally:
        db.close()


def ledger(principal: Principal, project_id: Optional[str] = None, agent_id: Optional[str] = None,
           since: Optional[datetime] = None, limit: int = 500) -> List[Dict[str, Any]]:
    db = SessionLocal()
    try:
        q = db.query(Change)
        if project_id:
            q = q.filter(Change.project_id == project_id)
        if agent_id:
            q = q.filter(Change.agent_id == agent_id)
        if since:
            q = q.filter(Change.created_at >= since)
        rows = q.order_by(Change.created_at.desc()).limit(limit).all()
        return [{"agent_id": c.agent_id, "project_id": c.project_id, "run_id": c.run_id, "handoff_id": c.handoff_id,
                 "commit": c.commit, "branch": c.branch, "path": c.path, "change_type": c.change_type,
                 "lines_added": int(c.lines_added), "lines_removed": int(c.lines_removed),
                 "outside_scope": bool(c.outside_scope), "at": c.created_at.isoformat()}
                for c in rows if principal.can_access_project(c.project_id)]
    finally:
        db.close()


# ----------------------------------------------------------------- report for the returning lead
def run_to_dict(r: Run) -> Dict[str, Any]:
    return {"id": r.id, "handoff_id": r.handoff_id, "project_id": r.project_id, "agent_id": r.agent_id, "trigger": r.trigger,
            "status": r.status, "base_commit": r.base_commit, "branch": r.branch, "worktree_path": r.worktree_path,
            "result_commit": r.result_commit, "exit_code": r.exit_code, "agent_summary": r.agent_summary,
            "checks_result": r.checks_result or [], "violations": r.violations or [], "log_path": r.log_path,
            "seen_by_lead": bool(r.seen_by_lead), "merged": bool(r.merged),
            "model_used": r.model_used, "models_tried": r.models_tried or [],
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "started_at": r.started_at.isoformat() if r.started_at else None,
            "finished_at": r.finished_at.isoformat() if r.finished_at else None}


def list_runs(principal: Principal, project_id: Optional[str] = None, unseen_only: bool = False) -> List[Dict[str, Any]]:
    db = SessionLocal()
    try:
        q = db.query(Run)
        if project_id:
            q = q.filter(Run.project_id == project_id)
        if unseen_only:
            q = q.filter(Run.seen_by_lead.is_(False))
        rows = q.order_by(Run.created_at.desc()).all()
        return [run_to_dict(r) for r in rows if principal.can_access_project(r.project_id)]
    finally:
        db.close()


def mark_seen(run_ids: List[str]) -> None:
    db = SessionLocal()
    try:
        for r in db.query(Run).filter(Run.id.in_(run_ids)).all():
            if r.status not in ("queued", "running"):
                r.seen_by_lead = True
        db.commit()
    finally:
        db.close()


def report_markdown(principal: Principal, project_id: Optional[str] = None, unseen_only: bool = True) -> str:
    """What every stand-in did, written for the lead agent coming back from its limit."""
    runs = list_runs(principal, project_id, unseen_only)
    if not runs:
        return ""
    lines = ["# AIVORA: work done by other agents while you were away", "",
             "You hit your usage limit and a stand-in continued your work on a separate branch. Before you go on: "
             "review each branch's diff below, tell Navya in a few lines what the stand-in did and anything wrong with it, "
             "and do not merge a stand-in branch without her OK. Then acknowledge with the `AIVORA` MCP tool "
             "`away_report(acknowledge=true)` (or `scripts/AIVORA.py report --ack`).", ""]
    for r in runs:
        lines.append(f"## {r['agent_id']} · project `{r['project_id']}` · {r['status']} · trigger: {r['trigger']}")
        lines.append(f"- run `{r['id'][:8]}` · started {r['started_at'] or '-'} · finished {r['finished_at'] or '-'}")
        lines.append(f"- branch `{r['branch']}` (from `{(r['base_commit'] or '')[:10]}`) → commit `{(r['result_commit'] or 'none')[:10]}`")
        lines.append(f"- worktree: `{r['worktree_path']}`")
        if r.get("model_used"):
            skipped = [m for m in r.get("models_tried", []) if m != r["model_used"]]
            lines.append(f"- model: `{r['model_used']}`" + (f" (unavailable first: {', '.join(skipped)})" if skipped else ""))
        changes = [c for c in ledger(principal, r["project_id"]) if c["run_id"] == r["id"]]
        if changes:
            lines.append("- files changed (computed by AIVORA from git, not self-reported):")
            for c in changes:
                flag = "  ⚠ OUTSIDE ALLOWED PATHS" if c["outside_scope"] else ""
                lines.append(f"  - {c['change_type']} `{c['path']}` (+{c['lines_added']} −{c['lines_removed']}){flag}")
        elif r["status"] not in ("queued", "running"):
            lines.append("- no file changes")
        for ch in r["checks_result"]:
            lines.append(f"- check `{ch['command']}` → {'PASS' if ch['ok'] else 'FAIL'} (exit {ch['exit_code']})")
        if r["violations"]:
            lines.append(f"- ⚠ rule violations: {', '.join(r['violations'])}")
        if r["agent_summary"]:
            lines.append("- the agent's own report (unverified):")
            lines.extend("  > " + ln for ln in r["agent_summary"].strip().splitlines()[:60])
        lines.append(f"- review: `git diff {(r['base_commit'] or '')[:10]} {r['branch']}` · nothing is merged until you and the owner decide")
        lines.append("")
    return "\n".join(lines)
