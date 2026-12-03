"""Stage 2: an approved task runs a bounded local-model tool loop."""

import json
import time
from pathlib import Path

from conftest import OWNER  # the `client` fixture is discovered from conftest


class FakeProvider:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = 0

    def chat(self, messages, tools=None, **kwargs):
        reply = self.replies[min(self.calls, len(self.replies) - 1)]
        self.calls += 1
        if "tool" in reply:
            return {
                "role": "assistant",
                "tool_calls": [{
                    "id": f"call_{self.calls}",
                    "function": {"name": reply["tool"], "arguments": json.dumps(reply["args"])},
                }],
            }
        return {"role": "assistant", "content": reply["content"]}


def _setup(client, name):
    r = client.post(
        "/api/v1/agents",
        headers=OWNER,
        json={
            "name": name,
            "agent_type": "ollama",
            "capabilities": ["local_inference"],
            "project_ids": [name],
            "execution_level": "supervised",
        },
    )
    assert r.status_code == 200, r.text
    return r.json()["token"]


def _wait(client, task_id, wanted=("completed", "failed"), seconds=15):
    deadline = time.time() + seconds
    while time.time() < deadline:
        task = client.get(f"/api/v1/tasks/{task_id}", headers=OWNER).json()
        if task["status"] in wanted:
            return task
        time.sleep(0.1)
    return client.get(f"/api/v1/tasks/{task_id}", headers=OWNER).json()


def test_approved_task_runs_tools_and_records_steps(client, monkeypatch):
    from app.orchestrator import executor

    provider = FakeProvider([
        {"tool": "write_local_note", "args": {"title": "Stage 2 proof", "body": "Executed by AIVORA"}},
        {"content": "Done: wrote the note."},
    ])
    monkeypatch.setattr(executor, "get_chat_provider", lambda: provider)

    _setup(client, "exec-proj")
    created = client.post(
        "/api/v1/tasks",
        headers=OWNER,
        json={
            "title": "Write a proof note",
            "description": "Create a local note and report back",
            "project_id": "exec-proj",
            "assignee_id": "exec-proj",
            "execution_mode": "supervised",
        },
    ).json()
    assert created["approval_state"] == "pending_approval"

    client.post(f"/api/v1/tasks/{created['id']}/approve", headers=OWNER)
    finished = _wait(client, created["id"])
    assert finished["status"] == "completed"
    assert "Done" in (finished["result_summary"] or "")
    assert provider.calls == 2

    steps = client.get(f"/api/v1/tasks/{created['id']}/steps", headers=OWNER).json()
    kinds = [s["kind"] for s in steps]
    assert "result" in kinds and "final" in kinds
    tool_step = next(s for s in steps if s["kind"] == "result")
    assert tool_step["tool"] == "write_local_note"
    assert "path" in tool_step["result"]

    from app.config import settings
    assert Path(tool_step["result"]["path"]).exists()
    assert executor.wait_idle()


def test_unknown_tool_is_refused_and_recorded(client, monkeypatch):
    from app.orchestrator import executor

    provider = FakeProvider([
        {"tool": "deploy_to_server", "args": {"host": "prod"}},
        {"content": "I could not deploy; no such tool is available."},
    ])
    monkeypatch.setattr(executor, "get_chat_provider", lambda: provider)

    _setup(client, "exec-deny")
    created = client.post(
        "/api/v1/tasks",
        headers=OWNER,
        json={
            "title": "Attempt a blocked action",
            "project_id": "exec-deny",
            "assignee_id": "exec-deny",
            "execution_mode": "supervised",
        },
    ).json()
    client.post(f"/api/v1/tasks/{created['id']}/approve", headers=OWNER)
    finished = _wait(client, created["id"])
    assert finished["status"] == "completed"

    steps = client.get(f"/api/v1/tasks/{created['id']}/steps", headers=OWNER).json()
    errors = [s for s in steps if s["kind"] == "error"]
    assert errors
    assert "Unknown tool" in errors[0]["note"] or "Unknown tool" in json.dumps(errors[0]["result"])
    assert executor.wait_idle()
