"""Dispatch a hand-off to a stand-in coding agent (OpenCode by default).

Flow:
1. snapshot the lead's working tree (including uncommitted edits) without touching it;
2. create branch AIVORA/<agent>/<stamp> + a separate worktree from that snapshot;
3. run the agent non-interactively in the worktree with the brief and a locked-down config;
4. when it exits: run the brief's checks, commit everything under the agent's name,
   and write a ledger row per changed file (computed from git, not trusted from the agent).
"""

import json
import os
import shlex
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from app.auth import OWNER_ID
from app.config import settings
from app.db import SessionLocal
from app.events import bus
from app.handoff import gitops
from app.handoff.service import current_handoff, get_project, record_changes, run_to_dict
from app.models import Agent, Handoff, Run

REPORT_FILE = "AIVORA_REPORT.md"
BRIEF_FILE = "AIVORA_BRIEF.md"
PROMPT = (f"Your instructions are in the attached hand-off brief. Read all of it first, then follow it exactly, "
          f"and finish by writing {REPORT_FILE} in this folder as the brief describes.")
_procs: Dict[str, subprocess.Popen] = {}
_lock = threading.Lock()

# Shell commands the stand-in may never run (OpenCode permission patterns).
DENIED_SHELL = [
    "git push*", "git commit*", "git reset*", "git checkout*", "git switch*", "git rebase*", "git merge*",
    "git branch -D*", "git worktree*", "git remote*", "git config*", "git clean*",
    "ssh*", "scp*", "sftp*", "rsync*", "curl*", "wget*", "Invoke-WebRequest*", "iwr *", "Invoke-RestMethod*", "irm *",
    "npm publish*", "docker push*", "docker login*", "gh *", "pm2*", "systemctl*",
]

BUILTIN_RULES = [
    "Work only inside this folder. Never read or write files outside it.",
    "Do not run git commit, push, reset, checkout, rebase, merge or change git config. AIVORA commits your work for you.",
    "Never connect to any server (ssh, scp, sftp, rsync, curl, wget, deploy tools). Never deploy or release anything.",
    "Do not read or print secrets (.env files, tokens, passwords, keys) and never write secrets into files.",
    "Do only what the steps say. Do not refactor, rename or 'improve' anything the steps don't ask for.",
    "If a step is unclear, risky, or would break a rule: do not guess. Mark it blocked in your report and move on.",
]


def _now() -> datetime:
    return datetime.utcnow()


def build_brief(project, handoff: Handoff, lead_id: str, agent_id: str) -> str:
    steps = handoff.steps or []
    step_lines = [f"{i + 1}. [{s.get('status', 'todo')}] {s.get('text', '')}" + (f"  (note: {s['note']})" if s.get("note") else "")
                  for i, s in enumerate(steps)] or ["1. [todo] Achieve the goal above."]
    rules = list(project.rules or []) + list(handoff.rules or []) + BUILTIN_RULES
    scope = handoff.allowed_paths or []
    parts = [
        f"# Hand-off from {lead_id} to {agent_id}",
        "",
        f"You are standing in for **{lead_id}**, who has paused (usage limit). You are working on project "
        f"**{project.name}** in an isolated git branch. Follow this brief exactly; {lead_id} and the owner will review "
        "every change you make before anything is merged.",
        "",
        "## Goal", handoff.goal.strip(), "",
    ]
    if (handoff.context or "").strip():
        parts += ["## Context", handoff.context.strip(), ""]
    parts += ["## Steps",
              "Do the steps that are not [done], in order. Steps marked [done] are finished: do not redo them.",
              *step_lines, ""]
    parts += ["## Rules (non-negotiable)", *[f"- {r}" for r in rules], ""]
    if scope:
        parts += ["## Files you may change", "Change only files under these paths. Anything else is out of scope:",
                  *[f"- `{p}`" for p in scope], ""]
    if handoff.checks:
        parts += ["## Checks", "Run these before you finish and fix what fails (within scope):",
                  *[f"- `{c}`" for c in handoff.checks], ""]
    parts += [
        "## When you finish (required)",
        f"Create the file `{REPORT_FILE}` in the root of this folder with exactly these sections:",
        "```",
        "## Steps",
        "- 1: done | partly | blocked | skipped: <one line on what you did or why not>",
        "## Files changed",
        "- <path>: <why>",
        "## Open questions",
        "- <anything the lead must decide>",
        "```",
        "Then stop. Do not start work that isn't in the steps.",
    ]
    return "\n".join(parts)


def _opencode_config() -> Dict[str, Any]:
    return {
        "$schema": "https://opencode.ai/config.json",
        "permission": {
            "edit": "allow",
            "read": {"*": "allow", "*.env": "deny", "*.env.*": "deny", "*.env.example": "allow",
                     "*.pem": "deny", "*.key": "deny", "*id_rsa*": "deny", "*.token": "deny"},
            "bash": {"*": "allow", **{p: "deny" for p in DENIED_SHELL}},
            "external_directory": "deny",
            "webfetch": "deny",
        },
    }


def _command(brief_path: str, model: Optional[str], title: str) -> List[str]:
    bin_ = settings.OPENCODE_BIN
    if bin_.endswith(".py"):  # test double / custom python runner
        return [sys.executable, bin_, PROMPT, brief_path] + ([model] if model else [])
    cmd = [bin_, "run", "--standalone", "--format", "json", "--auto", "--title", title, "--file", brief_path]
    if model:
        cmd += ["--model", model]
    return cmd + [PROMPT]


_models_cache: Dict[str, Any] = {"at": 0.0, "models": []}


def available_models() -> List[str]:
    """Models OpenCode can use right now (cached for 10 minutes)."""
    if time.time() - _models_cache["at"] < 600 and _models_cache["models"]:
        return _models_cache["models"]
    models: List[str] = []
    if not settings.OPENCODE_BIN.endswith(".py"):
        try:
            p = subprocess.run([settings.OPENCODE_BIN, "models"], capture_output=True, text=True, timeout=60,
                               encoding="utf-8", errors="replace")
            models = [ln.strip() for ln in p.stdout.splitlines() if "/" in ln and " " not in ln.strip()]
        except Exception:
            models = []
    _models_cache.update(at=time.time(), models=models)
    return models


def default_chain() -> str:
    """The owner's default chain: models.txt in the data dir if present, else the setting."""
    f = settings.data_dir / "models.txt"
    if f.exists():
        text = ",".join(ln.strip() for ln in f.read_text(encoding="utf-8").splitlines()
                        if ln.strip() and not ln.strip().startswith("#"))
        if text:
            return text
    return settings.OPENCODE_MODEL


def expand_chain(chain: Optional[str], available: Optional[List[str]] = None) -> List[Optional[str]]:
    """'a,b,opencode/*' -> ['a', 'b', every available opencode/ model not already listed]."""
    items = [m.strip() for m in (chain or "").split(",") if m.strip()]
    out: List[str] = []
    for m in items:
        if m.endswith("/*"):
            prefix = m[:-1]
            for a in (available if available is not None else available_models()):
                if a.startswith(prefix) and a not in out:
                    out.append(a)
        elif m not in out:
            out.append(m)
    return out or [None]


def _block_push_env() -> Dict[str, str]:
    """Rewrite every push URL to an invalid scheme, so `git push` fails even if a pattern is missed."""
    return {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "url.aivora-push-blocked://.pushInsteadOf", "GIT_CONFIG_VALUE_0": "",
            "GIT_TERMINAL_PROMPT": "0"}


def dispatch(project_id: str, trigger: str = "manual", agent_id: Optional[str] = None, model: Optional[str] = None,
             wait: bool = False) -> Dict[str, Any]:
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    if not project.repo_path or not gitops.is_repo(project.repo_path):
        raise HTTPException(status_code=422, detail="Project has no git repository (set repo_path)")
    handoff = current_handoff(project_id)
    if not handoff:
        raise HTTPException(status_code=409, detail="No open hand-off brief for this project")
    agent_id = agent_id or project.standin_agent_id or "opencode"
    model = model or project.standin_model or default_chain() or None

    db = SessionLocal()
    try:
        active = db.query(Run).filter(Run.project_id == project_id, Run.status.in_(["queued", "running"])).first()
        if active:  # hooks can fire more than once: never start two stand-ins on one project
            return {**run_to_dict(active), "already_running": True}
        agent = db.query(Agent).filter(Agent.id == agent_id, Agent.revoked.is_(False)).first()
        if not agent or project_id not in (agent.project_ids or []):
            raise HTTPException(status_code=422, detail=f"Stand-in agent '{agent_id}' is not registered for this project")

        repo = project.repo_path
        base_head = gitops.head(repo)
        snap, dirty = gitops.snapshot_working_tree(repo, f"AIVORA snapshot of {handoff.author_id}'s working tree at hand-off")
        run = Run(handoff_id=handoff.id, project_id=project_id, agent_id=agent_id, trigger=trigger, status="queued",
                  base_commit=snap, created_at=_now())
        db.add(run)
        db.commit()
        db.refresh(run)
        short = run.id[:8]
        run.branch = f"AIVORA/{agent_id}/{_now():%Y%m%d-%H%M}-{short}"
        run.worktree_path = str(settings.data_dir / "worktrees" / project_id / short)
        run_dir = settings.data_dir / "runs" / run.id
        run_dir.mkdir(parents=True, exist_ok=True)
        run.log_path = str(run_dir / "output.log")
        try:
            gitops.add_worktree(repo, run.worktree_path, run.branch, snap)
        except Exception as e:
            run.status, run.finished_at, run.agent_summary = "failed", _now(), f"[AIVORA] could not create worktree: {e}"
            db.commit()
            raise HTTPException(status_code=500, detail=str(e))
        h = db.query(Handoff).filter(Handoff.id == handoff.id).first()
        h.status = "dispatched"
        db.commit()
        run_id, worktree, log_path = run.id, run.worktree_path, run.log_path
        out = run_to_dict(run)
    finally:
        db.close()

    lead_id = handoff.author_id.replace(" (auto)", "")
    if dirty:  # the lead's own uncommitted edits are part of the ledger too
        record_changes(project_id, lead_id, repo, base_head, snap, handoff_id=handoff.id,
                       branch="(uncommitted at hand-off)", allowed_paths=None)

    brief = build_brief(project, handoff, lead_id, agent_id)
    # The brief stays in AIVORA's run folder and is attached to the prompt: nothing extra lands in the repo.
    (Path(log_path).parent / "brief.md").write_text(brief, encoding="utf-8")
    cfg_path = Path(log_path).parent / "opencode.json"
    cfg_path.write_text(json.dumps(_opencode_config(), indent=2), encoding="utf-8")

    bus.emit(agent_id, "run.dispatched", f"{agent_id} took over {project_id} ({trigger}) on {out['branch']}", task_id=run_id)
    t = threading.Thread(target=_execute, args=(run_id, brief, model, str(cfg_path), handoff.checks or [], handoff.allowed_paths or []),
                         daemon=True, name=f"AIVORA-run-{run_id[:8]}")
    t.start()
    if wait:
        t.join()
        db = SessionLocal()
        try:
            return run_to_dict(db.query(Run).filter(Run.id == run_id).first())
        finally:
            db.close()
    return out


def _set(run_id: str, **fields) -> None:
    db = SessionLocal()
    try:
        r = db.query(Run).filter(Run.id == run_id).first()
        for k, v in fields.items():
            setattr(r, k, v)
        db.commit()
    finally:
        db.close()


def _kill_tree(p: subprocess.Popen) -> None:
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
        else:
            os.killpg(p.pid, signal.SIGKILL)
    except Exception:
        p.kill()


def _provider_failed(log_path: str, start: int, worktree: str) -> bool:
    """True if this attempt ended on a model/provider error (usage limit, model not allowed, ...) and the agent
    didn't finish, so the next model in the chain should continue. Any files it already changed stay in the
    worktree, and the next model picks up from there."""
    try:
        with open(log_path, encoding="utf-8", errors="replace") as f:
            f.seek(start)
            chunk = f.read()
    except OSError:
        return False
    events = []
    for line in chunk.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                events.append(json.loads(line))
            except ValueError:
                pass
    errors = [e for e in events if e.get("type") == "error"]
    if not errors:
        return False
    finished = (Path(worktree) / REPORT_FILE).exists()  # the agent wrote its final report: it got to the end
    return not finished


def _cancelled(run_id: str) -> bool:
    db = SessionLocal()
    try:
        r = db.query(Run).filter(Run.id == run_id).first()
        return bool(r and r.status == "cancelled")
    finally:
        db.close()


def _execute(run_id: str, brief: str, model: Optional[str], cfg_path: str, checks: List[str], allowed: List[str]) -> None:
    db = SessionLocal()
    try:
        r = db.query(Run).filter(Run.id == run_id).first()
        worktree, log_path, agent_id = r.worktree_path, r.log_path, r.agent_id
    finally:
        db.close()
    env = dict(os.environ)
    env.update(_block_push_env())
    env["OPENCODE_CONFIG"] = cfg_path
    env["AIVORA_RUN_ID"] = run_id
    # OpenCode takes its project folder from $PWD, not the process cwd. An inherited PWD (e.g. the shell that
    # started AIVORA) would point it at the wrong folder, so pin it to the worktree.
    env["PWD"] = worktree
    env.pop("OLDPWD", None)
    status, exit_code = "failed", None
    # model may be a comma-separated fallback chain: "openai/gpt-6-luna,opencode/deepseek-v4.1-flash-free"
    models = expand_chain(model)
    deadline = time.time() + settings.RUN_TIMEOUT_MINUTES * 60
    try:
        with open(log_path, "w", encoding="utf-8", errors="replace") as log:
            for i, m in enumerate(models):
                if i:
                    log.write(f"\n[AIVORA] model {models[i - 1]} stopped on a provider error (e.g. usage limit); "
                              f"continuing with {m} from the current files\n")
                    log.flush()
                start = log.tell()
                brief_path = Path(log_path).parent / "brief.md"
                if not brief_path.exists():
                    brief_path.write_text(brief, encoding="utf-8")
                kwargs = {"cwd": worktree, "env": env, "stdout": log, "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL}
                if os.name == "nt":
                    kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, "CREATE_NO_WINDOW", 0)
                else:
                    kwargs["start_new_session"] = True
                p = subprocess.Popen(_command(str(brief_path), m, f"AIVORA hand-off {run_id[:8]}"), **kwargs)
                with _lock:
                    _procs[run_id] = p
                _set(run_id, status="running", started_at=_now(), pid=p.pid, model_used=m, models_tried=models[: i + 1])
                try:
                    exit_code = p.wait(timeout=max(1, deadline - time.time()))
                    status = "finished" if exit_code == 0 else "failed"
                except subprocess.TimeoutExpired:
                    _kill_tree(p)
                    status = "timeout"
                    break
                log.flush()
                if not _provider_failed(log_path, start, worktree) or _cancelled(run_id):
                    break
                status = "failed"
    except Exception as e:  # e.g. binary missing
        with open(log_path, "a", encoding="utf-8") as log:
            log.write(f"\n[AIVORA] could not run stand-in: {e}\n")
    finally:
        with _lock:
            _procs.pop(run_id, None)
    db = SessionLocal()
    try:
        if db.query(Run).filter(Run.id == run_id).first().status == "cancelled":
            status = "cancelled"
    finally:
        db.close()
    finalize(run_id, status, exit_code, checks, allowed)


def _agent_text_from_log(log_path: str) -> str:
    """Last assistant text from OpenCode's --format json event stream (best effort)."""
    texts: List[str] = []
    try:
        for line in Path(log_path).read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            part = ev.get("part") if isinstance(ev.get("part"), dict) else ev
            if part.get("type") == "text" and part.get("text"):
                texts.append(part["text"])
    except OSError:
        pass
    return texts[-1] if texts else ""


def finalize(run_id: str, status: str, exit_code: Optional[int], checks: List[str], allowed: List[str]) -> Dict[str, Any]:
    db = SessionLocal()
    try:
        r = db.query(Run).filter(Run.id == run_id).first()
        project = get_project(r.project_id)
        worktree, agent_id, base, branch, handoff_id = r.worktree_path, r.agent_id, r.base_commit, r.branch, r.handoff_id
    finally:
        db.close()

    report_path = Path(worktree) / REPORT_FILE
    summary = report_path.read_text(encoding="utf-8", errors="replace") if report_path.exists() else ""
    if report_path.exists():
        report_path.unlink()  # the report is metadata, not part of the code change
    if not summary:
        summary = _agent_text_from_log(r.log_path or "")
    brief_path = Path(worktree) / BRIEF_FILE
    if brief_path.exists():
        brief_path.unlink()  # a stand-in may copy the brief into the folder: it's not part of the code change

    check_results = []
    for c in checks:
        try:
            p = subprocess.run(c, shell=True, cwd=worktree, capture_output=True, text=True, timeout=600,
                               encoding="utf-8", errors="replace", env={**os.environ, **_block_push_env()})
            check_results.append({"command": c, "ok": p.returncode == 0, "exit_code": p.returncode,
                                  "output_tail": (p.stdout + p.stderr)[-1500:]})
        except subprocess.TimeoutExpired:
            check_results.append({"command": c, "ok": False, "exit_code": -1, "output_tail": "timed out"})

    result = None
    try:
        result = gitops.commit_all(worktree, f"{agent_id} (AIVORA stand-in)", f"{agent_id}@AIVORA.local",
                                   f"[AIVORA] {agent_id} stand-in work, run {run_id[:8]}\n\nHand-off {handoff_id}\nStatus: {status}")
    except Exception as e:
        summary += f"\n\n[AIVORA] commit failed: {e}"
    head = result or base
    changes = record_changes(r.project_id, agent_id, project.repo_path, base, head, run_id=run_id, handoff_id=handoff_id,
                             branch=branch, allowed_paths=allowed) if result else []
    violations = [f"changed {c['path']} outside allowed paths" for c in changes if c["outside_scope"]]
    _set(run_id, status=status, exit_code=exit_code, finished_at=_now(), result_commit=result, agent_summary=summary,
         checks_result=check_results, violations=violations)
    db = SessionLocal()
    try:
        h = db.query(Handoff).filter(Handoff.id == handoff_id).first()
        if h and h.status == "dispatched":
            h.status = "open"  # back to the lead
        db.commit()
    finally:
        db.close()
    bus.emit(agent_id, f"run.{status}", f"{agent_id} {status}: {len(changes)} file(s) changed on {branch}", task_id=run_id)
    db = SessionLocal()
    try:
        return run_to_dict(db.query(Run).filter(Run.id == run_id).first())
    finally:
        db.close()


def cancel(run_id: str) -> Dict[str, Any]:
    _set(run_id, status="cancelled")
    with _lock:
        p = _procs.get(run_id)
    if p:
        _kill_tree(p)
    db = SessionLocal()
    try:
        return run_to_dict(db.query(Run).filter(Run.id == run_id).first())
    finally:
        db.close()


def recover_interrupted() -> None:
    """Runs that were 'running' when AIVORA stopped: commit what's in their worktree and record it."""
    db = SessionLocal()
    try:
        stale = [(r.id, r.handoff_id) for r in db.query(Run).filter(Run.status.in_(["queued", "running"])).all()]
    finally:
        db.close()
    for run_id, handoff_id in stale:
        db = SessionLocal()
        try:
            h = db.query(Handoff).filter(Handoff.id == handoff_id).first()
            checks, allowed = (h.checks or [], h.allowed_paths or []) if h else ([], [])
        finally:
            db.close()
        try:
            finalize(run_id, "interrupted", None, [], allowed)
        except Exception:
            _set(run_id, status="interrupted", finished_at=_now())
