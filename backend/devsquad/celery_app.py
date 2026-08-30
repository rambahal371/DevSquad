"""
Celery app + task for running the DevSquad pipeline out-of-process.

OPT-IN, not default: only used when settings.TASK_QUEUE == "celery". The
default remains "background" (FastAPI BackgroundTasks) — today's exact
behavior, unchanged, no worker process needed.

To actually use this:
  1. Set TASK_QUEUE=celery and REDIS_URL=redis://localhost:6379/0 (or your
     real Redis) in .env — docker-compose.yml already runs a redis service.
  2. Run a worker alongside the API server:
       celery -A devsquad.celery_app worker --loglevel=info

Without a running worker, POST /tasks will still return 202 with a run_id
(the run row is created either way), but the task sits queued in Redis and
the run stays at status="planning" forever — there's nothing to consume it.

Verified in this sandbox: the Celery app object builds and the task
registers under its name (`devsquad.run_pipeline`) without errors. NOT
verified against a live Redis broker or an actual worker process consuming
a queued task — no network access to a Redis instance from the environment
this was written in.
"""
from celery import Celery

from devsquad.config import settings
from devsquad.orchestrator.graph import execute_pipeline

celery_app = Celery("devsquad", broker=settings.REDIS_URL, backend=settings.REDIS_URL)


@celery_app.task(name="devsquad.run_pipeline")
def run_pipeline_task(run_id: str) -> None:
    execute_pipeline(run_id)
