<p align="center"><img src="frontend/logo.png" alt="AIVORA" width="120"></p>

# AIVORA

**A local-first hub where your AI agents share memory, hand work to each other, and keep a record of who changed what.**

AIVORA runs on your own computer. Claude Code, Claude Desktop, OpenCode, ChatGPT and other agents connect to it
over [MCP](https://modelcontextprotocol.io/) or its REST API, each with its own token, and you stay in control
of what each one can see and do.

## Why

- **Work doesn't stop at a usage limit.** When Claude Code hits its limit mid-task, AIVORA hands the task to
  OpenCode with Claude's instructions, on a separate git branch. When Claude is back, it gets a report of
  what changed, and nothing is merged without you.
- **One memory for every agent.** Notes, decisions and past sessions live in one place that every connected
  agent can search, instead of being stuck in one chat.
- **A record of who changed what.** Every stand-in run and every file change is logged per agent.

## Features

| Area | Status |
|---|---|
| Agents, per-agent tokens, projects | Working, tested |
| Shared memory (Ollama `nomic-embed-text` embeddings, hash fallback), duplicate superseding, secret redaction | Working, tested |
| Hand-offs at the usage limit, stand-in runs, change ledger, away report | Working, tested with a real OpenCode run |
| Session capture: Claude Code sessions saved to memory when they end | Working |
| Tasks with approvals; messages between agents (stored, read by polling) | Working, tested |
| MCP tools: `whoami`, `memory_write`, `memory_search`, `recall`, `handoff_*`, `away_report`, `ledger`, `record_my_changes` | Working |
| ChatGPT connector (custom MCP plugin over a tunnel) | Working |
| Web dashboard and live event stream (SSE) | Working |
| Desktop companion: notification triage with a local model, approved-task executor, app discovery | Working, see [docs/COMPANION.md](docs/COMPANION.md) |
| Optional 3D view of agents via Agent Floor (set `AGENT_FLOOR_URL`) | Working, off by default |
| A2A task exchange | **Not implemented** (agent card only) |
| PostgreSQL/pgvector, model router | Not used yet (SQLite) |

## Quick start (Windows)

Requires Python (tested on 3.14) and git. [OpenCode](https://opencode.ai) is needed for hand-offs, and
[Ollama](https://ollama.com) is optional for better memory search.

```powershell
git clone https://github.com/Navya2056/aivora.git
cd aivora\backend
python -m pip install -r requirements.txt
python ..\scripts\aivora.py up        # starts the server in the background
```

- Dashboard: http://127.0.0.1:8000 (paste the owner token from `%USERPROFILE%\.aivora\owner.token` once)
- API docs: http://127.0.0.1:8000/docs
- MCP endpoint: http://127.0.0.1:8000/mcp/ (bearer token per agent)
- All data (database, tokens, run logs, worktrees) lives in `%USERPROFILE%\.aivora\`, never in a project repo.

Run the tests with `cd backend; python -m pytest -q`.

### Keep it running

`aivora.py up` does nothing if the server is already up and starts it if not, so a scheduled task can keep it
alive. This one runs it at sign-in and every 5 minutes, with no window:

```powershell
$act  = New-ScheduledTaskAction -Execute "pythonw.exe" -Argument '"<path-to>\aivora\scripts\aivora.py" up'
$trig = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$trig.Repetition = (New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 5)).Repetition
Register-ScheduledTask -TaskName "AIVORA keep-alive" -Action $act -Trigger $trig
```

## Connect your agents

Each agent needs its own token. The owner registers it (from the dashboard or `POST /api/v1/agents` with the
owner token), and the token is shown once.

**Claude Code** gets an MCP entry and three hooks, which hand work off at the usage limit, report what
happened while it was away, and save each session to memory:

```jsonc
// ~/.claude.json
"mcpServers": { "aivora": { "type": "http", "url": "http://127.0.0.1:8000/mcp/",
                            "headers": { "Authorization": "Bearer <claude-agent-token>" } } }

// ~/.claude/settings.json
"hooks": {
  "StopFailure":  [{ "matcher": "rate_limit", "hooks": [{ "type": "command", "command": "python <path-to>/aivora/scripts/aivora.py dispatch --hook --trigger rate_limit" }] }],
  "SessionStart": [{ "hooks": [{ "type": "command", "command": "python <path-to>/aivora/scripts/aivora.py report --hook" }] }],
  "SessionEnd":   [{ "hooks": [{ "type": "command", "command": "python <path-to>/aivora/scripts/aivora.py capture --hook" }] }]
}
```

**Claude Desktop** only starts local MCP servers, so it uses the stdio bridge, which reads the token from
`%USERPROFILE%\.aivora\agents\<agent>.token`:

```json
"aivora": { "command": "python", "args": ["<path-to>\\aivora\\scripts\\aivora_mcp_stdio.py", "--agent", "<agent-name>"] }
```

**OpenCode** (`~/.config/opencode/opencode.json`) can read its token from a file, so the key never sits in
the config:

```json
"aivora": { "type": "remote", "url": "http://127.0.0.1:8000/mcp/",
            "headers": { "Authorization": "Bearer {file:<home>/.aivora/agents/opencode-agent.token}" } }
```

Check it with a run that calls `aivora.whoami`. (Some OpenCode versions show no servers in `opencode mcp list`
even when they work.)

**ChatGPT** connects as a custom MCP plugin with OAuth. `scripts\chatgpt-tunnel.ps1` opens a tunnel on demand
and copies its URL; `-Stop` closes it.

## Command line

`scripts/aivora.py` uses only the Python standard library, so hooks can call it with any Python.

| Command | Does |
|---|---|
| `up` / `serve` | Start the server in the background / in the foreground |
| `status [--project ID]` | List stand-in runs |
| `setup-project --id ID --name NAME --repo PATH` | Register a project for hand-offs |
| `dispatch [--hook] [--trigger manual\|rate_limit]` | Hand the current work to the stand-in |
| `report [--ack]` | Show (and acknowledge) what other agents did while you were away |
| `brief --project ID` | Print the current hand-off brief |
| `capture [--hook]` | Save a Claude Code session into memory |
| `models [--test]` / `set-model "a,b,opencode/*"` | Show, test or change the stand-in model chain |

## Security model

- One **owner token** (you) and one **bearer token per agent**. Identity always comes from the token, never
  from an id in the request body.
- Only the owner registers agents, assigns projects, sets execution levels, approves or rejects tasks and
  dispatches hand-offs. An agent can't grant itself anything.
- Every memory, task, conversation, run and ledger query is filtered to the caller's projects; other
  projects look like "not found".
- Stand-in work happens on its own `AIVORA/opencode/...` branch in a separate worktree, with pushes, merges,
  resets and network tools denied. Nothing is merged without you.
- Secrets are redacted before anything is saved to memory.
- Approvals are stored in the database, so they survive a restart; a rejected task can't be approved later.
- `autonomous` mode only applies if the owner gave the creating agent that level; otherwise it falls back to
  `supervised`.

## Documentation

- [docs/HANDOFF.md](docs/HANDOFF.md): hand-offs, hooks, ledger, stand-in models
- [docs/MEMORY.md](docs/MEMORY.md): personal memory, session capture, redaction
- [docs/COMPANION.md](docs/COMPANION.md): desktop companion, notification triage, local model, approvals
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): technical architecture
- [docs/MVP_PLAN.md](docs/MVP_PLAN.md): original MVP roadmap

## Inspiration

- [OpenClaw](https://github.com/openclaw/openclaw): local-first agent gateway, memory engine, MCP/A2A, multi-agent routing
- [OpenClaw Shared Memory plugin](https://github.com/dhruvja/openclaw-shared-memory): memory_share / memory_recall tool design
- [MemoryDB](https://github.com/iamfuntime/memorydb): self-hosted memory layer with PostgreSQL + pgvector and hybrid search
- [Agent KB](https://arxiv.org/html/2507.06229): cross-framework shared knowledge
- [Junto Memory](https://github.com/LiveViewTech/junto-memory): MCP shared memory server and multi-agent coordination
- [Microsoft Agent Framework](https://github.com/microsoft/agent-framework), [CrewAI](https://github.com/crewAIInc/crewAI),
  [smolagents](https://github.com/huggingface/smolagents): multi-agent orchestration
- [A2A Protocol](https://a2a-protocol.org/) and [MCP](https://modelcontextprotocol.io/)
