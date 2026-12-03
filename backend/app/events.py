"""Event bus: persists every event (audit log) and fans it out to live SSE viewers.

Each SSE viewer gets its own queue, and emit() works from any thread (FastAPI runs
sync endpoints in a thread pool) by scheduling onto the server's event loop.
"""

import asyncio
import json
import threading
import uuid
from datetime import datetime
from typing import Any, AsyncIterator, Dict, List, Optional, Set

from app.db import SessionLocal
from app.models import Event


class EventBus:
    def __init__(self):
        self._lock = threading.Lock()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._queues: Set[asyncio.Queue] = set()

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def _fan_out(self, event: Dict[str, Any]) -> None:
        for q in list(self._queues):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                pass  # slow viewer: drop rather than block everyone

    def emit(self, agent_id: Optional[str], kind: str, message: str = "", task_id: Optional[str] = None) -> Dict[str, Any]:
        now = datetime.utcnow()
        event = {"id": str(uuid.uuid4()), "ts": now.isoformat(), "agent_id": agent_id, "kind": kind, "message": message, "task_id": task_id}
        db = SessionLocal()
        try:
            db.add(Event(id=event["id"], ts=now, agent_id=agent_id, kind=kind, message=message, task_id=task_id))
            db.commit()
        except Exception:
            db.rollback()
        finally:
            db.close()
        loop = self._loop
        if loop and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(self._fan_out, event)
            except RuntimeError:
                pass
        from app.floor import forward  # Agent Floor viewer; non-blocking, off when AGENT_FLOOR_URL is empty

        forward(event)
        return event

    async def subscribe(self) -> AsyncIterator[Dict[str, Any]]:
        q: asyncio.Queue = asyncio.Queue(maxsize=500)
        self._queues.add(q)
        try:
            while True:
                yield await q.get()
        finally:
            self._queues.discard(q)

    def recent(self, limit: int = 100) -> List[Dict[str, Any]]:
        db = SessionLocal()
        try:
            rows = db.query(Event).order_by(Event.ts.desc()).limit(limit).all()
            return [{"id": e.id, "ts": e.ts.isoformat(), "agent_id": e.agent_id, "kind": e.kind, "message": e.message, "task_id": e.task_id} for e in rows]
        finally:
            db.close()


bus = EventBus()


async def sse_stream(request) -> AsyncIterator[str]:
    """Server-sent events, with a keep-alive comment every 15 s."""
    agen = bus.subscribe()
    try:
        while True:
            if await request.is_disconnected():
                break
            try:
                event = await asyncio.wait_for(agen.__anext__(), timeout=15)
                yield f"data: {json.dumps(event)}\n\n"  # unnamed, so EventSource.onmessage receives it
            except asyncio.TimeoutError:
                yield ": keep-alive\n\n"
    finally:
        await agen.aclose()
