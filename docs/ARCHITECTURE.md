# AIVORA — Technical Architecture

This document captures the technical architecture of AIVORA, the local-first AI agent collaboration platform.

## 1. Product architecture

AIVORA is a modular application with six major subsystems that initially run as one backend application:

```
AIVORA
├── Agent Dashboard        (monitoring and control)
├── Communication Hub      (agent conversations)
├── Central Memory         (shared knowledge)
├── Task Orchestrator      (delegation and execution)
├── Permission Engine      (autonomous-action control)
└── Integration Layer      (MCP · A2A · REST API · WebSocket/SSE · agent adapters)
```

Persistent storage: PostgreSQL (+ pgvector for semantic search) in the canonical deployment; SQLite in the MVP dev path.

## 2. Technology stack

| Layer | Technology | Reason |
|---|---|---|
| Frontend | Next.js + TypeScript (dashboard uses vanilla SPA for MVP) | Modern interactive dashboard |
| UI | Tailwind CSS + shadcn/ui | Professional interface |
| Backend | Python + FastAPI | Agent orchestration and APIs |
| Database | PostgreSQL (MVP uses SQLite) | Persistent central storage |
| Vector search | pgvector (MVP uses in-Python cosine) | Semantic memory retrieval |
| Local AI | Ollama | Run local models |
| Embeddings | Qwen3-Embedding or compatible | Convert knowledge to vectors |
| Agent integration | MCP | Expose memory/tools to agents |
| Agent communication | A2A-compatible adapter | Standardized cross-agent task exchange |
| Live updates | WebSocket / SSE | Live task and agent activity |
| Packaging | Docker Compose | Reproducible local deployment |

Protocol decision:
- **MCP** is the agent-to-tool/context interface.
- **A2A** is the agent-to-agent collaboration interface.

We deliberately do not use Redis for the MVP: PostgreSQL/SQLite handle the task queue, message history and persistent state initially.

## 3. Backend architecture

Eight backend modules, all running inside one FastAPI application initially:

1. **Agent Registry** — registers agents, capabilities, connection types, availability.
2. **Agent Gateway** — communicates with different agent systems through adapters (MCP, A2A, HTTP, local process).
3. **Communication Engine** — messages, routing, delivery, replies, conversation history.
4. **Memory Engine** — stores knowledge, retrieves context, detects duplicates, manages updates.
5. **Task Orchestrator** — creates tasks, selects agents, tracks execution, manages dependencies.
6. **Model Router** — routes inference to Ollama or configured cloud providers.
7. **Permission Engine** — enforces approval requirements, tool access, execution restrictions.
8. **Event Engine** — tracks agent activity, sends real-time dashboard updates.

## 4. Central shared memory

The most important component. We do not simply store every conversation in a vector database — that creates noisy, duplicated, contradictory memories. Instead, AIVORA uses a structured memory system.

Memory types: Global (preferences/instructions), Project (decisions/code/architecture), Conversation (messages/summaries), Knowledge (docs/discoveries/solutions).

Each memory carries: project scope, type, subject, content, source, confidence, visibility, tags, timestamps, provenance, supersedes chain, embedding.

### Write workflow

1. Agent sends a memory candidate.
2. AIVORA validates source and project.
3. Duplicate detection checks existing memories (cosine similarity ≥ threshold).
4. Memory is saved with provenance and timestamps.
5. Sensitive or conflicting information is flagged for review.

### Retrieve workflow

1. Agent asks a question.
2. AIVORA identifies the project and access scope.
3. Searches relevant keywords + vector embeddings.
4. Ranks by relevance, recency, confidence.
5. Returns a compact context package with source references.

Agents receive only the memories needed for their task — not unrestricted access to everything.

### Access control

An agent must not be able to retrieve information from an unauthorized project simply by guessing its ID. Every memory search is scoped to the project and filtered by the agent's `project_ids`. Private memories are additionally restricted to their source agent.

## 5. Agent communication and integration

Every connected agent implements the same adapter interface:

```python
class AgentAdapter:
    async def connect(self): ...
    async def get_capabilities(self): ...
    async def send_message(self, message): ...
    async def get_status(self): ...
    async def disconnect(self): ...
```

Adapters translate AIVORA instructions into the format expected by each agent (OpenCode via MCP/supported API, Claude Code via MCP server, Cursor via MCP server, Ollama via native local model API, custom agents via REST, future A2A via adapter).

Important distinction: connecting an AI model is not the same as connecting an AI coding agent. Ollama can generate a response but does not automatically have file access / coding capabilities. The adapter exposes this difference via capabilities.

## 6. Agent control — manual and autonomous

Three execution levels:

- **Level 1 — Manual**: you create and assign tasks; agents communicate and exchange findings; you approve every execution action.
- **Level 2 — Supervised**: you give one high-level instruction; agents select other agents and divide the work; you approve sensitive operations and major decisions.
- **Level 3 — Autonomous (restricted initially)**: agents delegate tasks independently; agents can execute previously approved operations; you can pause, cancel or intervene.

Safety rules enforced:
- No unrestricted terminal access.
- No unrestricted file deletion or modification.
- No automatic Git push or production deployment.
- Agents cannot change their own permissions.
- Task execution must have timeouts, retry limits, cancellation.
- Every action recorded in an audit log.
- For coding agents, use isolated project worktrees or sandboxed directories.

## 7. Dashboard

Professional desktop-first dashboard with sections: Overview, Agents, Communication, Tasks, Memory, Projects, Approvals, Settings.

The most important screen is the Agent Monitor — connected agents, running tasks, recent activity.

## 8. API architecture

Stable internal API under `/api/v1`:

| Endpoint | Function |
|---|---|
| POST /api/agents | Register agent |
| GET /api/agents | List agents |
| POST /api/messages | Send agent message |
| GET /api/conversations | Retrieve conversations |
| POST /api/memories | Save memory |
| POST /api/memories/search | Search memory |
| POST /api/tasks | Create task |
| GET /api/tasks/{id} | Task status |
| POST /api/tasks/{id}/approve | Approve task |
| POST /api/tasks/{id}/cancel | Cancel task |
| GET /api/events | Live event stream (SSE) |

Additional endpoints: `/mcp` (AIVORA MCP integration), `/a2a` (A2A-compatible), `/ws` (live dashboard communication).

API uses versioning (`/api/v1`) from the beginning.

## 9. Local installation and deployment

Local-first: bind to localhost only. No public tunnel, external access or automatic cloud sync in the first version.

Development: SQLite file + FastAPI + static frontend; Docker Compose for PostgreSQL + pgvector + backend for canonical local deployment.

## 10. Source-code structure

```
AIVORA/
├── frontend/          # static dashboard (vanilla SPA)
├── backend/
│   ├── app/
│   │   ├── main.py
│   │   ├── config.py
│   │   ├── db.py
│   │   ├── models.py
│   │   ├── schemas.py
│   │   ├── events.py
│   │   ├── agents/ (base, registry, adapters)
│   │   ├── memory/ (engine, retrieval, embeddings)
│   │   ├── communication/ (hub)
│   │   ├── orchestrator/ (tasks)
│   │   ├── permissions/ (engine)
│   │   └── api/ (v1, a2a, mcp)
│   ├── tests/
│   ├── requirements.txt
│   └── Dockerfile
├── integrations/
├── database/migrations/
├── config/
├── scripts/
├── docker-compose.yml
├── .env.example
├── README.md
└── docs/
```

## 11. MVP acceptance criteria

Register three agents (all appear in dashboard), save/search memory, send message, delegate task, request/reject approval, disconnect agent, restart persistence, autonomous mode, unauthorized-project retrieval blocked.

## 12. Deliberately postponed

- Full A2A implementation (build internal messaging first; A2A via adapter later).
- Automatic memory extraction (agents explicitly submit memory candidates first).
- Full ChatGPT integration (generic HTTP/MCP integration layer first; local-only connectivity not assumed).
- Redis (introduce when enough concurrent agents justify it).
- Automatic memory extraction via LLM.
- Per-agent desktop app (web dashboard first).
