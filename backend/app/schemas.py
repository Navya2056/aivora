"""Pydantic schemas for the AIVORA API."""

from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field


class TaskStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ApprovalState(str, Enum):
    PENDING_APPROVAL = "pending_approval"
    APPROVED = "approved"
    REJECTED = "rejected"
    NOT_REQUIRED = "not_required"


class ExecutionMode(str, Enum):
    MANUAL = "manual"
    SUPERVISED = "supervised"
    AUTONOMOUS = "autonomous"


class MemoryType(str, Enum):
    GLOBAL = "global"
    PROJECT = "project"
    CONVERSATION = "conversation"
    KNOWLEDGE = "knowledge"


class Visibility(str, Enum):
    SHARED = "shared"
    PRIVATE = "private"


class AgentCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=80, pattern=r"^[A-Za-z0-9._-]+$")
    agent_type: str = Field(default="custom", max_length=40)
    capabilities: List[str] = Field(default_factory=list)
    project_ids: List[str] = Field(default_factory=list)
    execution_level: str = Field(default="supervised")


class AgentUpdate(BaseModel):
    status: Optional[str] = None
    project_ids: Optional[List[str]] = None
    execution_level: Optional[str] = None


class AgentOut(AgentCreate):
    id: str
    status: str
    revoked: bool = False
    created_at: datetime
    last_seen_at: Optional[datetime] = None


class AgentWithToken(AgentOut):
    token: Optional[str] = None  # shown once, at registration / rotation


class MemoryCreate(BaseModel):
    project_id: str = Field(..., max_length=120)
    memory_type: str = Field(default="knowledge", max_length=40)
    subject: str = Field(default="", max_length=255)
    content: str = Field(..., min_length=1)
    source: str = Field(default="agent", max_length=120)
    confidence: float = Field(default=0.9, ge=0.0, le=1.0)
    visibility: str = Field(default="shared", max_length=20)
    tags: List[str] = Field(default_factory=list)
    supersedes_id: Optional[str] = None


class MemoryOut(BaseModel):
    id: str
    project_id: str
    memory_type: str
    subject: str
    content: str
    source: str
    confidence: float
    visibility: str
    tags: List[str]
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    supersedes_id: Optional[str] = None


class MemoryHit(BaseModel):
    memory: MemoryOut
    score: float


class MemorySearchRequest(BaseModel):
    project_id: str = Field(..., max_length=120)
    query: str = Field(..., min_length=1)
    agent_id: Optional[str] = Field(default=None, max_length=120)  # ignored: identity comes from the token
    top_k: int = Field(default=5, ge=1, le=50)


class ContextPackage(BaseModel):
    query: str
    project_id: str
    memories: List[MemoryHit] = Field(default_factory=list)
    sources: List[str] = Field(default_factory=list)
    strategy: str = "hybrid"


class MessageCreate(BaseModel):
    sender_id: Optional[str] = Field(default=None, max_length=120)  # ignored unless the owner sends
    recipient_id: str = Field(..., max_length=120)
    content: str = Field(..., min_length=1)
    task_id: Optional[str] = Field(default=None, max_length=120)


class ConversationOut(BaseModel):
    id: str
    agent_a_id: str
    agent_b_id: str
    last_message_at: Optional[datetime] = None
    last_message: Optional[str] = None


class TaskCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=255)
    description: str = Field(default="", max_length=4000)
    project_id: str = Field(..., max_length=120)
    creator_id: Optional[str] = Field(default=None, max_length=120)  # ignored: set from the token
    assignee_id: str = Field(..., max_length=120)
    execution_mode: ExecutionMode = ExecutionMode.SUPERVISED


class TaskOut(TaskCreate):
    id: str
    creator_id: str
    status: TaskStatus
    approval_state: ApprovalState
    result_summary: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)


class TaskActionRequest(BaseModel):
    approver_id: str = Field(..., min_length=1)
    agent_id: Optional[str] = None
    summary: Optional[str] = None


class ProjectCreate(BaseModel):
    id: str = Field(..., min_length=1, max_length=120, pattern=r"^[A-Za-z0-9._-]+$")
    name: str = Field(..., min_length=1, max_length=255)
    description: Optional[str] = None
    repo_path: Optional[str] = None
    rules: List[str] = Field(default_factory=list)
    standin_agent_id: Optional[str] = None
    standin_model: Optional[str] = None


class ProjectOut(ProjectCreate):
    created_at: Optional[datetime] = None


class HandoffStep(BaseModel):
    text: str = Field(..., min_length=1, max_length=2000)
    status: str = Field(default="todo", pattern=r"^(todo|doing|done|blocked)$")
    note: Optional[str] = Field(default=None, max_length=4000)
    by: Optional[str] = None


class HandoffUpsert(BaseModel):
    project_id: str
    goal: str = Field(..., min_length=1, max_length=4000)
    context: str = Field(default="", max_length=20000)
    steps: List[HandoffStep] = Field(default_factory=list)
    rules: List[str] = Field(default_factory=list)
    allowed_paths: List[str] = Field(default_factory=list)
    checks: List[str] = Field(default_factory=list)


class StepUpdate(BaseModel):
    index: int = Field(..., ge=0)
    status: str = Field(..., pattern=r"^(todo|doing|done|blocked)$")
    note: Optional[str] = Field(default=None, max_length=4000)


class DispatchRequest(BaseModel):
    project_id: Optional[str] = None
    repo_path: Optional[str] = None  # alternative to project_id: resolve the project from a folder
    trigger: str = Field(default="manual", max_length=40)
    recent_hours: float = Field(default=0, ge=0, le=72)  # >0: if repo_path isn't a project, use the latest open brief
    auto_register: bool = False  # register repo_path as a project if it isn't one yet
    create_repo: bool = False  # no repo found: create one in the session's work folder (with guards)
    session: Optional[Dict[str, Any]] = None  # transcript summary: build the brief from it (no Claude tokens)
    agent_id: Optional[str] = None
    model: Optional[str] = None


class EventOut(BaseModel):
    id: str
    ts: datetime
    agent_id: Optional[str] = None
    kind: str
    message: str
    task_id: Optional[str] = None


class NotificationIngestRequest(BaseModel):
    path: Optional[str] = Field(default=None, max_length=1000)  # empty -> configured inbox
    project_id: str = Field(default="companion", max_length=120)
    assignee_id: str = Field(default="companion", max_length=120)
    create_tasks: bool = True
    model: Optional[str] = Field(default=None, max_length=120)


class NotificationOut(BaseModel):
    id: str
    source_id: str
    observed_at: datetime
    app_name: Optional[str] = None
    text: List[str]
    category: str
    urgency: str
    summary: str
    entities: List[str]
    suggested_actions: List[Dict[str, Any]]
    task_id: Optional[str] = None

    model_config = ConfigDict(from_attributes=True)


class DesktopAppOut(BaseModel):
    id: str
    key: str
    name: str
    publisher: Optional[str] = None
    launch_target: Optional[str] = None
    source: str
    active: bool
    last_seen: datetime

    model_config = ConfigDict(from_attributes=True)


class TaskStepOut(BaseModel):
    id: str
    task_id: str
    step_index: int
    kind: str
    tool: Optional[str] = None
    args: Optional[Dict[str, Any]] = None
    result: Optional[Dict[str, Any]] = None
    note: str
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ApprovalOut(BaseModel):
    id: str
    task_id: str
    action: str
    status: str
    payload: Dict[str, Any]
    decision_comment: Optional[str] = None
    decided_at: Optional[datetime] = None
    decided_by: Optional[str] = None

    model_config = ConfigDict(from_attributes=True)
