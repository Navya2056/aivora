"""Agent Floor bridge: shows AIVORA's agents in Agent Floor's live 3D office.

Every bus event is translated into an Agent Floor event (join, status, tool, message, task,
leave) and posted to AGENT_FLOOR_URL/events by one background thread. It never blocks or
fails AIVORA: if the floor isn't running, events are dropped quietly.

Each agent sits in the room of its first project. The owner (the human) isn't shown.
"""

import json
import queue
import re
import threading
import urllib.request
from typing import Any, Dict, List, Optional

from app.config import settings

_q: "queue.Queue[Dict[str, Any]]" = queue.Queue(maxsize=1000)
_started = False
_start_lock = threading.Lock()
_MSG_RE = re.compile(r"^Message sent to (\S+): (.*)$", re.S)

# AIVORA event kind -> (floor type, floor status)
_STATUS = {
    "task.approval_requested": "waiting",
    "task.started": "working",
    "task.execution_started": "working",
    "task.completed": "done",
    "task.failed": "error",
    "task.cancelled": "idle",
    "run.dispatched": "working",
    "handoff.updated": "working",
    "oauth.approved": "done",
    "agent.updated": "idle",
}
_TOOL = {
    "memory.saved": "Memory",
    "memory.session_captured": "Memory",
    "desktop.app_launched": "Desktop",
    "desktop.catalog_synced": "Desktop",
}


def enabled() -> bool:
    return bool(settings.AGENT_FLOOR_URL.strip())


def _agent_info(agent_id: str) -> Optional[Dict[str, Any]]:
    from app.agents.registry import registry

    try:
        return registry.get_agent(agent_id)
    except Exception:
        return None


def _team(info: Optional[Dict[str, Any]]) -> str:
    projects = (info or {}).get("project_ids") or []
    return projects[0] if projects else "AIVORA"


def _agent(agent_id: str, info: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    a: Dict[str, Any] = {"id": agent_id, "source": "aivora"}
    if info:
        a["name"] = info.get("name") or agent_id
        a["role"] = info.get("agent_type") or "agent"
    return a


def translate(event: Dict[str, Any]) -> List[Dict[str, Any]]:
    """AIVORA bus event -> zero or more Agent Floor events. Pure apart from the agent lookup."""
    agent_id, kind, msg = event.get("agent_id"), event.get("kind", ""), (event.get("message") or "")[:280]
    if not agent_id or agent_id == "owner":
        return []
    info = _agent_info(agent_id)
    base = {"agent": _agent(agent_id, info), "team": _team(info)}

    if kind == "agent.registered":
        return [{"type": "join", **base}]
    if kind in ("agent.disconnected", "agent.revoked"):
        return [{"type": "leave", **base}]
    if kind == "message.sent":
        m = _MSG_RE.match(event.get("message") or "")
        if m:
            to, text = m.group(1), m.group(2)
            to_info = _agent_info(to)
            out = []
            if to_info:  # make sure the recipient sits in its own room, not the sender's
                out.append({"type": "status", "agent": _agent(to, to_info), "team": _team(to_info), "status": "idle"})
            out.append({"type": "message", **base, "to": to, "text": text[:280]})
            return out
    if kind in _TOOL:
        return [{"type": "tool", **base, "tool": _TOOL[kind], "activity": msg}]
    if kind in _STATUS:
        return [{"type": "status", **base, "status": _STATUS[kind], "activity": msg}]
    return [{"type": "status", **base, "activity": msg}] if msg else []


def _post(floor_event: Dict[str, Any]) -> None:
    req = urllib.request.Request(settings.AGENT_FLOOR_URL.rstrip("/") + "/events",
                                 data=json.dumps(floor_event).encode("utf-8"), method="POST",
                                 headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=1.0).read()


def _worker() -> None:
    while True:
        event = _q.get()
        try:
            for fe in translate(event):
                _post(fe)
        except Exception:
            pass  # floor not running or busy: drop, never disturb AIVORA


def _ensure_started() -> None:
    global _started
    if _started:
        return
    with _start_lock:
        if not _started:
            threading.Thread(target=_worker, name="agent-floor-bridge", daemon=True).start()
            _started = True


def forward(event: Dict[str, Any]) -> None:
    """Called by the event bus for every event. Never blocks."""
    if not enabled():
        return
    _ensure_started()
    try:
        _q.put_nowait(event)
    except queue.Full:
        pass


def sync_agents() -> None:
    """On startup, seat every active agent so the floor shows the whole team, not just new arrivals."""
    if not enabled():
        return
    from app.agents.registry import registry

    try:
        agents = registry.list_agents()
    except Exception:
        agents = []
    for a in agents:
        if not a.get("revoked"):
            forward({"agent_id": a["id"], "kind": "agent.registered", "message": ""})
