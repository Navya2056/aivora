"""Zero-token hand-off: the brief is built from Claude's transcript, the repo is registered automatically."""

import json
import subprocess
import sys
import time
from pathlib import Path

from conftest import OWNER

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import aivora as cli  # noqa: E402


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout.strip()


def _line(**kw):
    return json.dumps({"isSidechain": False, "sessionId": "sess-auto", "timestamp": "2026-11-25T12:00:00Z", **kw})


def _make(tmp_root):
    repo = tmp_root / "unregistered-app"
    if not (repo / ".git").exists():
        (repo / "public").mkdir(parents=True)
        (repo / "public" / "app.js").write_text("const x = 1;\n")
        git(repo, "init", "-q", "-b", "main")
        git(repo, "add", "-A")
        git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init")
    home = tmp_root / "home"  # session started outside the repo, like %USERPROFILE%
    home.mkdir(exist_ok=True)
    plan_tool = "mcp__ccd_turn__update_plan"
    lines = [
        _line(type="user", cwd=str(home), message={"role": "user", "content": "Add retry to the EV poll and KEEP_BRIEF"}),
        _line(type="assistant", cwd=str(home), message={"role": "assistant", "content": [
            {"type": "tool_use", "name": plan_tool, "input": {"items": [
                {"content": "Read the poll code", "status": "in_progress"},
                {"content": "Add retry with backoff", "status": "pending"},
                {"content": "Run the checks", "status": "pending"}]}},
            {"type": "text", "text": "Reading the poll code."}]}),
        _line(type="assistant", cwd=str(home), message={"role": "assistant", "content": [
            {"type": "tool_use", "name": plan_tool, "input": {"advance": True}},
            {"type": "tool_use", "name": "Edit", "input": {"file_path": str(repo / "public" / "app.js")}},
            {"type": "text", "text": "Half-way through adding the retry loop."}]}),
    ]
    t = tmp_root / "auto-transcript.jsonl"
    t.write_text("\n".join(lines) + "\n")
    (repo / "public" / "app.js").write_text("const x = 1;\n// claude: retry loop, half done\n")  # unsaved edit
    return repo, home, t


def test_plan_replay_and_repo_detection(tmp_root):
    repo, home, t = _make(tmp_root)
    s = cli.parse_transcript(str(t))
    assert [p["status"] for p in s["plan"]] == ["done", "doing", "todo"]
    assert s["recent_assistant"][-1] == "Half-way through adding the retry loop."
    assert cli.find_repo(str(home), s["files"]) == str(repo.resolve())


def test_zero_token_handoff_end_to_end(client, tmp_root):
    repo, home, t = _make(tmp_root)
    s = cli.parse_transcript(str(t))
    body = {"repo_path": cli.find_repo(str(home), s["files"]), "auto_register": True, "trigger": "rate_limit",
            "session": {"title": s["title"], "requests": s["requests"], "plan": s["plan"],
                        "recent_assistant": s["recent_assistant"], "files": s["files"], "cwd": str(home)}}
    r = client.post("/api/v1/handoffs/dispatch", headers=OWNER, json=body)
    assert r.status_code == 200, r.text
    run_id = r.json()["id"]
    for _ in range(200):
        run = next(x for x in client.get("/api/v1/runs", headers=OWNER).json() if x["id"] == run_id)
        if run["status"] not in ("queued", "running"):
            break
        time.sleep(0.2)
    assert run["status"] == "finished", run
    assert run["project_id"] == "unregistered-app"  # registered automatically

    brief = git(repo, "show", f"{run['branch']}:last_brief.txt")
    assert "Add retry to the EV poll" in brief
    assert "[done] Read the poll code" in brief and "[doing] Add retry with backoff" in brief
    assert "Half-way through adding the retry loop." in brief
    assert "public/app.js" in brief
    files = git(repo, "ls-tree", "-r", "--name-only", run["branch"]).splitlines()
    assert "AIVORA_BRIEF.md" not in files and "AIVORA_REPORT.md" not in files
    assert "half done" in git(repo, "show", f"{run['branch']}:public/app.js")  # Claude's unsaved edit carried over
    led = client.get("/api/v1/ledger?project_id=unregistered-app", headers=OWNER).json()
    assert ("claude", "public/app.js") in {(c["agent_id"], c["path"]) for c in led}  # lead's edit credited to claude


def test_explicit_recent_brief_wins(client, tmp_root):
    from app.handoff import service

    proj = service.get_project("unregistered-app")
    claude_tok = client.post("/api/v1/agents", headers=OWNER, json={"name": "claude", "project_ids": ["unregistered-app"]}).json()["token"]
    client.put("/api/v1/handoffs", headers={"Authorization": f"Bearer {claude_tok}"},
               json={"project_id": "unregistered-app", "goal": "Explicit goal from Claude", "steps": [{"text": "x"}]})
    h = service.auto_handoff(proj, {"requests": ["something else"], "plan": []})
    assert h["goal"] == "Explicit goal from Claude"
