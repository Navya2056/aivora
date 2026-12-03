"""A2A (Agent2Agent) discovery. Task exchange over A2A is not implemented yet: use the
REST API or MCP. The JSON-RPC endpoint answers honestly instead of pretending to work."""

from typing import Any, Dict

from fastapi import APIRouter, Request

from app.config import settings

router = APIRouter(tags=["a2a"])


@router.get("/.well-known/agent-card.json")
def agent_card() -> Dict[str, Any]:
    return {
        "name": "AIVORA",
        "description": "Local-first AI agent collaboration platform: shared memory, hand-offs between coding agents, change ledger.",
        "url": settings.public_url,
        "version": settings.APP_VERSION,
        "capabilities": {"streaming": False, "pushNotifications": False},
        "defaultInputModes": ["text"],
        "defaultOutputModes": ["text"],
        "skills": [
            {"id": "handoff", "name": "Hand-off", "description": "Continue another agent's work from its brief (via MCP / REST).", "tags": ["handoff"]},
            {"id": "memory", "name": "Shared memory", "description": "Project-scoped memory (via MCP / REST).", "tags": ["memory"]},
        ],
    }


@router.post("/a2a/v1")
async def a2a_jsonrpc(request: Request) -> Dict[str, Any]:
    try:
        body = await request.json()
    except Exception:
        body = {}
    return {"jsonrpc": "2.0", "id": body.get("id"),
            "error": {"code": -32601, "message": "A2A task exchange is not implemented yet; use /mcp or /api/v1"}}
