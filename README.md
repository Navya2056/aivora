# AIVORA — AI Agent Collaboration Platform

**AIVORA** is our own local-first AI agent collaboration platform: one interface to manage your AI ecosystem.

> Every AI agent should be able to communicate with other agents, access shared knowledge,
> receive tasks, contribute to projects and learn from previous work — while you retain control.

## Our founding decisions

| Decision | Choice |
|---|---|
| Memory | One central shared memory |
| Agent control | Manual approval + autonomous mode (both) |
| Deployment | Local-first |
| Objective | Complete agent collaboration platform |

## Main use: hand-offs between coding agents

When Claude hits its usage limit mid-task, AIVORA hands the work to OpenCode with Claude's brief, in an
isolated git branch, and records exactly which agent changed which files. When Claude is back it gets that
report. See **[docs/HANDOFF.md](docs/HANDOFF.md)**.

## Personal memory (self-hosted Dray)

Claude Code sessions are saved into a local memory when they end, secrets are redacted, and Claude Code,
Claude Desktop and OpenCode can search it with the MCP tool `recall`. See **[docs/MEMORY.md](docs/MEMORY.md)**.

## Quick start (Windows, local)

```powershell
cd AIVORA\backend
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe ..\scripts\AIVORA.py up      # starts the server in the background
```

- Dashboard: http://127.0.0.1:8000 (paste the owner token from `%USERPROFILE%\.aivora\owner.token` once)
- API docs: http://127.0.0.1:8000/docs
- MCP endpoint: http://127.0.0.1:8000/mcp/ (bearer token per agent)
- Data (database, tokens, run logs, worktrees): `%USERPROFILE%\.aivora\`, never inside a project repo

## Security model

- One **owner token** (you) and one **bearer token per agent**. Identity always comes from the token, never
  from an id in the request body.
- Only the owner registers agents, assigns projects, sets execution levels, approves/rejects tasks and
  dispatches hand-offs. An agent can't grant itself anything.
- Every memory, task, conversation, run and ledger query is filtered to the caller's projects; other
  projects look like "not found".
- Approvals live in the database, so they survive a restart; a rejected task can't be approved later.
- `autonomous` mode only applies if the owner gave the creating agent that level; otherwise it is
  downgraded to `supervised`.

## What works and what doesn't yet

| Area | Status |
|---|---|
| Agents, tokens, projects | Working, tested |
| Shared memory (Ollama `nomic-embed-text`, hash fallback), duplicate superseding | Working, tested |
| Tasks + approvals | Working, tested |
| Messages between agents | Working, tested (stored; agents read them by polling) |
| Hand-offs, stand-in runs, change ledger, away report | Working, tested with a fake agent and a real OpenCode run |
| Live event stream (SSE) | Working |
| MCP tools for the lead agent | Working |
| Desktop companion: notification sense layer + local model triage + approvals | Working (Stage 1) — see **[docs/COMPANION.md](docs/COMPANION.md)** |
| Executor for approved tasks (local tool loop, audited steps) | Working (Stage 2) — see **[docs/COMPANION.md](docs/COMPANION.md)** |
| Generic desktop app discovery + launch (future installs included) | Working (Stage 3) — see **[docs/COMPANION.md](docs/COMPANION.md)** |
| A2A task exchange | **Not implemented** (agent card only; the JSON-RPC endpoint says so) |
| Model router, PostgreSQL/pgvector | Not used yet (SQLite) |

Run the tests: `cd backend; .venv\Scripts\python.exe -m pytest -q`

## Documentation

- [docs/COMPANION.md](docs/COMPANION.md): desktop companion, notification ingestion, local model, approvals
- [docs/HANDOFF.md](docs/HANDOFF.md): hand-offs, hooks, ledger
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): original technical architecture
- [docs/MVP_PLAN.md](docs/MVP_PLAN.md): original MVP roadmap

## References (open-source building blocks we took inspiration from)

- [OpenClaw](https://github.com/openclaw/openclaw) — local-first agent gateway, memory engine, MCP/A2A, multi-agent routing.
- [OpenClaw Shared Memory plugin](https://github.com/dhruvja/openclaw-shared-memory) — memory_share / memory_recall tool design, explicit vs implicit sharing.
- [MemoryDB](https://github.com/iamfuntime/memorydb) — self-hosted memory layer, PostgreSQL + pgvector, hybrid search, auto-capture.
- [Agent KB](https://arxiv.org/html/2507.06229) — cross-framework shared knowledge / experience sharing.
- [Junto Memory](https://github.com/LiveViewTech/junto-memory) — MCP shared memory server, multi-agent coordination, task backlog.
- [Microsoft Agent Framework](https://github.com/microsoft/agent-framework) — agent orchestration, A2A, MCP, human-in-the-loop.
- [CrewAI](https://github.com/crewAIInc/crewAI) — multi-agent orchestration framework.
- [Hugging Face smolagents](https://github.com/huggingface/smolagents) — multi-agent orchestration, memory.
- [A2A Protocol](https://a2a-protocol.org/) — Agent2Agent protocol (v1.0).
- [MCP](https://modelcontextprotocol.io/) — Model Context Protocol.
