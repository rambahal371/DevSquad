"""
FastAPI layer over the DevSquad orchestrator.

Auth note: this ships with a single shared bearer token (settings.API_KEY)
as a placeholder. Swap `verify_token` below for real Keycloak JWT
validation + role checks once that's set up (see docs/keycloak_todo.md).

Concurrency note: POST /tasks runs the pipeline via FastAPI BackgroundTasks
by default (settings.TASK_QUEUE="background") — fine for local testing, but
it blocks/queues in-process under real concurrent load. Set
TASK_QUEUE=celery (and run a worker: `celery -A devsquad.celery_app worker`)
for real out-of-process execution — see devsquad/celery_app.py.
"""
import asyncio
import json
import logging
import os
from datetime import datetime

from fastapi import FastAPI, Depends, HTTPException, BackgroundTasks, Header
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse, StreamingResponse
from sqlalchemy.orm import Session

from devsquad.config import settings
from devsquad.db.database import get_db
from devsquad.db.models import Run, Subtask, AgentEvent, Task
from devsquad.orchestrator.graph import run_full_pipeline, execute_pipeline, resume_subtask_with_guidance, _list_task_files
from devsquad.orchestrator import task_manager
from devsquad.orchestrator.change_summary import build_change_summary
from devsquad.libs.git_integration import git_ops
from devsquad.api.schemas import (
    CreateTaskRequest, CreateTaskResponse, ApproveRequest, ApprovalResponse, ResumeGuidanceRequest,
    RunFileRequest, RunFileResponse,
)
from devsquad.libs.sandbox.executor import run_in_workspace

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("devsquad.api")

app = FastAPI(title="DevSquad API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # tighten this to your real frontend origin before deploying anywhere real
    allow_methods=["*"],
    allow_headers=["*"],
)


def verify_token(authorization: str = Header(None)):
    if authorization != f"Bearer {settings.API_KEY}":
        raise HTTPException(status_code=401, detail="Invalid or missing token")
    return True


@app.post("/tasks", response_model=CreateTaskResponse)
def create_task(
    body: CreateTaskRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    _auth: bool = Depends(verify_token),
):
    run = Run(feature_request=body.feature_request, team_id=body.team_id,
              repo_id=body.repo_id, task_id=body.project_id, status="planning")
    db.add(run)
    db.commit()
    db.refresh(run)

    if settings.TASK_QUEUE == "celery":
        from devsquad.celery_app import run_pipeline_task
        run_pipeline_task.delay(run.id)
    else:
        background_tasks.add_task(execute_pipeline, run.id)
    return CreateTaskResponse(run_id=run.id)


@app.get("/tasks")
def list_tasks(db: Session = Depends(get_db), _auth: bool = Depends(verify_token)):
    runs = db.query(Run).order_by(Run.created_at.desc()).all()
    return [
        {"id": r.id, "feature_request": r.feature_request, "status": r.status,
         "project_id": r.task_id, "project_slug": r.task.slug if r.task else None,
         "created_at": r.created_at.isoformat() if r.created_at else None}
        for r in runs
    ]


@app.get("/projects")
def list_projects(db: Session = Depends(get_db), _auth: bool = Depends(verify_token)):
    """
    Persistent project workspaces (internally the Task model — see
    orchestrator/task_manager.py; called "project" here to avoid confusion
    with /tasks, which has always meant "Run"). Each corresponds to a real
    directory under settings.OUTPUT_DIR that a follow-up prompt can target
    directly via CreateTaskRequest.project_id.
    """
    tasks = db.query(Task).order_by(Task.created_at.desc()).all()
    return [
        {"id": t.id, "slug": t.slug, "name": t.name, "description": t.description,
         "created_at": t.created_at.isoformat() if t.created_at else None,
         "run_count": len(t.runs)}
        for t in tasks
    ]


@app.get("/projects/{project_id}/files")
def get_project_files(project_id: str, db: Session = Depends(get_db), _auth: bool = Depends(verify_token)):
    task = db.query(Task).filter(Task.id == project_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="Project not found")
    return {"id": task.id, "slug": task.slug, "files": _list_task_files(task)}


@app.get("/projects/{project_id}/file")
def get_project_file(project_id: str, path: str, db: Session = Depends(get_db), _auth: bool = Depends(verify_token)):
    """Current on-disk content of one workspace file — what the IDE editor
    shows. During an active run this reflects the live candidate state."""
    task = db.query(Task).filter(Task.id == project_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="Project not found")
    task_path = os.path.normpath(task_manager.task_dir(task))
    target = os.path.normpath(os.path.join(task_path, path))
    if target != task_path and not target.startswith(task_path + os.sep):
        raise HTTPException(status_code=400, detail="Path escapes the project directory")
    if not os.path.isfile(target):
        raise HTTPException(status_code=404, detail="File not found")
    try:
        with open(target, encoding="utf-8", errors="replace") as f:
            content = f.read()
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Could not read file: {exc}")
    return {"path": path.replace(os.sep, "/"), "content": content}


def _resolve_project_file(task_path: str, path: str) -> str:
    """Return absolute path if `path` is a file inside `task_path`, else raise HTTPException."""
    rel = path.replace("\\", "/").lstrip("/")
    target = os.path.normpath(os.path.join(task_path, rel))
    if target != task_path and not target.startswith(task_path + os.sep):
        raise HTTPException(status_code=400, detail="Path escapes the project directory")
    if not os.path.isfile(target):
        raise HTTPException(status_code=404, detail="File not found")
    return rel


def _run_command_for_file(rel: str) -> tuple[str, str | None]:
    """Pick sandbox command. Returns (command, stdin) — stdin always None here."""
    base = os.path.basename(rel)
    if base.startswith("test_") and base.endswith(".py"):
        return f'python -m pytest "{rel}" -v -p no:cacheprovider', None
    if rel.endswith(".py"):
        return f'python "{rel}"', None
    raise HTTPException(status_code=400, detail="Only .py files can be run")


@app.post("/projects/{project_id}/run", response_model=RunFileResponse)
def run_project_file(
    project_id: str,
    body: RunFileRequest,
    db: Session = Depends(get_db),
    _auth: bool = Depends(verify_token),
):
    """Run the selected project file in the sandbox (same engine agents use)."""
    task = db.query(Task).filter(Task.id == project_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="Project not found")
    task_path = os.path.normpath(task_manager.task_dir(task))
    rel = _resolve_project_file(task_path, body.filename)
    command, _ = _run_command_for_file(rel)
    timeout = 3 if body.probe else settings.SANDBOX_TIMEOUT_SECONDS
    result = run_in_workspace(
        task_path,
        command,
        stdin=body.stdin,
        timeout_seconds=timeout,
    )
    return RunFileResponse(
        filename=rel,
        command=command,
        success=result.success,
        exit_code=result.exit_code,
        stdout=result.stdout or "",
        stderr=result.stderr or "",
        timed_out=result.timed_out,
        mode=result.mode,
    )


@app.get("/tasks/{run_id}/status")
def get_task_status(run_id: str, db: Session = Depends(get_db), _auth: bool = Depends(verify_token)):
    run = db.query(Run).filter(Run.id == run_id).first()
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    subtasks = db.query(Subtask).filter(Subtask.run_id == run_id).all()
    return {
        "id": run.id,
        "status": run.status,
        "project_id": run.task_id,
        "project_slug": run.task.slug if run.task else None,
        "subtasks": [
            {"id": s.id, "description": s.description, "status": s.status, "attempt_count": s.attempt_count}
            for s in subtasks
        ],
    }


# statuses after which a run's event stream will produce nothing new
_STREAM_TERMINAL_STATUSES = {"awaiting_approval", "done", "rejected", "needs_human_review", "failed_llm_error"}


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


@app.get("/tasks/{run_id}/events")
async def stream_task_events(run_id: str, token: str | None = None, authorization: str = Header(None)):
    """
    Server-Sent Events stream of a run's live progress: every AgentEvent as it
    is written (file_written, tests_run, program_run, review_result, ...) plus
    run/subtask status snapshots whenever they change. This is what makes the
    frontend behave like a live IDE instead of a 3-second poller.

    Auth: the browser EventSource API cannot set headers, so the bearer token
    is also accepted as a `?token=` query parameter.
    """
    if authorization != f"Bearer {settings.API_KEY}" and token != settings.API_KEY:
        raise HTTPException(status_code=401, detail="Invalid or missing token")

    async def event_stream():
        from devsquad.db.database import SessionLocal
        sent = 0                    # events only ever append for a run, so a count cursor is exact
        last_status_snapshot = None
        quiet_terminal_polls = 0

        while True:
            db = SessionLocal()
            try:
                run = db.query(Run).filter(Run.id == run_id).first()
                if not run:
                    yield _sse("error", {"detail": "Run not found"})
                    return
                new_events = (db.query(AgentEvent)
                              .filter(AgentEvent.run_id == run_id)
                              .order_by(AgentEvent.created_at)
                              .offset(sent).all())
                for e in new_events:
                    sent += 1
                    yield _sse("agent_event", {
                        "agent": e.agent, "event_type": e.event_type, "payload": e.payload,
                        "subtask_id": e.subtask_id,
                        "created_at": e.created_at.isoformat() if e.created_at else None,
                    })

                subtasks = db.query(Subtask).filter(Subtask.run_id == run_id).all()
                snapshot = {
                    "status": run.status,
                    "complexity": run.complexity,
                    "project_id": run.task_id,
                    "project_slug": run.task.slug if run.task else None,
                    "subtasks": [{"id": s.id, "description": s.description,
                                  "status": s.status, "attempt_count": s.attempt_count}
                                 for s in subtasks],
                }
                if snapshot != last_status_snapshot:
                    last_status_snapshot = snapshot
                    yield _sse("status", snapshot)
                run_status = run.status
            finally:
                db.close()

            if run_status in _STREAM_TERMINAL_STATUSES:
                quiet_terminal_polls = quiet_terminal_polls + 1 if not new_events else 0
                if quiet_terminal_polls >= 2:  # terminal status and nothing new for two polls — done
                    yield _sse("end", {"status": run_status})
                    return
            await asyncio.sleep(1.0)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )


@app.get("/tasks/{run_id}/logs")
def get_task_logs(run_id: str, db: Session = Depends(get_db), _auth: bool = Depends(verify_token)):
    events = db.query(AgentEvent).filter(AgentEvent.run_id == run_id).order_by(AgentEvent.created_at).all()
    return [
        {"agent": e.agent, "event_type": e.event_type, "payload": e.payload,
         "created_at": e.created_at.isoformat() if e.created_at else None}
        for e in events
    ]


@app.get("/tasks/{run_id}/diff")
def get_task_diff(run_id: str, db: Session = Depends(get_db), _auth: bool = Depends(verify_token)):
    """
    Real per-file git diff of the run's candidate branch against the task's
    main (approved) state: filename, added/modified/deleted status, unified
    diff text, and the full new content. Falls back to the legacy DB-stored
    shape for runs that predate candidate workspaces or where git failed.
    """
    run = db.query(Run).filter(Run.id == run_id).first()
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")

    task = db.query(Task).filter(Task.id == run.task_id).first() if run.task_id else None
    if task:
        task_path = task_manager.task_dir(task)
        branch = git_ops.run_branch_name(run_id)
        try:
            if git_ops.branch_exists(task_path, branch):
                files = git_ops.diff_files(task_path, branch)
                if files:
                    return {"run_id": run_id, "source": "git", "files": files}
        except Exception as exc:  # noqa: BLE001 - fall back to the DB shape rather than 500
            logger.warning("Git diff failed for run %s: %s", run_id, exc)

    subtasks = db.query(Subtask).filter(Subtask.run_id == run_id).all()
    return {
        "run_id": run_id,
        "source": "db",
        "files": [
            {"filename": s.generated_filename, "code": s.generated_code,
             "status": "added", "diff": None}
            for s in subtasks if s.generated_code
        ],
    }


@app.get("/tasks/{run_id}/summary")
def get_task_summary(run_id: str, db: Session = Depends(get_db), _auth: bool = Depends(verify_token)):
    """
    Structured change summary: project worked on, files created/modified/
    deleted, errors found/fixed, validation result, and any remaining
    issues — built from the real git diff (not guessed) plus this run's
    AgentEvent audit trail.
    """
    run = db.query(Run).filter(Run.id == run_id).first()
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    subtasks = db.query(Subtask).filter(Subtask.run_id == run_id).all()
    events = db.query(AgentEvent).filter(AgentEvent.run_id == run_id).order_by(AgentEvent.created_at).all()
    task = db.query(Task).filter(Task.id == run.task_id).first() if run.task_id else None

    files_changed = {"added": [], "modified": [], "deleted": []}
    git_event = next((e for e in events if e.event_type == "git_committed"), None)
    if git_event and isinstance(git_event.payload.get("files"), dict):
        # new shape: the approve endpoint records {"added": [...], "modified": [...], "deleted": [...]}
        payload_files = git_event.payload["files"]
        files_changed = {k: payload_files.get(k, []) for k in ("added", "modified", "deleted")}
    elif git_event and task and git_event.payload.get("commit_sha"):
        try:
            files_changed = git_ops.diff_status_for_commit(
                task_manager.task_dir(task), git_event.payload["commit_sha"],
            )
        except Exception as exc:  # noqa: BLE001 - the summary should degrade gracefully, not 500
            logger.warning("Could not compute diff status for run %s: %s", run_id, exc)

    return build_change_summary(run, task, subtasks, events, files_changed)


@app.get("/tasks/{run_id}/interrupted")
def get_interrupted_subtasks(run_id: str, db: Session = Depends(get_db), _auth: bool = Depends(verify_token)):
    """
    Subtasks paused awaiting human guidance after exhausting their fix-loop
    attempts (see resume_subtask_with_guidance in the orchestrator). Only
    populated when Postgres checkpointing is reachable — see the honest
    caveats in orchestrator/graph.py's give_up_node.
    """
    run = db.query(Run).filter(Run.id == run_id).first()
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    subtasks = db.query(Subtask).filter(
        Subtask.run_id == run_id, Subtask.status == "awaiting_guidance",
    ).all()
    return {
        "subtasks": [
            {"id": s.id, "description": s.description, "attempt_count": s.attempt_count,
             "generated_code": s.generated_code}
            for s in subtasks
        ],
    }


@app.post("/tasks/{run_id}/subtasks/{subtask_id}/resume")
def resume_subtask(
    run_id: str, subtask_id: str, body: ResumeGuidanceRequest,
    db: Session = Depends(get_db), _auth: bool = Depends(verify_token),
):
    """
    Resumes a subtask paused at status=="awaiting_guidance". body.retry=True
    with body.guidance grants exactly one more Coder attempt using that
    guidance as feedback; body.retry=False confirms giving up.
    """
    run = db.query(Run).filter(Run.id == run_id).first()
    subtask = db.query(Subtask).filter(Subtask.id == subtask_id, Subtask.run_id == run_id).first()
    if not run or not subtask:
        raise HTTPException(status_code=404, detail="Run or subtask not found")
    if subtask.status != "awaiting_guidance":
        raise HTTPException(status_code=400, detail=f"Subtask is not awaiting guidance (status={subtask.status})")
    try:
        resume_subtask_with_guidance(db, run, subtask, retry=body.retry, guidance=body.guidance)
    except Exception as exc:
        logger.exception("Failed to resume subtask %s", subtask_id)
        raise HTTPException(status_code=500, detail=f"Failed to resume: {exc}")
    return {"subtask_id": subtask.id, "status": subtask.status}


@app.post("/tasks/{run_id}/approve", response_model=ApprovalResponse)
def approve_task(
    run_id: str,
    body: ApproveRequest | None = None,
    db: Session = Depends(get_db),
    _auth: bool = Depends(verify_token),
):
    run = db.query(Run).filter(Run.id == run_id).first()
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    rejected_files = list(body.rejected_files) if body else []
    
    # Allow approval if:
    # 1. Status is awaiting_approval
    # 2. Any subtasks need human review
    # 3. Run failed but has some generated code (partial completion)
    subtasks = db.query(Subtask).filter(Subtask.run_id == run_id).all()
    has_human_review_needed = any(s.status == "needs_human_review" for s in subtasks)
    has_generated_code = any(s.generated_code for s in subtasks)
    
    can_approve = (
        run.status == "awaiting_approval" or 
        has_human_review_needed or 
        (run.status == "failed_llm_error" and has_generated_code)
    )
    
    if not can_approve:
        raise HTTPException(
            status_code=400, 
            detail=f"Run cannot be approved (status={run.status}, no code generated)"
        )

    # Mark all subtasks needing review as passed
    for subtask in subtasks:
        if subtask.status == "needs_human_review":
            subtask.status = "passed"

    # The run's code already lives COMMITTED on its candidate branch (written
    # live during the run and committed at run end — see run_full_pipeline).
    # Approval is now just: merge that branch into the task's main. Legacy
    # fallback: runs without a candidate branch (pre-workspace runs, or git
    # failed mid-run) still get the old write-from-DB-then-commit path.
    # Best-effort either way: a git failure doesn't block marking the run
    # done — the code is still in the database and visible via GET .../diff.
    branch_name, commit_sha, git_error = None, None, None
    task = db.query(Task).filter(Task.id == run.task_id).first() if run.task_id else None
    files = [{"filename": s.generated_filename, "code": s.generated_code}
             for s in subtasks if s.generated_code]

    if task:
        task_path = task_manager.task_dir(task)
        candidate_branch = git_ops.run_branch_name(run_id)
        try:
            if git_ops.branch_exists(task_path, candidate_branch):
                branch_name = candidate_branch
                git_ops.checkout_branch(task_path, candidate_branch)
                # make sure any uncommitted stragglers on the branch are included
                try:
                    git_ops.commit_all(task_path, f"DevSquad candidate (final): {run.feature_request[:60]}")
                except Exception:  # noqa: BLE001 - merging what's committed is still right
                    logger.warning("Final candidate commit failed for run %s; merging what's committed.", run_id)
                # per-file review: revert user-rejected paths to their approved
                # state on the branch, so the merge applies only accepted files
                if rejected_files:
                    git_ops.revert_paths_on_branch(task_path, rejected_files)
                    db.add(AgentEvent(run_id=run.id, subtask_id=None, agent="system",
                                       event_type="files_rejected", payload={"files": rejected_files}))
                # capture the per-file change list BEFORE merging (a clean merge
                # commit itself shows an empty plain diff)
                merged_files = {
                    "added": [], "modified": [], "deleted": [],
                }
                for f in git_ops.diff_files(task_path, candidate_branch):
                    merged_files.setdefault(f["status"], []).append(f["filename"])
                git_ops.merge_run_into_main(run_id, task_path)
                commit_sha = git_ops.head_sha(task_path)
                db.add(AgentEvent(run_id=run.id, subtask_id=None, agent="system", event_type="git_committed",
                                   payload={"project_slug": task.slug, "branch": branch_name,
                                            "commit_sha": commit_sha, "files": merged_files}))
            elif files:
                # legacy path — no candidate branch exists for this run
                git_ops.ensure_repo_initialized(task_path)
                branch_name = git_ops.create_run_branch(run_id, task_path)
                git_ops.write_subtask_files(task_path, files)
                commit_sha = git_ops.commit_run_files(
                    run_id, task_path, f"DevSquad: {run.feature_request[:72]}",
                )
                git_ops.merge_run_into_main(run_id, task_path)
                db.add(AgentEvent(run_id=run.id, subtask_id=None, agent="system", event_type="git_committed",
                                   payload={"project_slug": task.slug, "branch": branch_name, "commit_sha": commit_sha,
                                            "files": [f["filename"] for f in files]}))
        except Exception as exc:  # noqa: BLE001 - git is best-effort here, never block approval
            logger.warning("Git merge/commit failed on approve for run %s: %s", run_id, exc)
            git_error = str(exc)
            db.add(AgentEvent(run_id=run.id, subtask_id=None, agent="system",
                               event_type="git_commit_failed", payload={"error": git_error}))
    elif files:
        git_error = "No project is associated with this run — code stayed in the database only."
        logger.warning("Run %s has generated code but no task_id; skipping git commit.", run_id)

    run.status = "done"
    db.commit()
    return ApprovalResponse(run_id=run_id, status=run.status, branch=branch_name,
                             commit_sha=commit_sha, git_error=git_error)


@app.post("/tasks/{run_id}/reject", response_model=ApprovalResponse)
def reject_task(run_id: str, db: Session = Depends(get_db), _auth: bool = Depends(verify_token)):
    run = db.query(Run).filter(Run.id == run_id).first()
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")

    # Discard the candidate branch: the working tree returns to the approved
    # (main) state, so the rejected files physically disappear from the
    # workspace — a real "restore the previous version".
    git_error = None
    task = db.query(Task).filter(Task.id == run.task_id).first() if run.task_id else None
    if task:
        task_path = task_manager.task_dir(task)
        try:
            if git_ops.branch_exists(task_path, git_ops.run_branch_name(run_id)):
                git_ops.discard_run_branch(run_id, task_path)
                db.add(AgentEvent(run_id=run.id, subtask_id=None, agent="system",
                                   event_type="candidate_discarded", payload={"project_slug": task.slug}))
        except Exception as exc:  # noqa: BLE001 - rejection should still mark the run rejected
            logger.warning("Could not discard candidate branch for run %s: %s", run_id, exc)
            git_error = str(exc)

    run.status = "rejected"
    db.commit()
    return ApprovalResponse(run_id=run_id, status=run.status, git_error=git_error)


@app.delete("/tasks/{run_id}")
def delete_task(run_id: str, db: Session = Depends(get_db), _auth: bool = Depends(verify_token)):
    """Delete a task and all associated data (subtasks, events, metrics)."""
    run = db.query(Run).filter(Run.id == run_id).first()
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    
    # Cascade delete is configured in models, so this will delete all related records
    db.delete(run)
    db.commit()
    return {"run_id": run_id, "deleted": True}


@app.get("/health")
def health():
    return {"status": "ok", "time": datetime.utcnow().isoformat()}


@app.get("/eval/report", response_class=PlainTextResponse)
def get_eval_report(_auth: bool = Depends(verify_token)):
    """
    Serves the report devsquad/eval/run_eval.py writes after an eval run.
    This route was missing from the first draft even though the frontend's
    Eval Results page already called it — found during a cross-check between
    the two, not from either file in isolation.
    """
    report_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "eval", "report.md")
    if not os.path.exists(report_path):
        raise HTTPException(
            status_code=404,
            detail="No eval report yet — run `python -m devsquad.eval.run_eval` first.",
        )
    with open(report_path, encoding="utf-8") as f:
        return f.read()
