"""Pydantic request/response schemas for the FastAPI layer."""
from pydantic import BaseModel


class CreateTaskRequest(BaseModel):
    feature_request: str
    team_id: str | None = None
    repo_id: str | None = None  # set this to use RAG context from a repo indexed via scripts/index_repo.py
    project_id: str | None = None
    # explicitly target an existing persistent project workspace (see
    # orchestrator/task_manager.py — internally this is the Task model;
    # called "project" in the API to avoid confusion with /tasks, which has
    # always meant "Run" here). If omitted, an LLM call decides whether this
    # continues an existing project or starts a new one.


class CreateTaskResponse(BaseModel):
    run_id: str


class ApproveRequest(BaseModel):
    # per-file review: paths the user REJECTED — they are reverted to the
    # approved (main) state before the candidate branch is merged, so only
    # the accepted files land. Omit / empty list = accept everything.
    rejected_files: list[str] = []


class ApprovalResponse(BaseModel):
    run_id: str
    status: str
    branch: str | None = None
    commit_sha: str | None = None
    git_error: str | None = None


class ResumeGuidanceRequest(BaseModel):
    retry: bool
    guidance: str | None = None


class RunFileRequest(BaseModel):
    filename: str
    stdin: str | None = None
    probe: bool = False  # short timeout — lets input() programs print their prompt quickly


class RunFileResponse(BaseModel):
    filename: str
    command: str
    success: bool
    exit_code: int | None
    stdout: str
    stderr: str
    timed_out: bool
    mode: str
