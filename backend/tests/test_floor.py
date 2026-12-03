"""Agent Floor bridge: AIVORA events translate into floor events; off when the URL is empty."""

from conftest import OWNER

from app import floor


def _register(client, name, projects):
    r = client.post("/api/v1/agents", headers=OWNER, json={"name": name, "agent_type": "claude", "project_ids": projects})
    assert r.status_code == 200


def test_registered_agent_joins_its_first_project_room(client):
    _register(client, "floor-a", ["roomA", "roomB"])
    out = floor.translate({"agent_id": "floor-a", "kind": "agent.registered", "message": "Agent registered"})
    assert out == [{"type": "join", "agent": {"id": "floor-a", "source": "aivora", "name": "floor-a", "role": "claude"}, "team": "roomA"}]


def test_message_becomes_paper_plane_and_seats_recipient(client):
    _register(client, "floor-b", ["roomB"])
    _register(client, "floor-c", ["roomC"])
    out = floor.translate({"agent_id": "floor-b", "kind": "message.sent", "message": "Message sent to floor-c: hello there"})
    assert out[0]["agent"]["id"] == "floor-c" and out[0]["team"] == "roomC"
    assert out[1] == {"type": "message", "agent": out[1]["agent"], "team": "roomB", "to": "floor-c", "text": "hello there"}


def test_status_tool_and_skips():
    assert floor.translate({"agent_id": "x", "kind": "task.approval_requested", "message": "Approve?"})[0]["status"] == "waiting"
    assert floor.translate({"agent_id": "x", "kind": "memory.saved", "message": "Saved"})[0]["tool"] == "Memory"
    assert floor.translate({"agent_id": "owner", "kind": "task.started", "message": "x"}) == []
    assert floor.translate({"agent_id": None, "kind": "repo.created", "message": "x"}) == []


def test_forward_is_off_when_url_empty():
    assert not floor.enabled()
    floor.forward({"agent_id": "x", "kind": "task.started", "message": "x"})  # must not raise or start a thread
