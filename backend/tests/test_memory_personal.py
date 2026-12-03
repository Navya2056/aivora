"""Personal cross-tool memory: redaction, recall across projects, session capture."""

import sys
from pathlib import Path

from conftest import OWNER, auth

from app.memory.redact import MASK, redact

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import aivora as cli  # noqa: E402

FIXTURE = Path(__file__).parent / "fixtures" / "transcript.jsonl"
TOK = {}


def test_redaction_removes_each_secret_kind():
    secrets = {
        "Authorization: Bearer abcdef1234567890xyz": "abcdef1234567890xyz",
        "use agt_ABCDEFGHIJKLMNOPQRSTUV now": "agt_ABCDEFGHIJKLMNOPQRSTUV",
        "key sk-proj-ABCDEFGHIJKLMNOPQRST": "sk-proj-ABCDEFGHIJKLMNOPQRST",
        "ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123": "ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123",
        "AKIAABCDEFGHIJKLMNOP": "AKIAABCDEFGHIJKLMNOP",
        'password = "hunter22"': "hunter22",
        "DB_PASSWORD=supersecret1": "supersecret1",
        '"api_key": "abc123def"': "abc123def",
        "-----BEGIN RSA PRIVATE KEY-----\nMIIx\n-----END RSA PRIVATE KEY-----": "MIIx",
    }
    for text, secret in secrets.items():
        out = redact(text)
        assert secret not in out and MASK in out, (text, out)
    for safe in ("The CSMS runs on port 8080 and the token count is 5", "Use the password reset page"):
        assert redact(safe) == safe


def _setup(client):
    if TOK:
        return
    for pid in ("personal", "showroom2"):
        client.post("/api/v1/projects", headers=OWNER, json={"id": pid, "name": pid})
    for name, projects in (("mem-both", ["personal", "showroom2"]), ("mem-personal", ["personal"])):
        TOK[name] = client.post("/api/v1/agents", headers=OWNER, json={"name": name, "project_ids": projects}).json()["token"]
    client.post("/api/v1/memories", headers=OWNER, json={"project_id": "personal", "content": "Navya prefers SUBLIME switches for main areas", "source": "owner"})
    client.post("/api/v1/memories", headers=OWNER, json={"project_id": "showroom2", "content": "SUBLIME keypad wiring lives in public/ev.js", "source": "owner"})
    client.post("/api/v1/memories", headers=OWNER, json={"project_id": "secret2", "content": "SUBLIME pricing secret notes", "source": "owner"})


def test_memory_writes_are_redacted(client):
    _setup(client)
    m = client.post("/api/v1/memories", headers=OWNER, json={"project_id": "personal", "content": "server password: Hunter2024 ok"}).json()
    assert "Hunter2024" not in m["content"]


def test_recall_spans_only_accessible_projects(client):
    _setup(client)
    hits = client.post("/api/v1/memories/recall", headers=auth(TOK["mem-both"]), json={"query": "SUBLIME"}).json()["memories"]
    projects = {h["memory"]["project_id"] for h in hits}
    assert {"personal", "showroom2"} <= projects and "secret2" not in projects
    hits = client.post("/api/v1/memories/recall", headers=auth(TOK["mem-personal"]), json={"query": "SUBLIME"}).json()["memories"]
    assert {h["memory"]["project_id"] for h in hits} == {"personal"}
    assert client.post("/api/v1/memories/recall", json={"query": "x"}).status_code == 401


def test_transcript_parsing():
    d = cli.parse_transcript(str(FIXTURE))
    assert d["title"] == "Fix EV status poll"
    assert d["session_id"] == "sess-fixture-1"
    assert d["requests"][0] == "The EV status poll keeps failing, add a retry"
    assert len(d["requests"]) == 2  # tool result, sidechain and system-reminder skipped
    assert "ignore me" not in " ".join(d["requests"])
    assert d["files"] == ["C:\\work\\showroom\\public\\ev.js", "C:\\work\\showroom\\public\\retry.js"]
    assert d["final_message"] == "Added a 3-try retry with backoff to the EV poll."


def test_capture_stores_once_and_recapture_replaces(client):
    _setup(client)
    d = cli.parse_transcript(str(FIXTURE))
    d["tool"] = "claude-code"
    assert client.post("/api/v1/sessions/capture", headers=auth(TOK["mem-both"]), json=d).status_code == 403  # owner only
    r1 = client.post("/api/v1/sessions/capture", headers=OWNER, json=d).json()
    assert r1["project_id"] == "personal"  # C:\work\showroom isn't a registered repo
    d["final_message"] = "Retry added and tested."
    r2 = client.post("/api/v1/sessions/capture", headers=OWNER, json=d).json()
    assert r2["replaced"] == r1["memory_id"]
    hits = client.post("/api/v1/memories/recall", headers=auth(TOK["mem-personal"]), json={"query": "EV status poll retry", "top_k": 20}).json()["memories"]
    sessions = [h for h in hits if "session:sess-fixture-1" in h["memory"]["tags"]]
    assert len(sessions) == 1 and "Retry added and tested." in sessions[0]["memory"]["content"]
    assert "sk-proj-ABCDEFGHIJKLMNOPQRSTUV" not in sessions[0]["memory"]["content"]
    assert "retry.js" in sessions[0]["memory"]["content"]
