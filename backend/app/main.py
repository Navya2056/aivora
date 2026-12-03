"""AIVORA - local-first AI agent collaboration platform."""

import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import List, Optional

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from mcp.server.fastmcp import Context, FastMCP

from app.api.a2a import router as a2a_router
from app.api.v1 import router as v1_router
from app.auth import Principal, get_or_create_owner_token, principal_from_token
from app.config import settings
from app.db import engine, init_db
from app.events import bus

mcp = FastMCP("AIVORA", stateless_http=True)
mcp.settings.streamable_http_path = "/"


def _who(ctx: Context) -> Principal:
    """Identity for MCP calls comes from the HTTP Authorization header, like the REST API."""
    req = getattr(ctx.request_context, "request", None)
    auth = req.headers.get("authorization", "") if req is not None else ""
    p = principal_from_token(auth[7:].strip() if auth.lower().startswith("bearer ") else None)
    if not p:
        raise PermissionError("AIVORA: missing or invalid bearer token")
    return p


@mcp.tool()
def whoami(ctx: Context) -> str:
    """Show which AIVORA agent this connection is and which projects it can use."""
    p = _who(ctx)
    return json.dumps({"id": p.id, "is_owner": p.is_owner, "project_ids": p.project_ids, "execution_level": p.execution_level})


@mcp.tool()
def handoff_update(project_id: str, goal: str, steps: List[dict], ctx: Context, context: str = "",
                   rules: Optional[List[str]] = None, allowed_paths: Optional[List[str]] = None,
                   checks: Optional[List[str]] = None) -> str:
    """Write or replace the live hand-off brief for a project, so a stand-in agent can continue if you stop.
    steps: [{"text": "...", "status": "todo|doing|done|blocked", "note": "..."}] in order.
    allowed_paths: repo-relative folders/files the stand-in may change (empty = whole repo).
    checks: shell commands that must pass (e.g. "node --check public/app.js")."""
    from app.handoff.service import upsert_handoff
    from app.schemas import HandoffStep, HandoffUpsert

    h = upsert_handoff(HandoffUpsert(project_id=project_id, goal=goal, context=context,
                                     steps=[HandoffStep(**s) for s in steps], rules=rules or [],
                                     allowed_paths=allowed_paths or [], checks=checks or []), _who(ctx))
    return json.dumps({"handoff_id": h["id"], "steps": len(h["steps"]), "status": h["status"]})


@mcp.tool()
def handoff_get(project_id: str, ctx: Context) -> str:
    """Get the current open hand-off brief for a project."""
    from app.handoff.service import current_handoff, handoff_to_dict

    p = _who(ctx)
    if not p.can_access_project(project_id):
        return "not_found"
    h = current_handoff(project_id)
    return json.dumps(handoff_to_dict(h)) if h else "none"


@mcp.tool()
def handoff_step(handoff_id: str, index: int, status: str, ctx: Context, note: str = "") -> str:
    """Mark one step (0-based index) as todo | doing | done | blocked, with an optional note."""
    from app.handoff.service import update_step
    from app.schemas import StepUpdate

    h = update_step(handoff_id, StepUpdate(index=index, status=status, note=note or None), _who(ctx))
    return json.dumps(h["steps"][index])


@mcp.tool()
def away_report(ctx: Context, project_id: str = "", acknowledge: bool = False) -> str:
    """What other agents did while you were away: per run, the agent, branch, files changed (from git),
    checks, rule violations and the agent's own report. acknowledge=True marks those runs as seen."""
    from app.handoff.service import list_runs, mark_seen, report_markdown

    p = _who(ctx)
    text = report_markdown(p, project_id or None, unseen_only=True)
    if acknowledge:
        mark_seen([r["id"] for r in list_runs(p, project_id or None, True)])
    return text or "No unseen stand-in runs."


@mcp.tool()
def ledger(ctx: Context, project_id: str = "", agent_id: str = "") -> str:
    """Change ledger: which agent changed which file, in which commit and branch."""
    from app.handoff.service import ledger as _ledger

    return json.dumps(_ledger(_who(ctx), project_id or None, agent_id or None)[:300])


@mcp.tool()
def record_my_changes(project_id: str, base: str, ctx: Context, head: str = "HEAD", branch: str = "") -> str:
    """Record your own commits (base..head) in the ledger so other agents can see what you changed."""
    from app.handoff.service import get_project, record_changes

    p = _who(ctx)
    proj = get_project(project_id)
    if not proj or not p.can_access_project(project_id) or not proj.repo_path:
        return "not_found"
    return json.dumps(record_changes(project_id, p.id, proj.repo_path, base, head, branch=branch or None))


@mcp.tool()
def memory_write(project_id: str, content: str, ctx: Context, subject: str = "", memory_type: str = "knowledge",
                 confidence: float = 0.9, tags: Optional[List[str]] = None, visibility: str = "shared") -> str:
    """Save a structured memory (decision, fact, gotcha) into a project's shared memory."""
    from app.memory.engine import memory_engine

    p = _who(ctx)
    if not p.can_access_project(project_id):
        return "not_found"
    mem = memory_engine.save({"project_id": project_id, "memory_type": memory_type, "subject": subject or content[:80],
                              "content": content, "source": p.id, "confidence": confidence, "tags": tags or [],
                              "visibility": visibility})
    bus.emit(p.id, "memory.saved", f"Memory saved in {project_id}: {subject or content[:80]}")
    return f"saved:{mem['id']}"


@mcp.tool()
def memory_search(project_id: str, query: str, ctx: Context, top_k: int = 5) -> str:
    """Search a project's shared memory (only projects this agent belongs to)."""
    from app.memory.retrieval import build_context

    return build_context(_who(ctx), project_id, query, top_k).model_dump_json()


@mcp.tool()
def recall(query: str, ctx: Context, top_k: int = 8) -> str:
    """Search ALL of this agent's memory at once: the 'personal' memory (saved Claude Code / OpenCode
    sessions, decisions, preferences) plus every project it belongs to. Use this first when the user refers
    to earlier work, another tool's session, or 'what we decided'. Each hit shows its project and source."""
    from app.memory.retrieval import recall as _recall

    hits = _recall(_who(ctx), query, top_k)
    if not hits:
        return "No matching memories."
    out = []
    for h in hits:
        m = h.memory
        out.append(f"[{m.project_id} · {m.source} · {m.memory_type} · {str(m.created_at)[:16]} · score {h.score:.2f}]\n{m.content}")
    return "\n\n---\n\n".join(out)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    get_or_create_owner_token()
    bus.bind_loop(asyncio.get_running_loop())
    from app.handoff.runner import recover_interrupted

    recover_interrupted()
    from app.floor import sync_agents

    sync_agents()
    from app.chatgpt_connector import chat_mcp

    async with mcp.session_manager.run(), chat_mcp.session_manager.run():
        yield
    engine.dispose()


def create_app() -> FastAPI:
    app = FastAPI(title=settings.APP_NAME, version=settings.APP_VERSION, lifespan=lifespan)
    app.include_router(v1_router)
    app.include_router(a2a_router)
    app.mount("/mcp", mcp.streamable_http_app())

    # ChatGPT connector: OAuth + a memory/messages-only MCP server, the only paths the tunnel can reach.
    from app.chatgpt_connector import AuthGate, TunnelGate, chat_mcp, router as chatgpt_router

    app.include_router(chatgpt_router)
    app.mount("/chatgpt/mcp", AuthGate(chat_mcp.streamable_http_app()))
    app.add_middleware(TunnelGate)

    @app.get("/health")
    def health() -> JSONResponse:
        return JSONResponse({"status": "ok", "service": settings.APP_NAME, "version": settings.APP_VERSION})

    frontend_dir = Path(__file__).resolve().parent.parent.parent / "frontend"
    if frontend_dir.is_dir():
        app.mount("/", StaticFiles(directory=str(frontend_dir), html=True), name="frontend")
    return app


app = create_app()
