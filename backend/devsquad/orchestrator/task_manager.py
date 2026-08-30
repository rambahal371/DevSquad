"""
Task management: resolves a feature_request to either an EXISTING Task (a
follow-up prompt continuing prior work — "fix the bug in auth.py", "add JWT
to this project") or a NEW one, and manages the task_NNN_<slug> folder
naming/numbering under settings.OUTPUT_DIR.

settings.OUTPUT_DIR ("./output" by default) is the persistent workspace for
ALL generated projects — completely separate from devsquad/ (the agent's own
source code), so generated-code changes can never touch the agent itself.
Each task gets its own independent git repo (see git_ops.py's module
docstring for why) at output/task_NNN_<slug>/.
"""
import logging
import os
import re

from sqlalchemy.orm import Session

from devsquad.config import settings
from devsquad.db.models import Task
from devsquad.libs.llm_gateway.client import call_reasoner, parse_structured
from devsquad.libs.llm_gateway.schemas import TaskResolutionSchema

logger = logging.getLogger("devsquad.task_manager")

SYSTEM_PROMPT = """You decide whether a new coding request continues an existing project or starts \
a new one. Given the request and a list of existing projects (each with a slug and a short \
description), decide: if the request clearly refers to, fixes, or extends one of the existing \
projects (mentions a file that's plausibly part of it, says "this project"/"the app", or is an \
obvious continuation of its stated purpose), return \
{"action": "continue", "task_slug": "<the existing slug, copied EXACTLY as given>"}. If it \
describes an unrelated new project, or there are no existing projects listed, return \
{"action": "new", "slug_hint": "<2-4 lowercase words, underscore separated, e.g. 'fastapi_login'>"}. \
Return ONLY the JSON object, no explanations, no markdown fences."""


def _slugify(text: str) -> str:
    text = text.lower().strip()
    text = re.sub(r"[^a-z0-9]+", "_", text)
    text = re.sub(r"_+", "_", text).strip("_")
    words = [w for w in text.split("_") if w][:4]  # keep it short — 2-4 words
    return "_".join(words) or "task"


def _next_task_number() -> int:
    """
    Derived from the FILESYSTEM, not the database — output/ is the source of
    truth for what task folders actually exist. A task folder that exists on
    disk (e.g. from a previous session, or created by hand) is respected
    even if, for whatever reason, its DB row is missing — numbering never
    collides with something that's actually there.
    """
    if not os.path.isdir(settings.OUTPUT_DIR):
        return 1
    highest = 0
    for name in os.listdir(settings.OUTPUT_DIR):
        m = re.match(r"task_(\d+)_", name)
        if m:
            highest = max(highest, int(m.group(1)))
    return highest + 1


def task_dir(task: Task) -> str:
    return os.path.join(settings.OUTPUT_DIR, task.slug)


def _create_task(db: Session, feature_request: str, name_hint: str) -> Task:
    number = _next_task_number()
    name = _slugify(name_hint)
    slug = f"task_{number:03d}_{name}"
    task = Task(slug=slug, name=name, description=feature_request)
    db.add(task)
    db.flush()  # populate task.id without committing yet — caller controls the transaction boundary
    os.makedirs(task_dir(task), exist_ok=True)
    logger.info("Created new task %s at %s", slug, task_dir(task))
    return task


def create_task(db: Session, feature_request: str, name_hint: str) -> Task:
    """Public task creation for callers that have already decided a new task is
    needed (the Router path) — no LLM call involved."""
    return _create_task(db, feature_request, name_hint)


def resolve_task(db: Session, feature_request: str, explicit_task_id: str | None = None) -> Task:
    """
    Returns the Task this run should work in, creating a new one if needed.

    explicit_task_id, if given, always wins — the caller (e.g. a frontend
    task picker) knows best and this skips the LLM call entirely. Otherwise,
    an LLM call decides continue-vs-new against the list of existing tasks'
    slugs + descriptions. With zero existing tasks, always creates a new one
    (no LLM call needed — there's nothing to possibly continue).
    """
    if explicit_task_id:
        task = db.query(Task).filter(Task.id == explicit_task_id).first()
        if task:
            return task
        logger.warning("explicit_task_id=%r not found; falling back to automatic resolution.", explicit_task_id)

    existing = db.query(Task).order_by(Task.created_at).all()
    if not existing:
        return _create_task(db, feature_request, feature_request)

    listing = "\n".join(f"- slug: {t.slug} — {t.description[:150]}" for t in existing)
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": f"New request: {feature_request}\n\nExisting projects:\n{listing}"},
    ]
    result = call_reasoner(messages)
    try:
        decision = parse_structured(result.text, TaskResolutionSchema)
    except ValueError:
        logger.warning("Task resolution response didn't parse; defaulting to a new task.")
        return _create_task(db, feature_request, feature_request)

    if decision.action == "continue" and decision.task_slug:
        match = next((t for t in existing if t.slug == decision.task_slug), None)
        if match:
            logger.info("Task resolver: continuing existing task %s", match.slug)
            return match
        logger.warning("Task resolver referenced unknown slug %r; creating a new task instead.",
                        decision.task_slug)

    return _create_task(db, feature_request, decision.slug_hint or feature_request)
