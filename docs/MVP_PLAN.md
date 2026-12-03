# AIVORA — MVP Development Plan

## Phase 1 — Core foundation (2–3 days) ✅ DONE in this MVP

- Project structure created (backend + frontend + database + docs).
- FastAPI + SQLite set up (PostgreSQL + pgvector via Docker Compose for canonical deployment).
- Agent and project registries.
- Basic dashboard (vanilla SPA with sections).
- Health monitoring.

Deliverable: running local AIVORA application.

## Phase 2 — Central memory (3–4 days) ✅ DONE in this MVP

- Memory storage implemented (structured memories with provenance).
- Embedding provider (Ollama with deterministic hash fallback).
- Semantic retrieval (hybrid scoring: cosine + keyword overlap + confidence + recency).
- Duplicate detection (cosine ≥ 0.85).
- Memory explorer (dashboard + API).

Deliverable: multiple agents access the same knowledge.

## Phase 3 — Agent connections (4–5 days) — partial

- Adapter interface implemented (OpenCode, Claude Code, Ollama, REST).
- MCP server exposed (FastMCP tools: memory_write, memory_search, task_create, task_status, agent_status).
- Real OpenCode / Claude Code / Ollama adapters are stubbed; wire them to live runtimes next.

Deliverable: multiple real agents connected to AIVORA.

## Phase 4 — Communication (3–4 days) ✅ DONE in this MVP

- Agent messaging, routing, conversation history, live activity updates (SSE).

Deliverable: agents exchange information.

## Phase 5 — Task orchestration (4–5 days) ✅ DONE in this MVP

- Task creation, agent selection, delegation, approval workflow, retry/cancellation, completion.

Deliverable: agents collaborate on real tasks.

## Phase 6 — Autonomous operations (3–5 days) ✅ DONE in this MVP (basic)

- Supervised autonomous execution.
- Agent-to-agent delegation (via task assignment).
- Permission policies (manual/supervised/autonomous levels).
- Audit logs (events persisted).

Deliverable: controlled autonomous collaboration.

## Phase 7 — Polish and testing (3–4 days) ✅ DONE in this MVP

- Dashboard improvements.
- Integration testing (10 acceptance tests — all passing).
- Recovery testing (persistence).
- Documentation (README, ARCHITECTURE, MVP_PLAN).
- Local installation package (Docker Compose).

Deliverable: usable AIVORA MVP.

## Estimated total

22–30 days (planning estimate for one developer). This MVP covers Phases 1–2, 4–7 and partial Phase 3.

## First development milestone

OpenCode + Ollama, local web dashboard, completely new repository.

## References (open-source building blocks we took inspiration from)

- OpenClaw (local-first gateway, memory engine, MCP/A2A, multi-agent routing)
- OpenClaw Shared Memory plugin (memory_share / memory_recall tool design)
- MemoryDB (self-hosted memory layer, PG+pgvector, hybrid search)
- Agent KB (cross-framework shared knowledge)
- Junto Memory (MCP shared memory server, multi-agent coordination)
- Microsoft Agent Framework (orchestration, A2A, MCP, human-in-the-loop)
- CrewAI (multi-agent orchestration)
- Hugging Face smolagents (multi-agent, memory)
- A2A Protocol (v1.0)
- MCP (Model Context Protocol)
