# Hand-offs: when Claude hits its limit, OpenCode carries on

## The idea

Claude (the **lead**) works normally. When its turn fails with a usage limit, a Claude Code hook gives AIVORA
the session transcript, and AIVORA builds the **hand-off brief from it, at no Claude cost**:

- the goal: your latest request (earlier requests go into the context);
- the steps: Claude's own task list with what's done, in progress and still to do;
- the context: Claude's last messages and the files it edited;
- the repo: the session folder's git repo, or the repo most edited files are in (registered automatically).

AIVORA then starts a **stand-in** (OpenCode) on that brief, in its **own git branch and folder**, with Claude's
unsaved edits included. When Claude comes back, the next session start prints a **report** of who changed which
files where, with instructions to review before anything is merged.

### Work that isn't in a git repo

If the edited files aren't in any repo, AIVORA **creates one** at hand-off time, with these guards:

- The folder is the project folder of the edited files: the highest folder below a protected folder (e.g.
  `Desktop\Dashboard shOWROOM`) that **doesn't already contain another repo**. If the size limit refuses it,
  the next folder down is tried.
- Never: your home folder, Desktop, Documents, Downloads, Pictures/Videos/Music, the OneDrive root, a drive
  root, anything under `AppData` (temp and scratch folders), `.claude`, `.aivora`, `.config`, `.local`.
  Add more with the `AIVORA_PROTECTED_DIRS` environment variable.
- At most 20,000 files and 1 GB; files over 50 MB stay on disk but out of git (`.git/info/exclude`).
- A `.gitignore` is added if there isn't one (keeps `.env`, keys, `node_modules`, `.venv`, logs out of git).
- The first commit is the folder as it is at that moment (your/Claude's unsaved edits included), on the
  folder's own branch; the stand-in then works on its separate `AIVORA/opencode/...` branch as usual.

The dashboard's event list shows `repo.created` or `repo.refused` with the reason.

Claude can still write an explicit brief (`handoff_update`) for a long or risky task where exact allowed paths
and checks matter. An explicit brief updated in the last 6 hours takes priority over the transcript.

```
Claude works ──► handoff_update (MCP) keeps the brief current
      │
      ▼ usage limit (StopFailure hook, matcher rate_limit)
AIVORA.py dispatch --hook
      │  1. snapshot Claude's working tree (incl. uncommitted edits), without touching it
      │  2. git worktree + branch  AIVORA/opencode/<time>-<id>
      │  3. opencode run --standalone --auto  (locked-down config, brief as the prompt)
      ▼
OpenCode works in ~/.aivora/worktrees/<project>/<id>, writes AIVORA_REPORT.md
      │
      ▼ exits (or times out after RUN_TIMEOUT_MINUTES)
AIVORA: runs the checks, commits as "opencode (AIVORA stand-in)", records every changed file in the ledger
      │
      ▼ next Claude session in that repo (SessionStart hook)
AIVORA.py report --hook  →  "opencode changed public/app.js (+12 −3) on AIVORA/opencode/... (2 files outside scope ⚠)"
```

## What "follow every instruction" is backed by

An AI agent can't be forced to obey a prompt, so AIVORA doesn't rely on obedience alone:

| Layer | What it does |
|---|---|
| Brief | Exact goal, ordered steps (done steps marked done), project rules, allowed paths, checks, required report format |
| OpenCode permissions | Denied: `git push/commit/reset/checkout/merge/rebase/config/remote`, `ssh/scp/sftp/rsync/curl/wget`, web fetch, files outside the folder, reading `.env`/keys |
| Git | Every push URL is rewritten to an invalid scheme for the stand-in's process, so a push fails even if a command slips past a pattern |
| Isolation | Separate worktree and branch; your checkout, index and branches are never touched; nothing is pushed or merged automatically |
| Verification | The ledger comes from `git diff`, not from what the agent says; changes outside `allowed_paths` are flagged; checks are run by AIVORA |
| Limits | One stand-in per project at a time, timeout, cancel button / `POST /runs/{id}/cancel` |

What it can't guarantee: that the stand-in's code is right. That's why every run lands on a branch for review.

## Who changed what

- `GET /api/v1/ledger?project_id=...`: one row per file per commit: agent, path, +/− lines, branch, commit, outside-scope flag.
- Claude's own uncommitted edits at the moment of the hand-off are recorded under Claude's name.
- Claude can record its own commits with the MCP tool `record_my_changes`.
- `GET /api/v1/report` (or MCP `away_report`): the per-run summary for the returning lead.

## Set up a project

```powershell
cd %USERPROFILE%\OneDrive\Desktop\OpenCode\AIVORA
backend\.venv\Scripts\python.exe scripts\AIVORA.py setup-project --id showroom --name "Modo Showroom" --repo <path-to-local-git-copy> --rule "No server changes until Navya says release." --rule "Never put secrets in files." --model openai/<model>
```

This registers the project, the `claude` and `opencode` agents, and saves their tokens in
`%USERPROFILE%\.aivora\agents\`. The owner token is `%USERPROFILE%\.aivora\owner.token`: paste it into the
dashboard (http://127.0.0.1:8000) once.

## Connect Claude Code (needs your OK: it changes Claude Code's config)

1. MCP server, so Claude can keep the brief up to date (token from `%USERPROFILE%\.aivora\agents\claude.token`):
   `claude mcp add --transport http --scope user AIVORA http://127.0.0.1:8000/mcp/ --header "Authorization: Bearer <token>"`
2. Hooks in `%USERPROFILE%\.claude\settings.json`:

```json
{
  "hooks": {
    "StopFailure": [
      { "matcher": "rate_limit", "hooks": [ { "type": "command",
        "command": "\"%USERPROFILE%/OneDrive/Desktop/OpenCode/AIVORA/backend/.venv/Scripts/python.exe\" \"%USERPROFILE%/OneDrive/Desktop/OpenCode/AIVORA/scripts/AIVORA.py\" dispatch --hook --trigger rate_limit" } ] }
    ],
    "SessionStart": [
      { "hooks": [ { "type": "command",
        "command": "\"%USERPROFILE%/OneDrive/Desktop/OpenCode/AIVORA/backend/.venv/Scripts/python.exe\" \"%USERPROFILE%/OneDrive/Desktop/OpenCode/AIVORA/scripts/AIVORA.py\" report --hook" } ] }
    ]
  }
}
```

If the Claude session runs outside a project repo (for example in your home folder), the rate-limit hook
hands off the open brief that was updated in the last 6 hours, and the SessionStart report lists unseen runs
from every project. Close a brief when its work is done (`POST /api/v1/handoffs/{id}/close`) so a later limit
doesn't restart finished work. Problems are logged to `%USERPROFILE%\.aivora\hook.log`.

## Stand-in model

The stand-in tries a **chain** of models in order. If one fails before doing any work (usage limit reached,
model not allowed, provider error, and no files changed), AIVORA moves to the next. The report says which
model did the work and which were skipped.

Default chain (every project uses it unless you set one for that project):

```
openai/gpt-6-luna, openai/gpt-5.6-luna, openai/gpt-5.6-terra,
opencode/deepseek-v4.1-flash-free, opencode/big-pickle, opencode/*
```

`opencode/*` means every OpenCode model available at that moment, so new free models are included
automatically. With a ChatGPT login only the `luna`/`terra` OpenAI models are accepted, and they share your
ChatGPT usage limit. Free OpenCode models have their own limits and send code to their providers.

```powershell
backend\.venv\Scripts\python.exe scripts\AIVORA.py models --test
```

```powershell
backend\.venv\Scripts\python.exe scripts\AIVORA.py set-model "opencode/big-pickle,opencode/*"
```

```powershell
backend\.venv\Scripts\python.exe scripts\AIVORA.py set-model "openai/gpt-6-luna,opencode/*" --project showroom
```

`models --test` sends one tiny request per model and shows which answer right now. `set-model` without
`--project` changes the default (saved in `%USERPROFILE%\.aivora\models.txt`); `set-model default` resets it.

## Manual use

- Hand off now: dashboard → Hand-offs → **Hand off now**, or `scripts\AIVORA.py dispatch --project showroom`
- Status: `scripts\AIVORA.py status`
- Report: `scripts\AIVORA.py report --project showroom`
- Review a run: `git diff <base> AIVORA/opencode/<...>` in the project repo; merge it yourself when happy.
