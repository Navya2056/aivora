"""Hand-off flow: lead writes a brief -> stand-in runs in its own branch -> ledger + report."""

import subprocess
import time
from pathlib import Path

import pytest

from conftest import OWNER, auth


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture(scope="module")
def setup(client, tmp_root):
    repo = tmp_root / "showroom"
    (repo / "public").mkdir(parents=True)
    (repo / "public" / "app.js").write_text("const APP_VERSION = '1.9.16';\n")
    (repo / "README.md").write_text("showroom\n")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init")

    r = client.post("/api/v1/projects", headers=OWNER, json={
        "id": "showroom", "name": "Modo Showroom", "repo_path": str(repo), "standin_agent_id": "opencode",
        "rules": ["No server changes until Navya says release."]})
    assert r.status_code == 200, r.text
    toks = {}
    for name, atype in (("claude", "claude"), ("opencode", "opencode")):
        res = client.post("/api/v1/agents", headers=OWNER, json={"name": name, "agent_type": atype, "project_ids": ["showroom"]})
        toks[name] = res.json()["token"]
    return repo, toks


def _brief(client, token, goal="Add a retry to the EV status poll", rules=None):
    r = client.put("/api/v1/handoffs", headers=auth(token), json={
        "project_id": "showroom", "goal": goal, "context": "Live is 1.9.16.",
        "steps": [{"text": "Read public/app.js", "status": "done"}, {"text": "Add retry constant", "status": "todo"}],
        "rules": rules or [], "allowed_paths": ["public/"], "checks": ['python -c "print(1)"']})
    assert r.status_code == 200, r.text
    return r.json()


def _wait(client, run_id, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        run = next(r for r in client.get("/api/v1/runs", headers=OWNER).json() if r["id"] == run_id)
        if run["status"] not in ("queued", "running"):
            return run
        time.sleep(0.3)
    raise AssertionError("run did not finish")


def test_stranger_cannot_write_brief_or_dispatch(client, setup):
    repo, toks = setup
    r = client.post("/api/v1/agents", headers=OWNER, json={"name": "outsider", "project_ids": ["elsewhere"]})
    tok = r.json()["token"]
    assert client.put("/api/v1/handoffs", headers=auth(tok), json={"project_id": "showroom", "goal": "x"}).status_code == 404
    assert client.post("/api/v1/handoffs/dispatch", headers=auth(toks["claude"]), json={"project_id": "showroom"}).status_code == 403


def test_full_handoff_round_trip(client, setup):
    repo, toks = setup
    h = _brief(client, toks["claude"])
    assert h["author_id"] == "claude"

    # the lead has an uncommitted edit when it hits the limit
    (repo / "public" / "ev.js").write_text("// claude: half-done EV change\n")
    head_before, branch_before = git(repo, "rev-parse", "HEAD"), git(repo, "rev-parse", "--abbrev-ref", "HEAD")

    r = client.post("/api/v1/handoffs/dispatch", headers=OWNER, json={"repo_path": str(repo / "public"), "trigger": "rate_limit"})
    assert r.status_code == 200, r.text
    run = _wait(client, r.json()["id"])
    assert run["status"] == "finished", open(run["log_path"], encoding="utf-8").read()[-2000:]
    assert run["trigger"] == "rate_limit" and run["branch"].startswith("AIVORA/opencode/")

    # the lead's checkout is untouched
    assert git(repo, "rev-parse", "HEAD") == head_before
    assert git(repo, "rev-parse", "--abbrev-ref", "HEAD") == branch_before
    assert (repo / "public" / "ev.js").exists()
    assert "retry" not in (repo / "public" / "app.js").read_text()

    # the stand-in's work is committed under its own name on its branch, starting from the lead's snapshot
    author = git(repo, "log", "-1", "--format=%an", run["branch"])
    assert author.startswith("opencode")
    assert "half-done EV change" in git(repo, "show", f"{run['branch']}:public/ev.js")
    assert "AIVORA_REPORT.md" not in git(repo, "ls-tree", "-r", "--name-only", run["branch"])

    led = client.get("/api/v1/ledger?project_id=showroom", headers=auth(toks["claude"])).json()
    mine = {(c["agent_id"], c["path"]) for c in led}
    assert ("opencode", "public/app.js") in mine and ("opencode", "public/new_helper.js") in mine
    assert ("claude", "public/ev.js") in mine  # lead's uncommitted edit recorded too
    assert not any(c["outside_scope"] for c in led)
    assert run["checks_result"][0]["ok"] is True
    assert "added retry" in run["agent_summary"]

    report = client.get("/api/v1/report?project_id=showroom&ack=true", headers=auth(toks["claude"])).text
    assert "opencode" in report and "public/app.js" in report and run["branch"] in report
    assert client.get("/api/v1/report?project_id=showroom", headers=auth(toks["claude"])).text == ""  # acknowledged


def test_out_of_scope_change_is_flagged(client, setup):
    repo, toks = setup
    _brief(client, toks["claude"], goal="Retry again MISBEHAVE")
    r = client.post("/api/v1/handoffs/dispatch", headers=OWNER, json={"project_id": "showroom"})
    run = _wait(client, r.json()["id"])
    assert any("README.md" in v for v in run["violations"])
    report = client.get("/api/v1/report?project_id=showroom", headers=auth(toks["claude"])).text
    assert "OUTSIDE ALLOWED PATHS" in report


def test_dispatch_from_outside_repo_uses_recent_brief(client, setup, tmp_root):
    repo, toks = setup
    _brief(client, toks["claude"], goal="Continue from a home-folder session")
    elsewhere = str(tmp_root)  # not a project repo
    assert client.post("/api/v1/handoffs/dispatch", headers=OWNER, json={"repo_path": elsewhere}).status_code == 404
    r = client.post("/api/v1/handoffs/dispatch", headers=OWNER, json={"repo_path": elsewhere, "recent_hours": 6})
    assert r.status_code == 200, r.text
    run = _wait(client, r.json()["id"])
    assert run["project_id"] == "showroom" and run["status"] == "finished"


def test_model_fallback_chain(client, setup):
    repo, toks = setup
    _brief(client, toks["claude"], goal="Fallback check")
    r = client.post("/api/v1/handoffs/dispatch", headers=OWNER, json={"project_id": "showroom", "model": "broken-a,broken-b,good-model"})
    run = _wait(client, r.json()["id"])
    assert run["status"] == "finished", run
    log = open(run["log_path"], encoding="utf-8").read()
    assert log.count("stopped on a provider error") == 2
    files = {c["path"] for c in client.get("/api/v1/ledger?project_id=showroom", headers=OWNER).json() if c["run_id"] == run["id"]}
    assert "public/app.js" in files


def test_limit_mid_run_continues_with_next_model(client, setup):
    repo, toks = setup
    _brief(client, toks["claude"], goal="Limit mid-run")
    r = client.post("/api/v1/handoffs/dispatch", headers=OWNER, json={"project_id": "showroom", "model": "partial-a,good-b"})
    run = _wait(client, r.json()["id"])
    assert run["status"] == "finished" and run["model_used"] == "good-b", run
    files = {c["path"] for c in client.get("/api/v1/ledger?project_id=showroom", headers=OWNER).json() if c["run_id"] == run["id"]}
    assert {"public/partial.js", "public/app.js"} <= files  # first model's work kept, second model finished


def test_all_models_failing_is_reported(client, setup):
    repo, toks = setup
    _brief(client, toks["claude"], goal="All broken")
    r = client.post("/api/v1/handoffs/dispatch", headers=OWNER, json={"project_id": "showroom", "model": "broken-a,broken-b"})
    run = _wait(client, r.json()["id"])
    assert run["status"] == "failed" and run["result_commit"] is None


def test_chain_expansion():
    from app.handoff.runner import expand_chain

    avail = ["openai/gpt-6-luna", "opencode/big-pickle", "opencode/beam-free", "ollama/qwen3:8b"]
    assert expand_chain("openai/gpt-6-luna,opencode/big-pickle,opencode/*", avail) == [
        "openai/gpt-6-luna", "opencode/big-pickle", "opencode/beam-free"]
    assert expand_chain("", avail) == [None]
    assert expand_chain("ollama/*", avail) == ["ollama/qwen3:8b"]


def test_report_names_model_used(client, setup):
    repo, toks = setup
    _brief(client, toks["claude"], goal="Model name in report")
    r = client.post("/api/v1/handoffs/dispatch", headers=OWNER, json={"project_id": "showroom", "model": "broken-x,good-y"})
    run = _wait(client, r.json()["id"])
    assert run["model_used"] == "good-y" and run["models_tried"] == ["broken-x", "good-y"]
    report = client.get("/api/v1/report?project_id=showroom", headers=OWNER).text
    assert "`good-y` (unavailable first: broken-x)" in report


def test_brief_contains_rules(client, setup):
    from app.handoff.runner import build_brief
    from app.handoff.service import current_handoff, get_project

    brief = build_brief(get_project("showroom"), current_handoff("showroom"), "claude", "opencode")
    assert "No server changes until Navya says release." in brief
    assert "[done] Read public/app.js" in brief and "`public/`" in brief
    assert "git push" in brief or "push" in brief
