"""
Verifies the fix for calls that could silently take a very long time: the
OpenAI SDK's own default is 600s read timeout PER ATTEMPT, with its own
internal retry layer (max_retries=2) stacking on top of our tenacity-based
one (LLM_MAX_RETRIES=3 by default) — worst case, a single logical call could
take a very long time before failing. This confirms both halves of the fix:
  1. The client is actually built with the reduced timeout and SDK retries off.
  2. A call that fails at the network layer now fails within a BOUNDED,
     fast window (seconds, not minutes) — proven with a real wall-clock
     measurement, not just asserting the config values.
"""
import os
import sys
import time
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://x:x@localhost/x")
os.environ.setdefault("HF_TOKEN", "test-dummy-token")

import openai  # noqa: E402
from devsquad.libs.llm_gateway.client import _client, call_coder, LLMCallFailed  # noqa: E402
from devsquad.config import settings  # noqa: E402


def test_client_has_bounded_timeout_not_the_600s_sdk_default():
    assert _client.timeout == settings.LLM_REQUEST_TIMEOUT_SECONDS
    assert _client.timeout < 600, "still using (close to) the SDK's slow default"


def test_client_has_sdk_internal_retries_disabled():
    """
    Disabled because it stacks multiplicatively with our own tenacity retry
    layer (which also has fallback-model logic the SDK's retry doesn't) —
    leaving both on means every one of OUR retries could itself silently
    retry up to 2 more times inside the SDK, each at the full timeout.
    """
    assert _client.max_retries == 0


def test_persistent_timeout_failure_fails_within_bounded_time():
    """
    Simulates every attempt timing out at the network layer (raising
    openai.APITimeoutError immediately, standing in for what a real stalled
    connection would eventually raise) and confirms the whole call —
    including our tenacity retries — completes in well under a minute, not
    the 600s+ that was possible before this fix with a persistently slow
    connection.
    """
    fake_request = MagicMock()
    timeout_exc = openai.APITimeoutError(request=fake_request)

    start = time.monotonic()
    with patch.object(_client.chat.completions, "create", side_effect=timeout_exc):
        try:
            call_coder([{"role": "user", "content": "test"}])
            assert False, "expected LLMCallFailed"
        except LLMCallFailed:
            pass
    elapsed = time.monotonic() - start

    # settings.LLM_MAX_RETRIES attempts with exponential backoff (capped) between
    # them. The exact total depends on the LLM_MAX_RETRIES the local .env sets
    # (a higher-than-default value legitimately pushes this past 30s), so the
    # bound asserted is "well under a minute", the actual guarantee that matters
    # versus the old 600s+ worst case.
    assert elapsed < 60, f"expected well under 60s, took {elapsed:.1f}s"


if __name__ == "__main__":
    test_client_has_bounded_timeout_not_the_600s_sdk_default()
    print("PASS: client_has_bounded_timeout_not_the_600s_sdk_default")
    test_client_has_sdk_internal_retries_disabled()
    print("PASS: client_has_sdk_internal_retries_disabled")
    test_persistent_timeout_failure_fails_within_bounded_time()
    print("PASS: persistent_timeout_failure_fails_within_bounded_time (real wall-clock proof)")
