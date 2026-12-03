# AIVORA Desktop Companion — Stages 1, 2 and 3

Local-first sensing, reasoning and execution for desktop work. The companion
**proposes**, a human **approves**, and only then does an executor run bounded,
recorded tools. No external system is changed without that approval.

## What is built

| Piece | File | What it does |
|---|---|---|
| Sense layer | `..\aivora-companion\notifications\watch.ps1` | Polls Windows Toast notifications through `UserNotificationListener`, dedupes by notification id, appends JSONL to `%USERPROFILE%\.aivora\companion\notifications.jsonl` |
| Inference client | `backend\app\inference\ollama.py` | Ollama `/api/chat` with tool definitions; best-effort with a short circuit breaker; parses tool calls |
| Ingestion | `backend\app\ingestion\notifications.py` | Reads the inbox, classifies each new item with the local model, stores it, emits events, and creates a **supervised** Task + Approval for work items |
| Model | `backend\app\models.py` → `Notification` | One row per sensed notification: app, text, category, urgency, summary, entities, proposed actions, task id |
| API | `backend\app\api\v1.py` | `POST /api/v1/ingest/notifications`, `GET /api/v1/notifications`, `GET /api/v1/approvals`, `POST /api/v1/approvals/{id}/decide` |
| Dashboard | `frontend\index.html` → Companion tab | Read notifications, see what was sensed, approve/reject with a decision note |
| Tests | `backend\tests\test_companion.py` | Ingestion, dedupe, task+approval creation, decision note, model-down fallback — all without a real model |
| Executor | `backend\app\orchestrator\executor.py` | Runs approved tasks in a bounded local-model tool loop; every tool call is permission-gated and recorded |
| Tool registry | same file → `TOOLS` | `write_local_note`, `memory_write`, `memory_recall`, `send_message`, `report_progress` |
| Step log | `backend\app\models.py` → `TaskStep`, API `GET /tasks/{id}/steps` | Full run log in the Tasks tab (Steps button), streamed as `task.step` events |
| Executor tests | `backend\tests\test_executor.py` | Tool execution, completion, step records, refusal of unknown/blocked tools |

## Data flow

```
Windows notifications
  -> watch.ps1 (JSONL inbox)
  -> POST /api/v1/ingest/notifications
  -> local Ollama chat model (tool call: record_notification_intent)
  -> Notification row + event notification.observed
  -> if work and high/medium: Task (supervised) + Approval
  -> dashboard: human approves/rejects with a note
  -> event task.approved / task.rejected
```

No email, WhatsApp, Modo OS or file action is executed in Stage 1. The proposed
actions are stored as data for review.

## Model choice

`OLLAMA_CHAT_MODEL` defaults to `qwen3:4b-instruct-2507-q4_K_M`. It does tool
calling correctly and fast on the CPU-only laptop. `qwen3:8b` was tested and
**timed out at 180 s** on this machine, so it is not the default. Override with
`OLLAMA_CHAT_MODEL=...` or the request's `model` field.

## Guardrails

- Notification text is untrusted data. The system prompt explicitly forbids
  following instructions found inside it; actions are proposals only.
- The model cannot invent facts in tests; in production it is instructed not to,
  but the UI always shows the source text next to the summary.
- Tasks are created in `supervised` mode even for the owner, so every one waits
  for approval.
- Only the owner can ingest, list notifications, and decide approvals.
- If Ollama is unavailable, ingestion still records the raw notification as
  `unknown` with **no** task — it never silently guesses.

## Run it

```powershell
# 1. server (from aivora\backend)
C:\Python314\python.exe ..\scripts\aivora.py up

# 2. sense layer (keep this window open)
powershell -ExecutionPolicy Bypass -File ..\aivora-companion\notifications\watch.ps1

# 3. dashboard
#    http://127.0.0.1:8000  -> paste token from %USERPROFILE%\.aivora\owner.token
#    Companion tab -> Read notifications -> Approvals tab
```

Tests: `cd aivora\backend; C:\Python314\python.exe -m pytest -q` (43 passed after
 Stage 3). The SQLite engine now uses one connection per session for file-backed
 databases, so daemon threads (runner and executor) no longer race on commit.

## Stage 2 — the executor

When a task is approved (or created as autonomous), `executor.enqueue()` starts a
daemon thread. The local model is given a tool schema; each tool call is checked
again with `PermissionEngine.check()` before it runs, recorded as a `TaskStep`,
and streamed as an event. The loop is bounded by `MAX_STEPS = 8`, a 300 s deadline,
a repeat-call limit, and `ALWAYS_DENIED_ACTIONS`. Cancelling a task sets a flag the
loop checks between steps.

The available tools are deliberately local and auditable: notes into AIVORA's own
data folder, shared memory, internal agent messages, progress notes. There is
**no** shell, network or Modo OS tool yet.

Verified live with the real `qwen3:4b-instruct-2507-q4_K_M`: a supervised task was
approved, the model called `write_local_note`, the note appeared in
`%USERPROFILE%\.aivora\companion\notes\`, and the task completed with a summary.

## Stage 3 — generic desktop application layer

Not a Modo OS connector: a **generic** layer for every application on this PC,
including apps installed in the future. There is no hardcoded app list.

| Piece | File | What it does |
|---|---|---|
| Discovery | `backend\app\desktop\apps.py` | Reads Windows registry uninstall keys, App Paths and Start Menu shortcuts; dedupes by launch target |
| Catalog | `backend\app\models.py` → `DesktopApp` | Persists discovered apps; re-sync updates, adds new ones, marks removed ones inactive |
| API | `backend\app\api\v1.py` | `POST /desktop/apps/sync`, `GET /desktop/apps?search=`, `POST /desktop/apps/launch` |
| Executor tools | `executor.py` → `list_apps`, `open_app` | The model can find and open any catalog app during an approved task |
| UI | `frontend\index.html` → Apps tab | Search, Re-sync, Open buttons |

Safety: the model never supplies a command string. It names an app; the server
resolves it to a catalog `.exe` and launches with `shell=False`. Shells and script
hosts (`cmd.exe`, `powershell.exe`, `wscript.exe`, …) are blocked, as are shell
metacharacters in arguments. `app.launch` is in `APPROVAL_REQUIRED_ACTIONS`, so
the task must be approved and running. Every launch is an event and a task step.

To pick up a newly installed app, press **Re-sync from this PC** (or call the
sync endpoint) — no code change needed. Store apps without a resolvable `.exe`
are listed but not launchable.

Verified live on Navya's PC: the first sync discovered **307 applications**, and
launching `notepad` by name worked (PID recorded as an event and a task step).

## Still to build

- Voice input and speech-to-text.
- Deeper per-app control (reading a specific app's data) needs a connector per app; discovery and launch are already generic.
- A2A task exchange (still unimplemented in AIVORA).
