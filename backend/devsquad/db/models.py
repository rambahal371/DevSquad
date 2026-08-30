"""
SQLAlchemy models for DevSquad's core schema.

Tables: teams, users, runs, subtasks, agent_events, run_metrics,
code_chunks (pgvector), policy_decisions.
"""
import uuid
from datetime import datetime

from sqlalchemy import (
    Column, String, Integer, BigInteger, Text, ForeignKey, DateTime, JSON
)
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import declarative_base, relationship
from pgvector.sqlalchemy import Vector

Base = declarative_base()


def gen_uuid():
    return str(uuid.uuid4())


class Team(Base):
    __tablename__ = "teams"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    name = Column(String, nullable=False, unique=True)
    monthly_budget_cents = Column(BigInteger, nullable=False, default=0)

    users = relationship("User", back_populates="team")
    runs = relationship("Run", back_populates="team")


class User(Base):
    __tablename__ = "users"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    email = Column(String, nullable=False, unique=True)
    keycloak_sub = Column(String, nullable=True, unique=True)
    role = Column(String, nullable=False, default="developer")  # admin | approver | developer
    team_id = Column(UUID(as_uuid=False), ForeignKey("teams.id"), nullable=True)

    team = relationship("Team", back_populates="users")


class Task(Base):
    """
    A persistent, named project workspace under settings.OUTPUT_DIR
    (output/task_NNN_<slug>/). Multiple Runs can target the same Task —
    that's what makes follow-up prompts ("fix the bug in auth.py", "add JWT
    to this project") continue working on the same files instead of each
    prompt starting a fresh project.
    """
    __tablename__ = "tasks"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    slug = Column(String, nullable=False, unique=True)  # e.g. "task_001_fastapi_login" — matches the actual folder name
    name = Column(String, nullable=False)  # e.g. "fastapi_login" — human-readable, no numbering
    description = Column(Text, nullable=False)  # the original feature request that created this task
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    runs = relationship("Run", back_populates="task")


class Run(Base):
    __tablename__ = "runs"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    team_id = Column(UUID(as_uuid=False), ForeignKey("teams.id"), nullable=True)
    submitted_by = Column(UUID(as_uuid=False), ForeignKey("users.id"), nullable=True)
    task_id = Column(UUID(as_uuid=False), ForeignKey("tasks.id"), nullable=True)
    feature_request = Column(Text, nullable=False)
    repo_id = Column(String, nullable=True)  # which indexed codebase (code_chunks.repo_id) to use for RAG, if any
    status = Column(String, nullable=False, default="planning")
    # planning | in_progress | awaiting_approval | done | needs_human_review | rejected | failed_llm_error
    complexity = Column(String, nullable=True)  # simple | medium | complex — set by the Router at planning time
    pr_url = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    team = relationship("Team", back_populates="runs")
    task = relationship("Task", back_populates="runs")
    subtasks = relationship("Subtask", back_populates="run", cascade="all, delete-orphan")
    events = relationship("AgentEvent", back_populates="run", cascade="all, delete-orphan")
    metrics = relationship("RunMetric", back_populates="run", cascade="all, delete-orphan")


class Subtask(Base):
    __tablename__ = "subtasks"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    run_id = Column(UUID(as_uuid=False), ForeignKey("runs.id"), nullable=False)
    description = Column(Text, nullable=False)
    status = Column(String, nullable=False, default="pending")
    # pending | coding | reviewing | testing | passed | needs_human_review | failed
    attempt_count = Column(Integer, nullable=False, default=0)
    depends_on = Column(JSONB, nullable=False, default=list)
    # files this subtask is planned to create/modify (paths relative to the task
    # workspace) — assigned by the Router's file plan so subtasks never invent
    # their own overlapping filenames
    target_files = Column(JSONB, nullable=False, default=list)
    generated_filename = Column(String, nullable=True)
    generated_code = Column(Text, nullable=True)

    run = relationship("Run", back_populates="subtasks")


class AgentEvent(Base):
    """The audit trail: every agent input/output, review round, test round, policy decision."""
    __tablename__ = "agent_events"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    run_id = Column(UUID(as_uuid=False), ForeignKey("runs.id"), nullable=False)
    subtask_id = Column(UUID(as_uuid=False), ForeignKey("subtasks.id"), nullable=True)
    agent = Column(String, nullable=False)  # planner | coder | reviewer | tester | system
    event_type = Column(String, nullable=False)  # e.g. "plan_created", "code_generated", "review_result"
    payload = Column(JSONB, nullable=False, default=dict)
    created_at = Column(DateTime, default=datetime.utcnow)

    run = relationship("Run", back_populates="events")


class RunMetric(Base):
    """Latency and token-cost tracking per LLM call."""
    __tablename__ = "run_metrics"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    run_id = Column(UUID(as_uuid=False), ForeignKey("runs.id"), nullable=False)
    agent = Column(String, nullable=False)
    step = Column(String, nullable=False)
    duration_ms = Column(Integer, nullable=False)
    tokens_used = Column(Integer, nullable=True)
    estimated_cost_cents = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    run = relationship("Run", back_populates="metrics")


class CodeChunk(Base):
    """AST-chunked source code with embeddings, for RAG over an existing codebase."""
    __tablename__ = "code_chunks"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    repo_id = Column(String, nullable=False)
    file_path = Column(String, nullable=False)
    symbol_name = Column(String, nullable=True)
    chunk_type = Column(String, nullable=False)  # function | class | module
    content = Column(Text, nullable=False)
    embedding = Column(Vector(1024), nullable=True)


class PolicyDecision(Base):
    __tablename__ = "policy_decisions"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    run_id = Column(UUID(as_uuid=False), ForeignKey("runs.id"), nullable=True)
    policy_name = Column(String, nullable=False)
    decision = Column(String, nullable=False)  # allow | deny
    reason = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
