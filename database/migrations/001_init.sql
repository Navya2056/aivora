-- AIVORA initial schema (PostgreSQL + pgvector)
-- NOTE: MVP development uses SQLite via SQLAlchemy; this migration targets the
-- canonical local deployment (docker-compose) with PostgreSQL + pgvector.

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE agents (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name VARCHAR(80) UNIQUE NOT NULL,
    agent_type VARCHAR(40) NOT NULL DEFAULT 'custom',
    capabilities JSONB NOT NULL DEFAULT '[]',
    status VARCHAR(20) NOT NULL DEFAULT 'offline',
    project_ids JSONB NOT NULL DEFAULT '[]',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at TIMESTAMPTZ
);

CREATE TABLE memories (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id VARCHAR(120) NOT NULL,
    memory_type VARCHAR(40) NOT NULL DEFAULT 'knowledge',
    subject VARCHAR(255) NOT NULL DEFAULT '',
    content TEXT NOT NULL,
    source VARCHAR(120) NOT NULL DEFAULT 'agent',
    confidence FLOAT NOT NULL DEFAULT 0.9,
    visibility VARCHAR(20) NOT NULL DEFAULT 'shared',
    tags JSONB NOT NULL DEFAULT '[]',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    embedding vector(384),
    supersedes_id UUID,
    superseded_by UUID
);

CREATE INDEX idx_memories_project ON memories (project_id);
CREATE INDEX idx_memories_type ON memories (memory_type);

CREATE TABLE conversations (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    agent_a_id VARCHAR(120) NOT NULL,
    agent_b_id VARCHAR(120) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE messages (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    conversation_id UUID NOT NULL REFERENCES conversations(id),
    sender_id VARCHAR(120) NOT NULL,
    role VARCHAR(20) NOT NULL DEFAULT 'agent',
    content TEXT NOT NULL,
    task_id VARCHAR(120),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE tasks (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    title VARCHAR(255) NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    project_id VARCHAR(120) NOT NULL,
    creator_id VARCHAR(120) NOT NULL,
    assignee_id VARCHAR(120) NOT NULL,
    status VARCHAR(20) NOT NULL DEFAULT 'pending',
    execution_mode VARCHAR(20) NOT NULL DEFAULT 'supervised',
    approval_state VARCHAR(20) NOT NULL DEFAULT 'pending_approval',
    result_summary TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ
);

CREATE TABLE approvals (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    task_id UUID NOT NULL REFERENCES tasks(id),
    action VARCHAR(255) NOT NULL,
    status VARCHAR(20) NOT NULL DEFAULT 'pending',
    payload JSONB NOT NULL DEFAULT '{}',
    decision_comment TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    decided_at TIMESTAMPTZ,
    decided_by VARCHAR(120)
);

CREATE TABLE permissions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    agent_id VARCHAR(120) NOT NULL,
    action VARCHAR(120) NOT NULL,
    resource VARCHAR(255) NOT NULL DEFAULT '*',
    decision VARCHAR(20) NOT NULL DEFAULT 'allow',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE events (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    ts TIMESTAMPTZ NOT NULL DEFAULT now(),
    agent_id VARCHAR(120),
    kind VARCHAR(80) NOT NULL,
    message TEXT NOT NULL DEFAULT '',
    task_id VARCHAR(120)
);

CREATE TABLE projects (
    id VARCHAR(120) PRIMARY KEY,
    name VARCHAR(255) NOT NULL,
    description TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
