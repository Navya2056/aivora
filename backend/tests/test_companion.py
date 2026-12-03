"""Companion ingestion: notification -> local model intent -> approval task."""

import json

from conftest import OWNER  # the `client` fixture is discovered from conftest


class FakeChatProvider:
    """Replaces Ollama so tests never need the real model."""

    def __init__(self, intents):
        self.intents = list(intents)
        self.calls = 0

    def chat(self, messages, tools=None, **kwargs):
        self.calls += 1
        intent = self.intents[min(self.calls - 1, len(self.intents) - 1)]
        return {
            "role": "assistant",
            "tool_calls": [
                {
                    "function": {
                        "name": "record_notification_intent",
                        "arguments": intent,
                    }
                }
            ],
        }


def _write_inbox(path, rows):
    path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
        encoding="utf-8",
    )


def test_ingest_creates_task_and_approval(client, tmp_path, monkeypatch):
    from app.ingestion import notifications as mod

    work = {
        "category": "work",
        "urgency": "high",
        "summary": "Low stock: Aqara M3 hub at Bangalore DC",
        "entities": ["Aqara M3 hub", "Bangalore DC"],
        "suggested_actions": [
            {
                "action": "create_task",
                "params": {"title": "Draft purchase order for Aqara M3 hub"},
                "reason": "Stock below reorder level",
            }
        ],
    }
    noise = {
        "category": "noise",
        "urgency": "none",
        "summary": "Screenshot copied to clipboard",
        "entities": [],
        "suggested_actions": [{"action": "ignore", "params": {}, "reason": "Not work"}],
    }
    provider = FakeChatProvider([work, noise])
    monkeypatch.setattr(mod, "get_chat_provider", lambda: provider)
    # This test covers ingestion/approval, not execution — keep the executor quiet.
    from app.orchestrator import executor
    monkeypatch.setattr(executor, "enqueue", lambda task_id: False)

    inbox = tmp_path / "notifications.jsonl"
    _write_inbox(
        inbox,
        [
            {
                "notificationId": "1001",
                "observedAt": "2026-11-30T05:00:00Z",
                "createdAt": "2026-11-30T10:30:00+05:30",
                "app": "Example.App",
                "appName": "Stock Alert",
                "text": ["Low stock: Aqara M3 hub at Bangalore DC"],
            },
            {
                "notificationId": "1002",
                "observedAt": "2026-11-30T05:01:00Z",
                "app": "Snipping.Tool",
                "appName": "Snipping Tool",
                "text": ["Screenshot copied to clipboard"],
            },
        ],
    )

    out = client.post(
        "/api/v1/ingest/notifications",
        headers=OWNER,
        json={"path": str(inbox), "create_tasks": True},
    ).json()
    assert out["seen"] == 2
    assert out["processed"] == 2
    assert out["tasks_created"] == 1
    assert provider.calls == 2

    rows = client.get("/api/v1/notifications", headers=OWNER).json()
    assert len(rows) == 2
    assert rows[0]["category"] in ("work", "noise")

    approvals = [
        a for a in client.get("/api/v1/approvals", headers=OWNER).json()
        if a["status"] == "pending"
    ]
    assert len(approvals) == 1
    assert "Low stock" in approvals[0]["payload"]["title"]

    second = client.post(
        "/api/v1/ingest/notifications",
        headers=OWNER,
        json={"path": str(inbox), "create_tasks": True},
    ).json()
    assert second["processed"] == 0
    assert second["skipped_duplicates"] == 2

    decided = client.post(
        f"/api/v1/approvals/{approvals[0]['id']}/decide",
        headers=OWNER,
        json={"decision": "approve", "comment": "PO looks right"},
    ).json()
    assert decided["status"] == "approved"
    assert decided["decision_comment"] == "PO looks right"

    events = client.get("/api/v1/events/recent?limit=50", headers=OWNER).json()
    kinds = {e["kind"] for e in events}
    assert "notification.observed" in kinds
    assert "task.approval_requested" in kinds


def test_ingest_without_model_falls_back_safely(client, tmp_path, monkeypatch):
    from app.ingestion import notifications as mod

    class Down:
        def chat(self, *args, **kwargs):
            return None

    monkeypatch.setattr(mod, "get_chat_provider", lambda: Down())
    inbox = tmp_path / "offline.jsonl"
    _write_inbox(
        inbox,
        [{
            "notificationId": "2001",
            "appName": "Claude",
            "text": ["Committed five fixes to develop"],
        }],
    )
    out = client.post(
        "/api/v1/ingest/notifications",
        headers=OWNER,
        json={"path": str(inbox), "create_tasks": True},
    ).json()
    assert out["processed"] == 1
    assert out["tasks_created"] == 0
    row = client.get("/api/v1/notifications", headers=OWNER).json()[0]
    assert row["category"] == "unknown"
