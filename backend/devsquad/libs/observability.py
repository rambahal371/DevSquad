"""
LangFuse tracing helpers.

Everything here is a strict NO-OP unless both LANGFUSE_PUBLIC_KEY and
LANGFUSE_SECRET_KEY are set — same graceful-degradation pattern as RAG and
checkpointing. When active:

  - execute_pipeline opens one trace-root span per run,
  - the Router / Coder / Reviewer nodes open child spans,
  - raw LLM calls are captured automatically by the langfuse.openai drop-in
    wrapper in llm_gateway/client.py (generations attach to whatever span is
    current on the calling thread),
  - flush() at the end of every run pushes buffered events out.

Setup: add to backend/.env and restart the API —
    LANGFUSE_PUBLIC_KEY=pk-lf-...
    LANGFUSE_SECRET_KEY=sk-lf-...
    LANGFUSE_HOST=https://cloud.langfuse.com   (or your self-hosted URL)
Verify by submitting a run and opening Traces in the LangFuse dashboard.
"""
import logging
from contextlib import contextmanager

from devsquad.config import settings

logger = logging.getLogger("devsquad.observability")

_client = None
_client_checked = False


def langfuse_enabled() -> bool:
    return bool(settings.LANGFUSE_PUBLIC_KEY and settings.LANGFUSE_SECRET_KEY)


def _get_client():
    """Lazily construct the singleton Langfuse client (explicit keys + host —
    not just env-var luck). Returns None when disabled or on failure."""
    global _client, _client_checked
    if not langfuse_enabled():
        return None
    if _client_checked:
        return _client
    _client_checked = True
    try:
        from langfuse import Langfuse
        kwargs = {
            "public_key": settings.LANGFUSE_PUBLIC_KEY,
            "secret_key": settings.LANGFUSE_SECRET_KEY,
        }
        if settings.LANGFUSE_HOST:
            kwargs["host"] = settings.LANGFUSE_HOST
        _client = Langfuse(**kwargs)
        logger.info("LangFuse tracing ACTIVE (host=%s)", settings.LANGFUSE_HOST or "default")
    except Exception as exc:  # noqa: BLE001 - observability must never break the pipeline
        logger.warning("LangFuse client init failed — tracing disabled: %s", exc)
        _client = None
    return _client


@contextmanager
def span(name: str, input=None, metadata: dict | None = None):
    """Context manager for a LangFuse span; yields the span (or None when
    tracing is off) so callers can `if s: s.update(output=...)`."""
    client = _get_client()
    if client is None:
        yield None
        return
    cm = None
    entered = None
    try:
        cm = client.start_as_current_span(name=name, input=input, metadata=metadata or {})
        entered = cm.__enter__()
    except Exception as exc:  # noqa: BLE001
        logger.warning("LangFuse span %r failed to start: %s", name, exc)
        yield None
        return
    try:
        yield entered
    finally:
        try:
            cm.__exit__(None, None, None)
        except Exception:  # noqa: BLE001
            pass


def flush() -> None:
    client = _get_client()
    if client is None:
        return
    try:
        client.flush()
    except Exception as exc:  # noqa: BLE001
        logger.warning("LangFuse flush failed: %s", exc)
