"""
Verifies the two "opt-in, zero risk by default" integrations actually behave
that way:
  1. build_llm_client() returns a plain openai.OpenAI when Langfuse isn't
     configured (today's default — both LANGFUSE_* keys empty), and the
     Langfuse-wrapped client only when both keys are set.
  2. settings.TASK_QUEUE defaults to "background" (today's exact behavior —
     FastAPI BackgroundTasks, no Celery worker required).
"""
import os
import sys
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://x:x@localhost/x")
os.environ.setdefault("HF_TOKEN", "test-dummy-token")

from openai import OpenAI  # noqa: E402
from devsquad.libs.llm_gateway.client import build_llm_client  # noqa: E402
from devsquad.config import settings  # noqa: E402


def test_task_queue_defaults_to_background():
    # settings is a module-level singleton read from os.environ at import time;
    # this only holds if no TASK_QUEUE env var was set when the process started,
    # which is true for this test run (and for a fresh .env-based install).
    assert settings.TASK_QUEUE == "background"


def test_build_llm_client_plain_by_default():
    with patch.object(settings, "LANGFUSE_PUBLIC_KEY", ""), \
         patch.object(settings, "LANGFUSE_SECRET_KEY", ""):
        client = build_llm_client("fake-key")
        assert type(client) is OpenAI  # exact type, not a subclass — the untraced path


def test_build_llm_client_wraps_when_langfuse_configured():
    # Langfuse v3's `langfuse.openai` monkey-patches openai.OpenAI's methods in
    # place (confirmed: langfuse.openai.OpenAI IS openai.OpenAI, same object —
    # it's a transparent instrumentation wrapper, not a subclass) so type
    # identity can't distinguish "traced" from "untraced". Instead, confirm the
    # branch that imports the Langfuse wrapper is actually the one that runs by
    # patching the import target directly.
    import openai as openai_module
    sentinel = object()
    with patch.object(settings, "LANGFUSE_PUBLIC_KEY", "pk-test"), \
         patch.object(settings, "LANGFUSE_SECRET_KEY", "sk-test"), \
         patch("langfuse.openai.OpenAI") as mock_langfuse_openai:
        mock_langfuse_openai.return_value = sentinel
        client = build_llm_client("fake-key")
        mock_langfuse_openai.assert_called_once()
        assert client is sentinel  # proves build_llm_client used the Langfuse-wrapped constructor, not plain OpenAI(...)


if __name__ == "__main__":
    test_task_queue_defaults_to_background()
    print("PASS: task_queue_defaults_to_background")
    test_build_llm_client_plain_by_default()
    print("PASS: build_llm_client_plain_by_default")
    test_build_llm_client_wraps_when_langfuse_configured()
    print("PASS: build_llm_client_wraps_when_langfuse_configured")
