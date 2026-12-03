#!/usr/bin/env python3
"""AIVORA command line (standard library only, so hooks can call it with any Python).

  AIVORA.py serve                      start the server (foreground)
  AIVORA.py up                         start the server in the background if it isn't running
  AIVORA.py setup-project --id ID --name NAME --repo PATH [--rule TEXT ...] [--standin opencode] [--model M]
  AIVORA.py dispatch [--cwd PATH] [--project ID] [--trigger manual|rate_limit] [--hook]
  AIVORA.py report [--cwd PATH] [--project ID] [--ack] [--hook]
  AIVORA.py status [--project ID]
  AIVORA.py brief --project ID         print the current hand-off brief
  AIVORA.py capture [--hook] [--transcript PATH] [--cwd DIR]   save a Claude Code session into memory
  AIVORA.py models [--project ID] [--test]        show the stand-in model chain (and test each model)
  AIVORA.py set-model "a,b,opencode/*" [--project ID]   change the default chain (or one project's); "default" resets

--hook: read the Claude Code hook JSON from stdin (for cwd), never fail loudly, log to ~/.aivora/hook.log.
"""

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
DATA = Path(os.environ.get("AIVORA_DATA_DIR", Path.home() / ".aivora"))
URL = os.environ.get("AIVORA_URL", "http://127.0.0.1:8000")


def owner_token() -> str:
    tok = os.environ.get("AIVORA_OWNER_TOKEN")
    if tok:
        return tok
    p = DATA / "owner.token"
    return p.read_text(encoding="utf-8").strip() if p.exists() else ""


def api(method: str, path: str, body=None, token: str = None, timeout: float = 30, raw: bool = False):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(URL + path, data=data, method=method)
    req.add_header("Authorization", f"Bearer {token or owner_token()}")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            txt = r.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        raise SystemExit(f"AIVORA {method} {path} -> {e.code}: {e.read().decode('utf-8', 'replace')}")
    return txt if raw else (json.loads(txt) if txt else None)


def server_up() -> bool:
    try:
        with urllib.request.urlopen(URL + "/health", timeout=2) as r:
            return r.status == 200
    except Exception:
        return False


def venv_python() -> str:
    for cand in (BACKEND / ".venv" / "Scripts" / "python.exe", BACKEND / ".venv" / "bin" / "python"):
        if cand.exists():
            return str(cand)
    return sys.executable


def ensure_server(wait_s: float = 30) -> None:
    if server_up():
        return
    DATA.mkdir(parents=True, exist_ok=True)
    log_path = DATA / "server.log"
    try:  # keep the log from growing forever: past 10 MB, the old one becomes server.log.old
        if log_path.exists() and log_path.stat().st_size > 10_000_000:
            os.replace(log_path, DATA / "server.log.old")
    except OSError:
        pass
    log = open(log_path, "a", encoding="utf-8")
    kwargs = {"cwd": str(BACKEND), "stdout": log, "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    else:
        kwargs["start_new_session"] = True
    port = URL.rsplit(":", 1)[-1].split("/")[0]
    subprocess.Popen([venv_python(), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", port], **kwargs)
    deadline = time.time() + wait_s
    while time.time() < deadline:
        if server_up():
            return
        time.sleep(0.5)
    raise SystemExit(f"AIVORA server did not start; see {DATA / 'server.log'}")


def hook_input() -> dict:
    raw = b""
    try:
        raw = sys.stdin.buffer.read()
        for enc in ("utf-8-sig", "utf-16"):
            try:
                text = raw.decode(enc).strip().lstrip("﻿")
            except UnicodeDecodeError:
                continue
            if not text:
                return {}
            try:
                return json.loads(text)
            except ValueError:
                pass
            try:  # Windows paths with unescaped backslashes (C:\Users\...): escape the stray ones and retry
                import re
                return json.loads(re.sub(r'(?<!\\)\\(?![\\"])', r'\\\\', text))
            except ValueError:
                continue
    except Exception:
        pass
    hook_log(f"could not parse hook input ({len(raw)} bytes): {raw[:120]!r}")
    return {}


def hook_log(msg: str) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    with open(DATA / "hook.log", "a", encoding="utf-8") as f:
        f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")


def resolve_project(args, hook: dict) -> dict:
    if getattr(args, "project", None):
        return {"project_id": args.project}
    cwd = getattr(args, "cwd", None) or hook.get("cwd") or os.getcwd()
    return {"repo_path": cwd}


# ---------------------------------------------------------------- commands
def cmd_serve(args):
    os.chdir(BACKEND)
    os.execv(venv_python(), [venv_python(), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", URL.rsplit(":", 1)[-1]])


def cmd_up(args):
    ensure_server()
    print(f"AIVORA running at {URL}")


def _ensure_agent(name: str, agent_type: str, project: str, level: str = "supervised") -> None:
    agents = {a["id"]: a for a in api("GET", "/api/v1/agents")}
    a = agents.get(name)
    projects = sorted(set((a or {}).get("project_ids", [])) | {project})
    token_file = DATA / "agents" / f"{name}.token"
    rotate = (a is None) or not token_file.exists()
    res = api("POST", f"/api/v1/agents?rotate_token={'true' if rotate else 'false'}",
              {"name": name, "agent_type": agent_type, "capabilities": ["coding"], "project_ids": projects,
               "execution_level": (a or {}).get("execution_level", level)})
    if res.get("token"):
        token_file.parent.mkdir(parents=True, exist_ok=True)
        token_file.write_text(res["token"], encoding="utf-8")
        print(f"  {name}: token saved to {token_file}")
    else:
        print(f"  {name}: registered (existing token kept)")


def cmd_setup_project(args):
    ensure_server()
    repo = str(Path(args.repo).resolve())
    p = api("POST", "/api/v1/projects", {"id": args.id, "name": args.name, "description": args.description, "repo_path": repo,
                                         "rules": args.rule or [], "standin_agent_id": args.standin, "standin_model": args.model})
    print(f"Project {p['id']} -> {p['repo_path']}")
    _ensure_agent(args.lead, "claude", args.id)
    _ensure_agent(args.standin, "opencode", args.id)


def cmd_dispatch(args):
    hook = hook_input() if args.hook else {}
    try:
        ensure_server()
        body = {**resolve_project(args, hook), "trigger": args.trigger}
        transcript = args.transcript or hook.get("transcript_path")
        if transcript and Path(transcript).exists() and not args.project:
            # Build the hand-off from the transcript: no Claude tokens are spent on writing a brief.
            s = parse_transcript(transcript)
            repo = find_repo(hook.get("cwd") or s["cwd"], s["files"])
            if repo:
                body["repo_path"] = repo
                body["auto_register"] = True
            else:
                body["create_repo"] = True  # AIVORA creates one in the work folder (never home/Desktop/...)
            body["session"] = {"title": s["title"], "requests": s["requests"][-8:], "plan": s["plan"],
                               "recent_assistant": s["recent_assistant"], "files": s["files"],
                               "cwd": hook.get("cwd") or s["cwd"], "session_id": hook.get("session_id") or s["session_id"]}
        if args.hook and "repo_path" in body:
            body["recent_hours"] = 6  # no repo found: continue the explicit brief updated in the last 6 h
        r = api("POST", "/api/v1/handoffs/dispatch", body)
        msg = (f"{r['agent_id']} already working on {r['project_id']} ({r['branch']})" if r.get("already_running")
               else f"Dispatched {r['agent_id']} on {r['project_id']}: branch {r['branch']}")
        print(msg)
        if args.hook:
            hook_log(f"dispatch ok: {msg}")
    except SystemExit as e:
        if args.hook:
            hook_log(f"dispatch failed: {e}")
            return
        raise


def cmd_report(args):
    hook = hook_input() if args.hook else {}
    try:
        if args.hook and not server_up():
            ensure_server()
        q = []
        res = resolve_project(args, hook)
        if "project_id" in res:
            q.append(f"project_id={res['project_id']}")
        else:
            projects = api("GET", "/api/v1/projects")
            cwd = Path(res["repo_path"]).resolve()
            match = [p for p in projects if p.get("repo_path") and (cwd == Path(p["repo_path"]).resolve() or Path(p["repo_path"]).resolve() in cwd.parents)]
            if match:
                q.append(f"project_id={match[0]['id']}")
            # not inside a project folder: report unseen runs from every project
        if args.ack:
            q.append("ack=true")
        text = api("GET", "/api/v1/report" + ("?" + "&".join(q) if q else ""), raw=True)
        if text.strip():
            print(text)
        elif not args.hook:
            print("No unseen stand-in runs.")
    except SystemExit as e:
        if args.hook:
            hook_log(f"report failed: {e}")
            return
        raise


EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}


def _blocks(content):
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return [b for b in (content or []) if isinstance(b, dict)]


def _is_noise(text: str) -> bool:
    t = text.strip()
    return (not t) or t.startswith("<") or t.startswith("[Request interrupted") or t.startswith("Caveat:")


_STATUS = {"pending": "todo", "in_progress": "doing", "completed": "done", "todo": "todo", "doing": "doing", "done": "done"}


def _apply_plan(plan: list, name: str, inp: dict) -> list:
    """Replay Claude's task-list tool calls (desktop app update_plan / CLI TodoWrite / wrap_up)."""
    if name.endswith("TodoWrite") and isinstance(inp.get("todos"), list):
        return [{"text": t.get("content", ""), "status": _STATUS.get(t.get("status"), "todo")} for t in inp["todos"] if isinstance(t, dict)]
    if name.endswith("wrap_up"):
        return [{**s, "status": "done"} for s in plan]
    if not name.endswith("update_plan"):
        return plan
    if isinstance(inp.get("items"), list):
        return [{"text": t.get("content", ""), "status": _STATUS.get(t.get("status"), "todo")} for t in inp["items"] if isinstance(t, dict)]
    plan = [dict(s) for s in plan]
    if inp.get("advance"):
        cur = next((i for i, s in enumerate(plan) if s["status"] == "doing"), None)
        if cur is not None:
            plan[cur]["status"] = "done"
        nxt = next((i for i, s in enumerate(plan) if s["status"] == "todo"), None)
        if nxt is not None:
            plan[nxt]["status"] = "doing"
    for n in inp.get("done") or []:
        if isinstance(n, int) and 1 <= n <= len(plan):
            plan[n - 1]["status"] = "done"
    start = inp.get("start")
    if isinstance(start, int) and 1 <= start <= len(plan):
        for s in plan:
            if s["status"] == "doing":
                s["status"] = "todo"
        plan[start - 1]["status"] = "doing"
    return plan


def parse_transcript(path: str) -> dict:
    """Extract what matters from a Claude Code JSONL transcript (main thread only, no subagents)."""
    title, custom_title, requests, files, final = "", "", [], [], ""
    cwd, session_id, first_ts, last_ts = None, None, None, None
    plan, assistant_texts = [], []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if not isinstance(ev, dict):
                continue
            session_id = session_id or ev.get("sessionId")
            if ev.get("type") == "custom-title" and ev.get("customTitle"):
                custom_title = ev["customTitle"]
            if ev.get("type") not in ("user", "assistant") or ev.get("isSidechain"):
                continue
            cwd = ev.get("cwd") or cwd
            ts = ev.get("timestamp")
            if ts:
                first_ts = first_ts or ts
                last_ts = ts
            msg = ev.get("message") or {}
            if ev["type"] == "user":
                if ev.get("isMeta") or ev.get("toolUseResult") is not None:
                    continue
                texts = [b.get("text", "") for b in _blocks(msg.get("content")) if b.get("type") == "text"]
                text = "\n".join(t for t in texts if not _is_noise(t)).strip()
                if text:
                    requests.append(text)
                    title = title or text.splitlines()[0][:200]
            else:
                for b in _blocks(msg.get("content")):
                    if b.get("type") == "text" and b.get("text", "").strip():
                        final = b["text"]
                        assistant_texts.append(b["text"])
                    elif b.get("type") == "tool_use":
                        inp = b.get("input") or {}
                        if b.get("name") in EDIT_TOOLS:
                            fp = inp.get("file_path") or inp.get("notebook_path")
                            if fp and fp not in files:
                                files.append(fp)
                        else:
                            plan = _apply_plan(plan, b.get("name") or "", inp)
    return {"session_id": session_id, "cwd": cwd, "title": custom_title or title, "requests": requests,
            "files": files, "final_message": final, "started_at": first_ts, "ended_at": last_ts,
            "plan": plan, "recent_assistant": assistant_texts[-6:]}


def _git_toplevel(path: str):
    p = Path(path)
    d = p if p.is_dir() else p.parent
    if not d.exists():
        return None
    try:
        r = subprocess.run(["git", "-C", str(d), "rev-parse", "--show-toplevel"], capture_output=True, text=True, timeout=15)
        return str(Path(r.stdout.strip()).resolve()) if r.returncode == 0 and r.stdout.strip() else None
    except Exception:
        return None


def find_repo(cwd, files) -> str:
    """The repo Claude was working in: the cwd's repo, else the repo most of the edited files are in."""
    top = _git_toplevel(cwd) if cwd else None
    if top:
        return top
    counts = {}
    for f in files[-40:]:
        t = _git_toplevel(f)
        if t:
            counts[t] = counts.get(t, 0) + 1
    return max(counts, key=counts.get) if counts else None


def cmd_capture(args):
    hook = hook_input() if args.hook else {}
    try:
        path = args.transcript or hook.get("transcript_path")
        if not path or not Path(path).exists():
            raise SystemExit(f"transcript not found: {path}")
        data = parse_transcript(path)
        if not data["requests"]:
            if args.hook:
                hook_log(f"capture skipped (no user request): {path}")
            else:
                print("Nothing to capture: no user requests in this transcript.")
            return
        data["session_id"] = hook.get("session_id") or data["session_id"] or Path(path).stem
        data["cwd"] = args.cwd or hook.get("cwd") or data["cwd"]
        data["tool"] = args.tool
        ensure_server()
        r = api("POST", "/api/v1/sessions/capture", data)
        msg = f"captured {data['tool']} session {data['session_id'][:8]} into '{r['project_id']}' ({len(data['requests'])} requests, {len(data['files'])} files)"
        if args.hook:
            hook_log(msg)
        else:
            print(msg)
    except SystemExit as e:
        if args.hook:
            hook_log(f"capture failed: {e}")
            return
        raise


OPENCODE_BIN = os.environ.get("OPENCODE_BIN", str(Path.home() / "AppData/Local/Programs/ai.opencode.desktop/resources/opencode-cli.exe"))


def _ping_model(model: str) -> str:
    """One tiny request through OpenCode: 'ok' or the provider's error message."""
    try:
        p = subprocess.run([OPENCODE_BIN, "run", "--standalone", "--format", "json", "--archived", "-m", model,
                            "Reply with the single word OK."], capture_output=True, text=True, timeout=120,
                           encoding="utf-8", errors="replace", cwd=str(DATA))
    except Exception as e:
        return f"error: {e}"
    out = p.stdout + p.stderr
    for line in out.splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("type") == "error":
            return "unavailable: " + str((ev.get("error") or {}).get("message", "error"))[:110]
        part = ev.get("part") or {}
        if part.get("type") == "text" and part.get("text", "").strip():
            return "ok"
    return "no answer"


def cmd_models(args):
    ensure_server()
    info = api("GET", "/api/v1/models")
    print(f"Default chain: {info['default']}")
    for pid, p in info["projects"].items():
        print(f"  {pid:<14} {p['chain']}")
    chain = info["projects"][args.project]["expanded"] if args.project else info["default_expanded"]
    print(f"\nTried in this order{' for ' + args.project if args.project else ''}:")
    for i, m in enumerate(chain, 1):
        status = f"  {_ping_model(m)}" if args.test else ""
        print(f"  {i:>2}. {m}{status}", flush=True)
    if not args.test:
        print("\nAdd --test to check which of these answer right now (one tiny request each).")


def cmd_set_model(args):
    chain = "" if args.chain.strip().lower() == "default" else ",".join(m.strip() for m in args.chain.split(",") if m.strip())
    if not args.project and not chain:
        f = DATA / "models.txt"
        if f.exists():
            f.unlink()
        print("Default chain reset to the built-in one.")
        return
    if args.project:
        ensure_server()
        p = next((p for p in api("GET", "/api/v1/projects") if p["id"] == args.project), None)
        if not p:
            raise SystemExit(f"No project {args.project}")
        p["standin_model"] = chain or None
        body = {k: p[k] for k in ("id", "name", "description", "repo_path", "rules", "standin_agent_id", "standin_model")}
        api("POST", "/api/v1/projects", body)
        print(f"{args.project}: {chain or '(default chain)'}")
    else:
        DATA.mkdir(parents=True, exist_ok=True)
        f = DATA / "models.txt"
        f.write_text("# AIVORA default stand-in models, tried in order. 'opencode/*' = every OpenCode model.\n"
                     + "\n".join(chain.split(",")) + "\n", encoding="utf-8")
        print(f"Default chain saved to {f}: {chain}")


def cmd_status(args):
    ensure_server()
    runs = api("GET", "/api/v1/runs" + (f"?project_id={args.project}" if args.project else ""))
    if not runs:
        print("No runs yet.")
    for r in runs[:20]:
        print(f"{r['created_at'][:16]}  {r['agent_id']:<10} {r['project_id']:<16} {r['status']:<11} {r['branch']}")


def cmd_brief(args):
    ensure_server()
    print(json.dumps(api("GET", f"/api/v1/handoffs/current?project_id={args.project}"), indent=2))


def main():
    # Windows defaults to cp1252 for piped output; hooks and reports contain non-ASCII text.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(description="AIVORA CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve").set_defaults(fn=cmd_serve)
    sub.add_parser("up").set_defaults(fn=cmd_up)
    s = sub.add_parser("setup-project")
    s.add_argument("--id", required=True)
    s.add_argument("--name", required=True)
    s.add_argument("--repo", required=True)
    s.add_argument("--description", default="")
    s.add_argument("--rule", action="append")
    s.add_argument("--lead", default="claude")
    s.add_argument("--standin", default="opencode")
    s.add_argument("--model", default=None)
    s.set_defaults(fn=cmd_setup_project)
    for name, fn in (("dispatch", cmd_dispatch), ("report", cmd_report)):
        s = sub.add_parser(name)
        s.add_argument("--cwd")
        s.add_argument("--project")
        s.add_argument("--hook", action="store_true")
        if name == "dispatch":
            s.add_argument("--trigger", default="manual")
            s.add_argument("--transcript", help="Claude Code transcript to build the hand-off from")
        else:
            s.add_argument("--ack", action="store_true")
        s.set_defaults(fn=fn)
    s = sub.add_parser("capture")
    s.add_argument("--hook", action="store_true")
    s.add_argument("--transcript")
    s.add_argument("--cwd")
    s.add_argument("--tool", default="claude-code")
    s.set_defaults(fn=cmd_capture)
    s = sub.add_parser("models")
    s.add_argument("--project")
    s.add_argument("--test", action="store_true")
    s.set_defaults(fn=cmd_models)
    s = sub.add_parser("set-model")
    s.add_argument("chain", help='comma-separated, e.g. "openai/gpt-6-luna,opencode/big-pickle,opencode/*"; "default" = use the default chain')
    s.add_argument("--project")
    s.set_defaults(fn=cmd_set_model)
    s = sub.add_parser("status")
    s.add_argument("--project")
    s.set_defaults(fn=cmd_status)
    s = sub.add_parser("brief")
    s.add_argument("--project", required=True)
    s.set_defaults(fn=cmd_brief)
    args = ap.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
