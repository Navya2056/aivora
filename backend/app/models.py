"""SQLAlchemy ORM models for AIVORA."""

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    JSON,
    String,
    Text,
)

from app.db import Base


def _uuid() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return datetime.utcnow()


class Agent(Base):
    __tablename__ = "agents"

    id = Column(String(36), primary_key=True, default=_uuid)
    name = Column(String(80), primary_key=False, nullable=False, unique=True)
    agent_type = Column(String(40), nullable=False, default="custom")
    capabilities = Column(JSON, nullable=False, default=list)
    status = Column(String(20), nullable=False, default="offline")
    project_ids = Column(JSON, nullable=False, default=list)
    created_at = Column(DateTime, nullable=False, default=_now)
    last_seen_at = Column(DateTime, nullable=True)
    token_hash = Column(String(64), nullable=True, unique=True, index=True)
    execution_level = Column(String(20), nullable=False, default="supervised")
    revoked = Column(Boolean, nullable=False, default=False)


class Memory(Base):
    __tablename__ = "memories"

    id = Column(String(36), primary_key=True, default=_uuid)
    project_id = Column(String(120), nullable=False, index=True)
    memory_type = Column(String(40), nullable=False, default="knowledge")
    subject = Column(String(255), nullable=False, default="")
    content = Column(Text, nullable=False)
    source = Column(String(120), nullable=False, default="agent")
    confidence = Column(Float, nullable=False, default=0.9)
    visibility = Column(String(20), nullable=False, default="shared")
    tags = Column(JSON, nullable=False, default=list)
    created_at = Column(DateTime, nullable=False, default=_now)
    updated_at = Column(DateTime, nullable=False, default=_now)
    embedding = Column(JSON, nullable=True)
    supersedes_id = Column(String(36), nullable=True)
    superseded_by = Column(String(36), nullable=True)

    def to_dict(self):
        return {
            "id": self.id,
            "project_id": self.project_id,
            "memory_type": self.memory_type,
            "subject": self.subject,
            "content": self.content,
            "source": self.source,
            "confidence": self.confidence,
            "visibility": self.visibility,
            "tags": self.tags or [],
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
            "supersedes_id": self.supersedes_id,
        }


class Conversation(Base):
    __tablename__ = "conversations"

    id = Column(String(36), primary_key=True, default=_uuid)
    agent_a_id = Column(String(120), nullable=False)
    agent_b_id = Column(String(120), nullable=False)
    created_at = Column(DateTime, nullable=False, default=_now)
    updated_at = Column(DateTime, nullable=False, default=_now)


class Message(Base):
    __tablename__ = "messages"

    id = Column(String(36), primary_key=True, default=_uuid)
    conversation_id = Column(String(36), ForeignKey("conversations.id"), nullable=False, index=True)
    sender_id = Column(String(120), nullable=False)
    role = Column(String(20), nullable=False, default="agent")
    content = Column(Text, nullable=False)
    task_id = Column(String(120), nullable=True)
    created_at = Column(DateTime, nullable=False, default=_now)


class Task(Base):
    __tablename__ = "tasks"

    id = Column(String(36), primary_key=True, default=_uuid)
    title = Column(String(255), nullable=False)
    description = Column(Text, nullable=False, default="")
    project_id = Column(String(120), nullable=False, index=True)
    creator_id = Column(String(120), nullable=False)
    assignee_id = Column(String(120), nullable=False)
    status = Column(String(20), nullable=False, default="pending")
    execution_mode = Column(String(20), nullable=False, default="supervised")
    approval_state = Column(String(20), nullable=False, default="pending_approval")
    result_summary = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=_now)
    updated_at = Column(DateTime, nullable=False, default=_now)
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)


class Approval(Base):
    __tablename__ = "approvals"

    id = Column(String(36), primary_key=True, default=_uuid)
    task_id = Column(String(36), ForeignKey("tasks.id"), nullable=False, index=True)
    action = Column(String(255), nullable=False)
    status = Column(String(20), nullable=False, default="pending")
    payload = Column(JSON, nullable=False, default=dict)
    decision_comment = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=_now)
    decided_at = Column(DateTime, nullable=True)
    decided_by = Column(String(120), nullable=True)


class Permission(Base):
    __tablename__ = "permissions"

    id = Column(String(36), primary_key=True, default=_uuid)
    agent_id = Column(String(120), nullable=False, index=True)
    action = Column(String(120), nullable=False, index=True)
    resource = Column(String(255), nullable=False, default="*")
    decision = Column(String(20), nullable=False, default="allow")
    created_at = Column(DateTime, nullable=False, default=_now)


class Event(Base):
    __tablename__ = "events"

    id = Column(String(36), primary_key=True, default=_uuid)
    ts = Column(DateTime, nullable=False, default=_now)
    agent_id = Column(String(120), nullable=True)
    kind = Column(String(80), nullable=False)
    message = Column(Text, nullable=False, default="")
    task_id = Column(String(120), nullable=True)


class Project(Base):
    __tablename__ = "projects"

    id = Column(String(120), primary_key=True)
    name = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=_now)
    # Hand-off settings
    repo_path = Column(Text, nullable=True)  # local git repo the agents work on
    rules = Column(JSON, nullable=False, default=list)  # standing rules every stand-in must obey
    standin_agent_id = Column(String(120), nullable=True)  # who takes over (e.g. "opencode")
    standin_model = Column(String(120), nullable=True)  # model for the stand-in, empty = its default


class Handoff(Base):
    """The lead agent's live brief: what it is doing, so a stand-in can continue."""

    __tablename__ = "handoffs"

    id = Column(String(36), primary_key=True, default=_uuid)
    project_id = Column(String(120), nullable=False, index=True)
    author_id = Column(String(120), nullable=False)
    goal = Column(Text, nullable=False)
    context = Column(Text, nullable=False, default="")
    steps = Column(JSON, nullable=False, default=list)  # [{"text", "status": todo|doing|done|blocked, "note", "by"}]
    rules = Column(JSON, nullable=False, default=list)  # extra rules for this hand-off
    allowed_paths = Column(JSON, nullable=False, default=list)  # glob-ish prefixes; empty = whole repo
    checks = Column(JSON, nullable=False, default=list)  # shell commands that must pass
    status = Column(String(20), nullable=False, default="open")  # open | dispatched | closed
    created_at = Column(DateTime, nullable=False, default=_now)
    updated_at = Column(DateTime, nullable=False, default=_now)


class Run(Base):
    """One stand-in session working on a hand-off in its own git worktree."""

    __tablename__ = "runs"

    id = Column(String(36), primary_key=True, default=_uuid)
    handoff_id = Column(String(36), ForeignKey("handoffs.id"), nullable=False, index=True)
    project_id = Column(String(120), nullable=False, index=True)
    agent_id = Column(String(120), nullable=False)
    trigger = Column(String(40), nullable=False, default="manual")  # manual | rate_limit | ...
    status = Column(String(20), nullable=False, default="queued")  # queued|running|finished|failed|cancelled|timeout
    base_commit = Column(String(64), nullable=True)
    branch = Column(String(255), nullable=True)
    worktree_path = Column(Text, nullable=True)
    result_commit = Column(String(64), nullable=True)
    exit_code = Column(Float, nullable=True)
    agent_summary = Column(Text, nullable=True)  # what the agent said it did (unverified)
    checks_result = Column(JSON, nullable=False, default=list)
    violations = Column(JSON, nullable=False, default=list)  # files changed outside allowed_paths
    log_path = Column(Text, nullable=True)
    pid = Column(Float, nullable=True)
    model_used = Column(String(120), nullable=True)  # the model in the fallback chain that actually ran
    models_tried = Column(JSON, nullable=True)
    seen_by_lead = Column(Boolean, nullable=False, default=False)
    merged = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, nullable=False, default=_now)
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)


class Change(Base):
    """Ledger row: one file changed by one agent in one commit. Computed by AIVORA from git."""

    __tablename__ = "changes"

    id = Column(String(36), primary_key=True, default=_uuid)
    project_id = Column(String(120), nullable=False, index=True)
    agent_id = Column(String(120), nullable=False, index=True)
    run_id = Column(String(36), nullable=True, index=True)
    handoff_id = Column(String(36), nullable=True, index=True)
    commit = Column(String(64), nullable=False)
    branch = Column(String(255), nullable=True)
    path = Column(Text, nullable=False)
    change_type = Column(String(12), nullable=False)  # added | modified | deleted | renamed
    lines_added = Column(Float, nullable=False, default=0)
    lines_removed = Column(Float, nullable=False, default=0)
    outside_scope = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, nullable=False, default=_now)


class Notification(Base):
    """One sensed desktop notification and the intent the local model made of it.

    The text is untrusted third-party content. Actions are only ever proposed here;
    a Task (with an Approval) is created separately, never an external side effect.
    """

    __tablename__ = "notifications"

    id = Column(String(36), primary_key=True, default=_uuid)
    source_id = Column(String(120), nullable=False, unique=True, index=True)
    observed_at = Column(DateTime, nullable=False, default=_now)
    created_at = Column(DateTime, nullable=True)
    app = Column(Text, nullable=True)
    app_name = Column(Text, nullable=True)
    text = Column(JSON, nullable=False, default=list)
    category = Column(String(20), nullable=False, default="unknown")
    urgency = Column(String(10), nullable=False, default="none")
    summary = Column(Text, nullable=False, default="")
    entities = Column(JSON, nullable=False, default=list)
    suggested_actions = Column(JSON, nullable=False, default=list)
    model = Column(String(120), nullable=True)
    task_id = Column(String(36), nullable=True, index=True)


class DesktopApp(Base):
    """A launchable application discovered from the local machine.

    The catalog is rebuilt from the OS on every sync, so apps installed in the
    future appear without any code change. Nothing here is a hardcoded app list.
    """

    __tablename__ = "desktop_apps"

    id = Column(String(36), primary_key=True, default=_uuid)
    key = Column(String(500), nullable=False, unique=True, index=True)
    name = Column(String(255), nullable=False)
    publisher = Column(String(255), nullable=True)
    launch_target = Column(Text, nullable=True)
    arguments = Column(Text, nullable=True)
    icon = Column(Text, nullable=True)
    source = Column(String(40), nullable=False, default="registry")
    active = Column(Boolean, nullable=False, default=True)
    last_seen = Column(DateTime, nullable=False, default=_now)
    created_at = Column(DateTime, nullable=False, default=_now)


class TaskStep(Base):
    """One recorded step of an approved task's execution (thought, tool call or result)."""

    __tablename__ = "task_steps"

    id = Column(String(36), primary_key=True, default=_uuid)
    task_id = Column(String(36), nullable=False, index=True)
    step_index = Column(Integer, nullable=False)
    kind = Column(String(20), nullable=False)  # thought | tool | result | error | final
    tool = Column(String(80), nullable=True)
    args = Column(JSON, nullable=True)
    result = Column(JSON, nullable=True)
    note = Column(Text, nullable=False, default="")
    created_at = Column(DateTime, nullable=False, default=_now)
