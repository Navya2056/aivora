"""AIVORA MVP acceptance tests, including the access-control and approval holes found in review."""

from conftest import OWNER, auth

TOKENS = {}


def _register(client, name, projects, level="supervised", atype="custom"):
    r = client.post("/api/v1/agents", headers=OWNER,
                    json={"name": name, "agent_type": atype, "capabilities": ["coding"], "project_ids": projects, "execution_level": level})
    assert r.status_code == 200, r.text
    TOKENS[name] = r.json()["token"]
    return r.json()


def test_health_and_auth_required(client):
    assert client.get("/health").json()["status"] == "ok"
    assert client.get("/api/v1/agents").status_code == 401
    assert client.get("/api/v1/memories").status_code == 401


def test_register_three_agents(client):
    _register(client, "opencode-1", ["mododashboard"], atype="opencode")
    _register(client, "claude-code-1", ["mododashboard"], atype="claude")
    _register(client, "ollama-1", ["mododashboard"], level="autonomous", atype="ollama")
    names = {a["name"] for a in client.get("/api/v1/agents", headers=OWNER).json()}
    assert {"opencode-1", "claude-code-1", "ollama-1"} <= names


def test_agents_cannot_register_or_grant_projects(client):
    _register(client, "stranger", ["otherproject"])
    r = client.post("/api/v1/agents", headers=auth(TOKENS["stranger"]),
                    json={"name": "intruder", "project_ids": ["mododashboard"]})
    assert r.status_code == 403
    r = client.patch("/api/v1/agents/stranger", headers=auth(TOKENS["stranger"]), json={"project_ids": ["mododashboard"]})
    assert r.status_code == 403


def test_save_and_search_memory_shared_across_agents(client):
    r = client.post("/api/v1/memories", headers=auth(TOKENS["opencode-1"]), json={
        "project_id": "mododashboard", "subject": "Service separation",
        "content": "The Modo dashboard uses Loxone Miniserver data and CSMS is a separate service running in Docker.",
        "source": "forged-source", "tags": ["csms"]})
    assert r.status_code == 200
    assert r.json()["source"] == "opencode-1"  # provenance comes from the token
    pkg = client.post("/api/v1/memories/search", headers=auth(TOKENS["claude-code-1"]),
                      json={"project_id": "mododashboard", "query": "Explain the CSMS architecture"}).json()
    assert pkg["memories"] and "CSMS" in pkg["memories"][0]["memory"]["content"]


def test_unauthorized_project_is_invisible(client):
    client.post("/api/v1/memories", headers=OWNER, json={"project_id": "secret", "content": "Shared secret notes", "source": "owner"})
    client.post("/api/v1/memories", headers=OWNER, json={"project_id": "secret", "content": "Private secret notes", "source": "owner", "visibility": "private"})
    s = auth(TOKENS["stranger"])
    assert client.post("/api/v1/memories/search", headers=s, json={"project_id": "secret", "query": "secret notes"}).json()["memories"] == []
    assert all(m["project_id"] != "secret" for m in client.get("/api/v1/memories", headers=s).json())
    # claiming another agent's id in the body changes nothing
    assert client.post("/api/v1/memories/search", headers=s, json={"project_id": "mododashboard", "query": "CSMS", "agent_id": "opencode-1"}).json()["memories"] == []
    assert client.post("/api/v1/memories", headers=s, json={"project_id": "secret", "content": "x"}).status_code == 404


def test_duplicate_memory_is_superseded(client):
    t = auth(TOKENS["opencode-1"])
    for _ in range(2):
        client.post("/api/v1/memories", headers=t, json={"project_id": "mododashboard", "content": "Use port 8080 for the CSMS admin service"})
    hits = client.post("/api/v1/memories/search", headers=t, json={"project_id": "mododashboard", "query": "CSMS admin port 8080", "top_k": 10}).json()["memories"]
    assert sum("port 8080" in h["memory"]["content"] for h in hits) == 1


def test_send_message_delivered_to_recipient(client):
    client.post("/api/v1/messages", headers=auth(TOKENS["opencode-1"]),
                json={"sender_id": "claude-code-1", "recipient_id": "claude-code-1", "content": "Please review the CSMS architecture."})
    convos = client.get("/api/v1/conversations", headers=auth(TOKENS["claude-code-1"])).json()
    c = next(c for c in convos if c["last_message"] == "Please review the CSMS architecture.")
    msgs = client.get(f"/api/v1/conversations/{c['id']}/messages", headers=auth(TOKENS["claude-code-1"])).json()
    assert msgs[0]["sender_id"] == "opencode-1"  # sender can't be spoofed
    assert client.get(f"/api/v1/conversations/{c['id']}/messages", headers=auth(TOKENS["stranger"])).status_code == 404


def _task(client, token, mode="supervised", assignee="claude-code-1"):
    return client.post("/api/v1/tasks", headers=auth(token), json={
        "title": "Investigate dashboard performance", "project_id": "mododashboard", "assignee_id": assignee, "execution_mode": mode})


def test_task_approval_workflow(client):
    task = _task(client, TOKENS["opencode-1"]).json()
    assert task["status"] == "pending" and task["creator_id"] == "opencode-1"
    # agents (including the assignee) cannot approve
    assert client.post(f"/api/v1/tasks/{task['id']}/approve", headers=auth(TOKENS["claude-code-1"])).status_code == 403
    assert client.post(f"/api/v1/tasks/{task['id']}/approve", headers=OWNER).json()["status"] == "running"

    t2 = _task(client, TOKENS["opencode-1"]).json()
    assert client.post(f"/api/v1/tasks/{t2['id']}/reject", headers=OWNER).json()["status"] == "cancelled"
    # a rejected task can't be revived
    assert client.post(f"/api/v1/tasks/{t2['id']}/approve", headers=OWNER).status_code == 409


def test_task_needs_real_assignee_in_project(client):
    assert _task(client, TOKENS["opencode-1"], assignee="ghost").status_code == 422
    assert _task(client, TOKENS["opencode-1"], assignee="stranger").status_code == 422


def test_autonomous_only_when_granted(client):
    t = _task(client, TOKENS["opencode-1"], mode="autonomous").json()
    assert t["status"] == "pending" and t["execution_mode"] == "supervised"  # downgraded
    t = _task(client, TOKENS["ollama-1"], mode="autonomous", assignee="ollama-1").json()
    assert t["status"] == "running" and t["approval_state"] == "not_required"


def test_disconnect_agent_others_operational(client):
    assert client.post("/api/v1/agents/claude-code-1/disconnect", headers=auth(TOKENS["opencode-1"])).status_code == 403
    assert client.post("/api/v1/agents/claude-code-1/disconnect", headers=OWNER).json()["status"] == "offline"
    by = {a["name"]: a for a in client.get("/api/v1/agents", headers=OWNER).json()}
    assert by["opencode-1"]["status"] == "online"


def test_revoked_token_stops_working(client):
    _register(client, "temp-agent", ["mododashboard"])
    tok = TOKENS["temp-agent"]
    assert client.get("/api/v1/whoami", headers=auth(tok)).status_code == 200
    client.post("/api/v1/agents/temp-agent/revoke", headers=OWNER)
    assert client.get("/api/v1/whoami", headers=auth(tok)).status_code == 401


def test_approvals_survive_restart(client):
    from app.permissions.engine import PermissionEngine

    t = _task(client, TOKENS["opencode-1"]).json()
    client.post(f"/api/v1/tasks/{t['id']}/approve", headers=OWNER)
    assert PermissionEngine().can_execute(t["id"])  # a fresh engine reads state from the database
