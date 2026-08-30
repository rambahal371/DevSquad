"""
Orchestrator wiring Planner -> Coder -> Reviewer, with a shared fix-loop
(max settings.MAX_FIX_ATTEMPTS per subtask) and a human-approval gate before
anything is committed.

UPDATE — ReAct Coder: the "Coder" step is now `ReActCoderAgent`, a real
tool-calling agent loop (search_codebase / lint_code / run_tests / finish —
see `libs/agents/tools.py`) instead of a single fixed LLM call. This
absorbs what the separate TesterAgent used to do — testing is now a tool
the Coder chooses to call on itself, as many times as it wants, rather than
a fixed separate pipeline stage. TesterAgent itself is untouched and still
works standalone (existing tests still pass); it's just no longer wired
into this default graph. Reviewer stays a genuinely separate, independent
stage on purpose — a self-review tool call isn't the same as another
opinion. Uses native tool-calling (`call_coder_with_tools`), not the
prompt-JSON pattern the other agents use — see the HONEST FLAG in
`llm_gateway/client.py` for what is and isn't verified about that.

The per-subtask fix-loop is a real LangGraph `StateGraph` (see
`_build_subtask_graph`), verified against the current LangGraph docs
(`langgraph==1.2.11`) and checked with a mocked run — see
`tests/test_orchestrator_langgraph.py`.

UPDATE — checkpointing: the fix-loop graph compiles with a Postgres-backed
checkpointer (`langgraph.checkpoint.postgres.PostgresSaver`) when reachable,
keyed on `thread_id=subtask.id`. Falls back to running without one — the
previous behavior — if the checkpointer can't be built, rather than failing
the subtask.

UPDATE — dependency ordering: `run_full_pipeline` uses a real topological
sort (`_topological_order`, Kahn's algorithm, stdlib only) — see
`tests/test_topological_order.py`.

UPDATE — task execution: `execute_pipeline(run_id)` is also usable as a
Celery task body (see `devsquad/celery_app.py`); `settings.TASK_QUEUE`
controls which path runs it ("background", the default, or "celery").
"""
import logging
import os
import threading
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed, TimeoutError as FuturesTimeoutError
from typing import TypedDict

from langgraph.graph import StateGraph, START, END
from langgraph.types import interrupt
from sqlalchemy.orm import Session

from devsquad.config import settings
from devsquad.db.models import Run, Subtask, AgentEvent, RunMetric, Task
from devsquad.libs.agents.planner_agent import PlannerAgent
from devsquad.libs.agents.router_agent import RouterAgent
from devsquad.libs.agents.coder_agent import ReActCoderAgent
from devsquad.libs.agents.reviewer_agent import ReviewerAgent
from devsquad.libs.agents.tools import ToolExecutor
from devsquad.libs.git_integration import git_ops
from devsquad.libs import observability
from devsquad.orchestrator import task_manager

logger = logging.getLogger("devsquad.orchestrator")

planner = PlannerAgent()  # kept for backward compat (run_planning below); the default pipeline now routes
router = RouterAgent()
react_coder = ReActCoderAgent()
reviewer = ReviewerAgent()

# One lock per Task: two runs writing the same task's single git working tree
# at the same time would corrupt each other's branches. In-process only —
# matches the default TASK_QUEUE="background" execution model.
_task_locks: dict[str, threading.Lock] = {}
_task_locks_guard = threading.Lock()


def _get_task_lock(task_id: str) -> threading.Lock:
    with _task_locks_guard:
        if task_id not in _task_locks:
            _task_locks[task_id] = threading.Lock()
        return _task_locks[task_id]


# how the Coder is told what shape of result the user expects, keyed by the
# Router's `deliverable` classification
_DELIVERABLE_HINTS = {
    "program": "The user expects a COMPLETE runnable program: core logic, input handling where it "
               "makes sense, printed output, and an `if __name__ == \"__main__\":` entry point. "
               "Verify it with run_program using representative stdin.",
    "function": "The user explicitly wants a function/snippet — deliver just that, verified with run_tests.",
    "module": "The user wants an importable module — clean public API, verified with run_tests.",
    "api": "The user wants a working API — complete app entry point and routes; verify importability/tests.",
    "web_app": "The user wants a runnable web application — complete entry point and structure.",
    "cli": "The user wants a command-line tool — argument handling, help text, and an entry point; "
           "verify with run_program.",
    "modification": "This is a change to EXISTING code — read the current file(s) first and modify "
                    "them in place. Do NOT create new files unless strictly required.",
}


class GraphState(TypedDict):
    run_id: str
    repo_id: str | None
    feature_request: str
    subtask_ids: list[str]
    current_index: int
    status: str


class SubtaskFixLoopState(TypedDict):
    """State for the per-subtask ReAct-Coder -> Reviewer LangGraph. Testing
    happens INSIDE the coder node now, as a tool it calls on itself — see
    ReActCoderAgent — not as a separate graph node."""
    task_description: str
    repo_id: str | None
    task_workspace_dir: str  # the run's CANDIDATE WORKSPACE (task repo with the run branch checked out)
    feedback: str | None
    attempt: int
    max_attempts: int
    filename: str | None
    code: str | None
    files_changed: list[str]
    test_code: str | None
    approved: bool | None
    issues: list[str]
    outcome: str | None  # "passed" | "needs_human_review" — set by the two terminal nodes


def _log_event(db: Session, run_id: str, subtask_id: str | None, agent: str, event_type: str, payload: dict):
    db.add(AgentEvent(run_id=run_id, subtask_id=subtask_id, agent=agent, event_type=event_type, payload=payload))
    db.commit()


def _log_metric(db: Session, run_id: str, agent: str, step: str, duration_ms: int, tokens_used: int | None):
    # rough placeholder cost estimate; replace with real per-model pricing once
    # the LiteLLM gateway's usage/cost reporting is wired in (Prompt 16 territory)
    estimated_cost_cents = int((tokens_used or 0) * 0.0005)
    db.add(RunMetric(run_id=run_id, agent=agent, step=step, duration_ms=duration_ms,
                      tokens_used=tokens_used, estimated_cost_cents=estimated_cost_cents))
    db.commit()


def resolve_task_for_run(db: Session, run: Run) -> Task:
    """
    Resolves (or creates) the Task this run works in, and sets run.task_id.
    If run.task_id is ALREADY set (an explicit task_id was passed to
    POST /tasks — see api/main.py), that always wins and this skips the LLM
    call entirely — cheap, fast, unambiguous. Otherwise defers to
    task_manager.resolve_task(), which decides continue-vs-new via an LLM
    call against the list of existing tasks.
    """
    if run.task_id:
        task = db.query(Task).filter(Task.id == run.task_id).first()
        if task:
            return task
        logger.warning("Run %s has task_id=%r but no matching Task row; resolving automatically instead.",
                        run.id, run.task_id)

    task = task_manager.resolve_task(db, run.feature_request)
    run.task_id = task.id
    db.commit()
    return task


def _list_task_files(task: Task) -> list[str]:
    """Same listing logic as ToolExecutor._list_files, used here so the
    Planner also knows upfront whether this is a fresh start or a change to
    an existing task — reused, not duplicated import-wise, to keep the two
    listings consistent."""
    path = task_manager.task_dir(task)
    if not os.path.isdir(path):
        return []
    files = []
    for root, dirs, filenames in os.walk(path):
        dirs[:] = [d for d in dirs if d != ".git"]
        for fn in filenames:
            rel = os.path.relpath(os.path.join(root, fn), path)
            files.append(rel.replace(os.sep, "/"))
    return sorted(files)


def run_planning(db: Session, run: Run) -> list[Subtask]:
    run.status = "planning"
    db.commit()
    task = resolve_task_for_run(db, run)
    existing_files = _list_task_files(task)
    logger.info("Run %s: task=%s (%d existing file(s)); calling Planner (feature_request=%r)...",
                run.id, task.slug, len(existing_files), run.feature_request[:100])
    plan = planner.plan(run.feature_request, existing_files=existing_files)
    logger.info("Run %s: Planner returned %d subtask(s) in %dms",
                run.id, len(plan.subtasks), plan.raw.duration_ms)
    _log_metric(db, run.id, "planner", "plan", plan.raw.duration_ms, plan.raw.tokens_used)
    _log_event(db, run.id, None, "planner", "plan_created", {"subtasks": plan.subtasks})

    # The Planner returns its own friendly ids ("t1", "t2") for depends_on, which
    # are NOT the same as the real database UUIDs Subtask rows get on insert.
    # Map friendly -> real id here, so dependency resolution below actually works
    # instead of silently treating every "t1"-style reference as unresolvable.
    friendly_to_real: dict[str, str] = {}
    pending: list[tuple[Subtask, list[str]]] = []
    for item in plan.subtasks:
        st = Subtask(run_id=run.id, description=item["description"], depends_on=[])
        db.add(st)
        db.flush()  # populate st.id (UUID default) without committing yet
        friendly_to_real[item.get("id", st.id)] = st.id
        pending.append((st, item.get("depends_on", [])))

    subtasks = []
    for st, friendly_deps in pending:
        st.depends_on = [friendly_to_real[d] for d in friendly_deps if d in friendly_to_real]
        subtasks.append(st)
    run.status = "in_progress"  # planning is done — subtasks are about to start processing.
    # Previously run.status stayed "planning" for the run's ENTIRE duration (all
    # subtask processing included), only changing at the very end — meaning "stuck
    # on planning" was ambiguous between "the Planner call itself hasn't returned"
    # and "subtasks are actively working but you can't tell from run.status alone."
    # This makes that distinction visible.
    db.commit()
    return subtasks


def run_routing(db: Session, run: Run) -> tuple[Task, list[Subtask]]:
    """
    The Router replaces what used to be TWO sequential LLM calls (task
    resolution, then planning) with ONE, and adds complexity classification
    plus an explicit file plan — see libs/agents/router_agent.py. Subtask rows
    are created bound to their planned files (subtask.target_files), so the
    Coder is told exactly which files to work on instead of inventing names.
    """
    run.status = "planning"
    db.commit()

    pinned_project = None
    existing_projects = None
    if run.task_id:
        task = db.query(Task).filter(Task.id == run.task_id).first()
        if task:
            pinned_project = {"slug": task.slug, "description": task.description,
                              "files": _list_task_files(task)}
    if pinned_project is None:
        tasks = db.query(Task).order_by(Task.created_at).all()
        existing_projects = [
            {"slug": t.slug, "description": t.description, "files": _list_task_files(t)}
            for t in tasks
        ]

    logger.info("Run %s: routing (feature_request=%r, %d existing project(s))...",
                run.id, run.feature_request[:100],
                len(existing_projects) if existing_projects else (1 if pinned_project else 0))
    with observability.span("router", input=run.feature_request,
                            metadata={"run_id": run.id}) as obs_span:
        result = router.route(run.feature_request, existing_projects=existing_projects,
                              pinned_project=pinned_project)
        if obs_span:
            obs_span.update(output={"complexity": result.route.complexity,
                                    "deliverable": result.route.deliverable,
                                    "file_plan": [fp.path for fp in result.route.file_plan]})
    route = result.route
    _log_metric(db, run.id, "router", "route", result.raw.duration_ms, result.raw.tokens_used)

    # --- resolve the task the router chose ---
    task = None
    if pinned_project is not None and run.task_id:
        task = db.query(Task).filter(Task.id == run.task_id).first()
    elif route.task_action == "continue" and route.task_slug:
        task = db.query(Task).filter(Task.slug == route.task_slug).first()
        if task is None:
            logger.warning("Router referenced unknown slug %r; creating a new task instead.", route.task_slug)
    if task is None:
        task = task_manager.create_task(db, run.feature_request, route.slug_hint or run.feature_request)
    run.task_id = task.id
    run.complexity = route.complexity

    file_plan = [fp.model_dump() for fp in route.file_plan]
    plan_by_path = {fp["path"]: fp for fp in file_plan}
    _log_event(db, run.id, None, "router", "route_created", {
        "complexity": route.complexity, "deliverable": route.deliverable,
        "task_slug": task.slug, "file_plan": file_plan,
        "subtasks": [s.model_dump() for s in route.subtasks],
    })
    logger.info("Run %s: task=%s complexity=%s deliverable=%s, %d subtask(s), %d planned file(s) (%dms)",
                run.id, task.slug, route.complexity, route.deliverable,
                len(route.subtasks), len(file_plan), result.raw.duration_ms)

    # friendly ids ("t1") -> real DB UUIDs, same mapping dance as run_planning
    friendly_to_real: dict[str, str] = {}
    pending: list[tuple[Subtask, list[str]]] = []
    for item in route.subtasks:
        target_files = [plan_by_path.get(p, {"path": p, "action": "create", "purpose": ""})
                        for p in item.files]
        st = Subtask(run_id=run.id, description=item.description, depends_on=[],
                     target_files=target_files)
        db.add(st)
        db.flush()
        friendly_to_real[item.id or st.id] = st.id
        pending.append((st, item.depends_on))

    subtasks = []
    for st, friendly_deps in pending:
        st.depends_on = [friendly_to_real[d] for d in friendly_deps if d in friendly_to_real]
        subtasks.append(st)

    run.status = "in_progress"
    db.commit()
    return task, subtasks


def _run_deliverable(db: Session, run: Run) -> str | None:
    """The Router's deliverable classification for this run, read back from the
    route_created audit event (runs routed by the legacy planner have none)."""
    try:
        event = (db.query(AgentEvent)
                 .filter(AgentEvent.run_id == run.id, AgentEvent.event_type == "route_created")
                 .order_by(AgentEvent.created_at.desc()).first())
    except Exception:  # noqa: BLE001 - purely additive context; a fake/unavailable session must not break the pipeline
        return None
    return event.payload.get("deliverable") if event else None


def _coder_task_brief(run: Run, subtask: Subtask, deliverable: str | None) -> str:
    """What the Coder is actually told: overall request, its subtask, the exact
    files it owns (from the Router's file plan), and the completeness contract
    for the deliverable type."""
    parts = [f"Overall request: {run.feature_request}", f"Your subtask: {subtask.description}"]
    target_files = subtask.target_files or []
    if target_files:
        lines = []
        for tf in target_files:
            if isinstance(tf, dict):
                purpose = f" — {tf.get('purpose')}" if tf.get("purpose") else ""
                lines.append(f"- {tf.get('path')} ({tf.get('action', 'create')}){purpose}")
            else:
                lines.append(f"- {tf}")
        parts.append("Work on EXACTLY these file(s) — do not create any others:\n" + "\n".join(lines))
    hint = _DELIVERABLE_HINTS.get(deliverable or "")
    if hint:
        parts.append(hint)
    return "\n\n".join(parts)


def _changed_files_content(workspace_dir: str, files: list[str], per_file_cap: int = 4000) -> str:
    """Concatenated content of the files the Coder changed, read from the
    candidate workspace — what the Reviewer actually reviews."""
    parts = []
    for f in files[:8]:
        path = os.path.join(workspace_dir, f)
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                content = fh.read()
        except OSError:
            continue
        clipped = content[:per_file_cap]
        suffix = "\n... (truncated)" if len(content) > per_file_cap else ""
        parts.append(f"--- {f} ---\n{clipped}{suffix}")
    return "\n\n".join(parts) if parts else "(no file content available)"


class _CheckpointerCtx:
    """
    Best-effort Postgres-backed checkpointer context manager.
    Yields the checkpointer on __enter__, or None if unavailable.
    Falls back to None on any failure (package missing, DB unreachable, etc.)
    without swallowing exceptions raised inside the `with` block.
    """
    def __init__(self):
        self._checkpointer = None
        self._cm = None

    def __enter__(self):
        try:
            from langgraph.checkpoint.postgres import PostgresSaver
            self._cm = PostgresSaver.from_conn_string(settings.DATABASE_URL_LIBPQ)
            checkpointer = self._cm.__enter__()
            checkpointer.setup()
            self._checkpointer = checkpointer
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "LangGraph Postgres checkpointing unavailable (%s); running this "
                "subtask without crash-resume support.", exc,
            )
            self._cm = None
            self._checkpointer = None
        return self._checkpointer

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self._cm is not None:
            try:
                self._cm.__exit__(exc_type, exc_val, exc_tb)
            except Exception:  # noqa: BLE001
                pass
        return False  # never suppress exceptions from the body


def _get_checkpointer() -> _CheckpointerCtx:
    """
    Best-effort Postgres-backed checkpointer, as a context manager. Yields
    (checkpointer_or_None). Falls back to None — meaning "compile without a
    checkpointer", the previous behavior — on any failure: package not
    installed, DB unreachable, or tables not yet created.
    """
    return _CheckpointerCtx()


def _build_subtask_graph(db: Session, run: Run, subtask: Subtask, checkpointer=None,
                         include_review: bool = True):
    """
    Builds one LangGraph StateGraph for a single subtask's fix-loop. Node
    functions close over db/run/subtask so every DB write (status,
    generated_code, AgentEvent, RunMetric) happens at exactly the same point
    in the flow as the original plain-loop version.

    include_review=False (the "simple" complexity route) skips the Reviewer
    entirely: the ReAct Coder already self-validates via run_tests/run_program
    and its finish gate, and for a one-file script a second LLM opinion costs
    more latency than it's worth. Medium/complex runs keep the full loop.
    """

    def code_node(state: SubtaskFixLoopState) -> dict:
        attempt = state["attempt"] + 1
        subtask.attempt_count = attempt
        subtask.status = "coding"
        db.commit()

        def on_event(event_type: str, payload: dict) -> None:
            # live progress events (file_written, tests_run, program_run, ...) —
            # persisted immediately so the SSE stream can push them to the UI
            _log_event(db, run.id, subtask.id, "coder", event_type, payload)

        tool_executor = ToolExecutor(db, state["repo_id"], repo_path=state["task_workspace_dir"],
                                     on_event=on_event)
        with observability.span("coder", input=state["task_description"],
                                metadata={"run_id": run.id, "subtask_id": subtask.id,
                                          "attempt": attempt}) as obs_span:
            result = react_coder.write_code(state["task_description"], tool_executor, state.get("feedback"))
            if obs_span:
                obs_span.update(output={"files_changed": result.files_changed,
                                        "summary": result.summary,
                                        "iterations": result.iterations})

        _log_metric(db, run.id, "coder", "generate", result.total_duration_ms, result.total_tokens)
        _log_event(db, run.id, subtask.id, "coder", "code_generated", {
            "filename": result.filename, "files_changed": result.files_changed,
            "files_deleted": result.files_deleted, "summary": result.summary,
            "attempt": attempt, "iterations": result.iterations,
            "tool_calls": [{"name": t.name, "result": t.result_summary} for t in result.tool_trace],
        })
        subtask.generated_filename = result.filename
        subtask.generated_code = result.code
        db.commit()

        return {"attempt": attempt, "filename": result.filename, "code": result.code,
                "files_changed": result.files_changed, "test_code": result.test_code,
                "feedback": None}

    def review_node(state: SubtaskFixLoopState) -> dict:
        subtask.status = "reviewing"
        db.commit()

        # review what's actually on disk in the candidate workspace — the files
        # the Coder changed — not just a single code string
        files_changed = state.get("files_changed") or ([state["filename"]] if state.get("filename") else [])
        code_for_review = _changed_files_content(state["task_workspace_dir"], files_changed) \
            if files_changed else (state.get("code") or "")
        with observability.span("reviewer", metadata={"run_id": run.id, "subtask_id": subtask.id,
                                                      "attempt": state["attempt"]}) as obs_span:
            review = reviewer.review(state["task_description"], code_for_review, state.get("test_code"))
            if obs_span:
                obs_span.update(output={"approved": review.approved, "issues": review.issues})
        _log_metric(db, run.id, "reviewer", "review", review.raw.duration_ms, review.raw.tokens_used)
        _log_event(db, run.id, subtask.id, "reviewer", "review_result",
                   {"approved": review.approved, "issues": review.issues, "attempt": state["attempt"]})

        feedback = "; ".join(review.issues) if not review.approved else None
        return {"approved": review.approved, "issues": review.issues, "feedback": feedback}

    def give_up_node(state: SubtaskFixLoopState) -> dict:
        if checkpointer is not None:
            # Pauses execution here — state is durably saved via the checkpointer
            # and control returns to the caller with this payload (run_subtask_pipeline
            # below detects this and sets subtask.status = "awaiting_guidance" instead
            # of finalizing). A human resumes later via resume_subtask_with_guidance(),
            # which delivers their decision right back as this call's return value.
            # Verified mechanics (interrupt payload shape, Command(resume=...) resume,
            # __interrupt__ detection) against a real graph + InMemorySaver in this
            # sandbox — NOT verified against a live PostgresSaver, same caveat as the
            # rest of the checkpointing work.
            decision = interrupt({
                "reason": "max_fix_attempts_exhausted",
                "subtask_id": subtask.id,
                "attempts": state["max_attempts"],
                "last_feedback": state.get("feedback"),
                "code": state.get("code"),
            })
            if isinstance(decision, dict) and decision.get("retry") and decision.get("guidance"):
                _log_event(db, run.id, subtask.id, "system", "human_guidance_provided",
                           {"guidance": decision["guidance"]})
                # grants exactly one more Coder attempt using their guidance as feedback
                return {"feedback": decision["guidance"], "attempt": state["attempt"] - 1, "outcome": None}

        _log_event(db, run.id, subtask.id, "system", "max_attempts_reached",
                   {"attempts": state["max_attempts"]})
        return {"outcome": "needs_human_review"}

    def success_node(state: SubtaskFixLoopState) -> dict:
        return {"outcome": "passed"}

    def route_after_review(state: SubtaskFixLoopState) -> str:
        if state["approved"]:
            return "success"
        return "code" if state["attempt"] < state["max_attempts"] else "give_up"

    def route_after_give_up(state: SubtaskFixLoopState) -> str:
        return "code" if state.get("outcome") is None else "end"

    builder = StateGraph(SubtaskFixLoopState)
    builder.add_node("code", code_node)
    builder.add_node("success", success_node)
    builder.add_edge(START, "code")

    if include_review:
        builder.add_node("review", review_node)
        builder.add_node("give_up", give_up_node)
        builder.add_edge("code", "review")
        builder.add_conditional_edges("review", route_after_review, {"success": "success", "code": "code", "give_up": "give_up"})
        builder.add_conditional_edges("give_up", route_after_give_up, {"code": "code", "end": END})
    else:
        # simple route: the Coder's own validation gate IS the check
        builder.add_edge("code", "success")

    builder.add_edge("success", END)

    return builder.compile(checkpointer=checkpointer)


def run_subtask_pipeline(db: Session, run: Run, subtask: Subtask) -> None:
    """ReAct-Coder (tests itself via tools) -> Review (skipped for simple runs),
    with a shared fix-loop budget."""
    task = db.query(Task).filter(Task.id == run.task_id).first() if run.task_id else None
    task_workspace_dir = task_manager.task_dir(task) if task else settings.OUTPUT_DIR
    deliverable = _run_deliverable(db, run)
    include_review = run.complexity != "simple"
    initial_state = {
        "task_description": _coder_task_brief(run, subtask, deliverable),
        "repo_id": run.repo_id,
        "task_workspace_dir": task_workspace_dir,
        "feedback": None,
        "attempt": 0,
        "max_attempts": settings.MAX_FIX_ATTEMPTS,
        "filename": None,
        "code": None,
        "files_changed": [],
        "test_code": None,
        "approved": None,
        "issues": [],
        "outcome": None,
    }

    with _get_checkpointer() as checkpointer:
        graph = _build_subtask_graph(db, run, subtask, checkpointer=checkpointer,
                                     include_review=include_review)
        invoke_kwargs = {}
        if checkpointer is not None:
            invoke_kwargs["config"] = {"configurable": {"thread_id": subtask.id}}
        final_state = graph.invoke(initial_state, **invoke_kwargs)

    if "__interrupt__" in final_state:
        subtask.status = "awaiting_guidance"
    else:
        subtask.status = final_state["outcome"]
    db.commit()


def resume_subtask_with_guidance(db: Session, run: Run, subtask: Subtask, retry: bool, guidance: str | None = None) -> None:
    """
    Resumes a subtask paused at subtask.status == "awaiting_guidance" after
    exhausting its fix-loop attempts. retry=True + guidance grants exactly one
    more Coder attempt using that guidance as feedback; retry=False confirms
    giving up (status becomes "needs_human_review", the old automatic outcome).

    Unlike every other checkpointer interaction in this file, this does NOT
    gracefully degrade if Postgres is unreachable — a human explicitly acted,
    and silently losing that action would be worse than a clear error.
    """
    from langgraph.checkpoint.postgres import PostgresSaver
    from langgraph.types import Command

    with PostgresSaver.from_conn_string(settings.DATABASE_URL_LIBPQ) as checkpointer:
        checkpointer.setup()
        graph = _build_subtask_graph(db, run, subtask, checkpointer=checkpointer,
                                     include_review=run.complexity != "simple")
        config = {"configurable": {"thread_id": subtask.id}}
        resume_value = {"retry": True, "guidance": guidance} if retry else {"retry": False}
        final_state = graph.invoke(Command(resume=resume_value), config=config)

    if "__interrupt__" in final_state:
        subtask.status = "awaiting_guidance"  # hit the limit again, needs another round of guidance
    else:
        subtask.status = final_state["outcome"]
    db.commit()


def _topological_order(subtasks: list[Subtask]) -> list[Subtask]:
    """
    Kahn's algorithm — real topological sort, stdlib only. Same external
    behavior as the loop it replaces:
      - a subtask whose depends_on references an id outside this run's
        subtask set is never resolvable and is left out of the returned
        order (exactly like the old loop, where such an id could never
        enter `completed_ids`)
      - a cycle likewise leaves the involved subtasks out of the order
      - both cases are logged as an error, same as before

    Dependents are unlocked once their dependency has been *processed*
    (reached a terminal subtask status), not only once it *passed* —
    matching the original loop, which didn't check status before adding an
    id to completed_ids.
    """
    by_id = {st.id: st for st in subtasks}
    in_degree = {st.id: 0 for st in subtasks}
    dependents: dict[str, list[str]] = {st.id: [] for st in subtasks}

    for st in subtasks:
        for dep_id in (st.depends_on or []):
            if dep_id in by_id:
                in_degree[st.id] += 1
                dependents[dep_id].append(st.id)
            else:
                # references a subtask outside this run — can never be satisfied,
                # so this subtask can never reach in_degree 0 (matches the old
                # loop's behavior of blocking it forever)
                in_degree[st.id] += 1

    queue = deque(st_id for st_id, deg in in_degree.items() if deg == 0)
    order: list[Subtask] = []
    while queue:
        st_id = queue.popleft()
        order.append(by_id[st_id])
        for dependent_id in dependents[st_id]:
            in_degree[dependent_id] -= 1
            if in_degree[dependent_id] == 0:
                queue.append(dependent_id)

    if len(order) != len(subtasks):
        unresolved = [st.id for st in subtasks if st not in order]
        logger.error("Could not resolve subtask dependency order (circular or unresolvable): %s", unresolved)

    return order


def _topological_levels(subtasks: list[Subtask]) -> list[list[Subtask]]:
    """
    Same Kahn's-algorithm dependency resolution as _topological_order, but
    grouped into LEVELS: every subtask in a level has all its dependencies
    satisfied once every earlier level has finished, so subtasks within one
    level have no dependency relationship to each other and can run
    concurrently. Same unresolvable/circular handling and logging as
    _topological_order — see tests/test_topological_order.py for the shared
    dependency-resolution semantics, and tests/test_parallel_execution.py for
    level-grouping specifically.
    """
    by_id = {st.id: st for st in subtasks}
    in_degree = {st.id: 0 for st in subtasks}
    dependents: dict[str, list[str]] = {st.id: [] for st in subtasks}

    for st in subtasks:
        for dep_id in (st.depends_on or []):
            if dep_id in by_id:
                in_degree[st.id] += 1
                dependents[dep_id].append(st.id)
            else:
                in_degree[st.id] += 1  # unresolvable — matches _topological_order's "blocks forever"

    levels: list[list[Subtask]] = []
    current_ids = [st_id for st_id, deg in in_degree.items() if deg == 0]
    processed: set[str] = set()

    while current_ids:
        levels.append([by_id[st_id] for st_id in current_ids])
        processed.update(current_ids)
        next_ids = []
        for st_id in current_ids:
            for dependent_id in dependents[st_id]:
                in_degree[dependent_id] -= 1
                if in_degree[dependent_id] == 0:
                    next_ids.append(dependent_id)
        current_ids = next_ids

    if len(processed) != len(subtasks):
        unresolved = [st.id for st in subtasks if st.id not in processed]
        logger.error("Could not resolve subtask dependency order (circular or unresolvable): %s", unresolved)

    return levels


def _run_subtask_in_new_session(run_id: str, subtask_id: str) -> None:
    """
    Worker-thread entrypoint for parallel subtask execution. Opens its OWN DB
    session and re-fetches run/subtask by id rather than reusing ORM objects
    from a different thread's session — SQLAlchemy Sessions are not
    thread-safe to share, and an ORM object loaded in one session can't
    safely be used from another.
    """
    from devsquad.db.database import SessionLocal
    thread_db = SessionLocal()
    try:
        thread_run = thread_db.query(Run).filter(Run.id == run_id).first()
        thread_subtask = thread_db.query(Subtask).filter(Subtask.id == subtask_id).first()
        if thread_run and thread_subtask:
            run_subtask_pipeline(thread_db, thread_run, thread_subtask)
    finally:
        thread_db.close()


def run_full_pipeline(db: Session, run: Run) -> None:
    """
    Synchronous end-to-end run. See execute_pipeline() below for the
    queued/background version.

    UPDATE — parallel execution: subtasks with no dependency relationship to
    each other (same level in _topological_levels) now run CONCURRENTLY via
    a thread pool (settings.SUBTASK_PARALLELISM, default 3), each in its own
    DB session. Subtasks that depend on each other still run in strict order
    across levels — this only parallelizes work that was already independent,
    it doesn't change what depends on what. Set SUBTASK_PARALLELISM=1 to
    restore the old fully-sequential behavior.

    UPDATE — bounded timeout: every subtask (including a single-subtask level
    — the common case for a simple prompt, and the one this previously had
    NO timeout protection on at all) now runs through the thread pool with
    settings.SUBTASK_TIMEOUT_SECONDS enforced via future.result(timeout=...).
    This is defense-in-depth on top of the real fix (LLM_REQUEST_TIMEOUT_SECONDS
    in llm_gateway/client.py, replacing the OpenAI SDK's 600s-per-attempt
    default that had no explicit override) — should rarely trigger now, but
    means a run genuinely cannot hang forever even if something unexpected
    blocks.

    UPDATE — candidate workspace: before any coding starts, the run's git
    branch is created and CHECKED OUT in the task's directory (see
    git_ops.begin_run_branch). Agents write real files there as they work —
    the user can watch the workspace change live — and the result is committed
    on the branch when the run finishes. Approval merges the branch into main;
    rejection discards it and restores the approved state. A per-task lock
    serializes runs that target the same task, since a git repo has exactly
    one working tree.
    """
    task, subtasks = run_routing(db, run)
    task_path = task_manager.task_dir(task)
    task_lock = _get_task_lock(task.id)

    with task_lock:
        branch_name = None
        try:
            branch_name = git_ops.begin_run_branch(run.id, task_path)
            _log_event(db, run.id, None, "system", "workspace_ready",
                       {"branch": branch_name, "project_slug": task.slug})
        except Exception as exc:  # noqa: BLE001 - git is best-effort; coding can still proceed on the plain directory
            logger.warning("Could not prepare candidate workspace branch for run %s: %s", run.id, exc)
            _log_event(db, run.id, None, "system", "workspace_branch_failed", {"error": str(exc)})

        _run_all_levels(db, run, subtasks)

        # Commit whatever the run produced on its branch so it survives the
        # working tree moving on (e.g. another run for this task starting),
        # and so the diff endpoint can show branch-vs-main.
        if branch_name:
            try:
                commit_sha = git_ops.commit_all(task_path, f"DevSquad candidate: {run.feature_request[:72]}")
                if commit_sha:
                    _log_event(db, run.id, None, "system", "candidate_committed",
                               {"branch": branch_name, "commit_sha": commit_sha,
                                "project_slug": task.slug})
            except Exception as exc:  # noqa: BLE001
                logger.warning("Could not commit candidate work for run %s: %s", run.id, exc)
                _log_event(db, run.id, None, "system", "candidate_commit_failed", {"error": str(exc)})

    db.expire_all()  # other sessions committed changes to these rows — drop this session's stale cache
    all_subtasks = db.query(Subtask).filter(Subtask.run_id == run.id).all()
    if all(s.status == "passed" for s in all_subtasks):
        run.status = "awaiting_approval"
    else:
        run.status = "needs_human_review"
    db.commit()


def _run_all_levels(db: Session, run: Run, subtasks: list[Subtask]) -> None:
    """Dependency-ordered (level-parallel) execution of all subtasks — the loop
    body of run_full_pipeline, unchanged in behavior, extracted for clarity."""
    levels = _topological_levels(subtasks)

    for level in levels:
        max_workers = min(settings.SUBTASK_PARALLELISM, len(level))
        pool = ThreadPoolExecutor(max_workers=max_workers)
        try:
            future_to_subtask = {
                pool.submit(_run_subtask_in_new_session, run.id, st.id): st for st in level
            }
            try:
                # timeout must be on as_completed() itself, not just future.result()
                # afterward — as_completed() blocks until a future is ALREADY done
                # before yielding it, so a .result(timeout=...) applied after that
                # point can never actually fire (the result is already sitting
                # there). This bounds the whole level's wait, not each subtask
                # with an independent clock — simpler and still gives the real
                # guarantee that matters: this level cannot hang forever.
                for future in as_completed(future_to_subtask, timeout=settings.SUBTASK_TIMEOUT_SECONDS):
                    future.result()  # already completed; re-raises any worker-thread exception
            except FuturesTimeoutError:
                stuck = [st for future, st in future_to_subtask.items() if not future.done()]
                logger.error(
                    "Run %s: %d subtask(s) exceeded SUBTASK_TIMEOUT_SECONDS=%s — "
                    "marking needs_human_review and continuing: %s",
                    run.id, len(stuck), settings.SUBTASK_TIMEOUT_SECONDS, [st.id for st in stuck],
                )
                from devsquad.db.database import SessionLocal
                cleanup_db = SessionLocal()
                try:
                    for st in stuck:
                        row = cleanup_db.query(Subtask).filter(Subtask.id == st.id).first()
                        if row and row.status not in ("passed", "needs_human_review", "awaiting_guidance"):
                            row.status = "needs_human_review"
                    cleanup_db.commit()
                finally:
                    cleanup_db.close()
        finally:
            # wait=False is deliberate: Python cannot forcibly kill a thread, so if
            # something is genuinely hung, waiting here would defeat the entire
            # point of the timeout above — we've already given up on it and
            # marked it accordingly; don't block the whole pipeline again on the
            # same stuck worker just to tidy up the pool.
            pool.shutdown(wait=False)


def execute_pipeline(run_id: str) -> None:
    """
    Opens its own DB session and runs the full pipeline for one run, catching
    and recording any failure as run.status = "failed_llm_error" rather than
    letting an exception vanish silently. This is the actual task body run
    either by FastAPI's BackgroundTasks (settings.TASK_QUEUE="background",
    the default) or by a Celery worker (settings.TASK_QUEUE="celery") — see
    devsquad/celery_app.py and api/main.py's POST /tasks handler for how each
    path invokes this. Moved here unchanged from api/main.py's
    `_execute_pipeline` so both paths share one implementation.
    """
    from devsquad.db.database import SessionLocal
    db = SessionLocal()
    try:
        run = db.query(Run).filter(Run.id == run_id).first()
        if run:
            with observability.span("devsquad-run", input=run.feature_request,
                                    metadata={"run_id": run_id}) as obs_span:
                run_full_pipeline(db, run)
                if obs_span:
                    obs_span.update(output={"status": run.status, "complexity": run.complexity})
    except Exception:
        logger.exception("Pipeline failed for run %s", run_id)
        run = db.query(Run).filter(Run.id == run_id).first()
        if run:
            run.status = "failed_llm_error"
            db.commit()
    finally:
        db.close()
        observability.flush()
