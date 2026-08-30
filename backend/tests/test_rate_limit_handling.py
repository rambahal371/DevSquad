"""
Rate-limit handling in the LLM gateway: parsing Groq's suggested-wait
formats and failing fast (instead of stalling the run) when the provider
reports a quota exhausted on a daily/hourly scale.

Regression for a real incident: Groq tokens-per-DAY exhaustion returns
"try again in 14m59.424s", which the old seconds-only regex failed to
parse — the client blindly retried every 15s until the subtask timed out.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://x:x@localhost/x")
os.environ.setdefault("HF_TOKEN", "test-dummy-token")

from devsquad.libs.llm_gateway import client as llm_client  # noqa: E402


def test_parse_retry_after_plain_seconds():
    wait = llm_client._parse_retry_after(Exception("Please try again in 11.475s."))
    assert wait == pytest.approx(12.475)  # +1s buffer


def test_parse_retry_after_minutes_and_seconds():
    wait = llm_client._parse_retry_after(Exception("Please try again in 14m59.424s."))
    assert wait == pytest.approx(14 * 60 + 59.424 + 1.0)


def test_parse_retry_after_hours_minutes_seconds():
    wait = llm_client._parse_retry_after(Exception("Please try again in 1h2m3s."))
    assert wait == pytest.approx(3600 + 120 + 3 + 1.0)


def test_parse_retry_after_unparseable_returns_none():
    assert llm_client._parse_retry_after(Exception("nope")) is None


def test_wait_for_rate_limit_fails_fast_on_quota_exhaustion():
    with pytest.raises(llm_client.LLMCallFailed, match="quota exhausted"):
        llm_client._wait_for_rate_limit(Exception("Please try again in 14m59.424s."))


def test_wait_for_rate_limit_sleeps_for_short_waits(monkeypatch):
    slept = []
    monkeypatch.setattr(llm_client.time, "sleep", lambda s: slept.append(s))
    llm_client._wait_for_rate_limit(Exception("Please try again in 2.5s."))
    assert slept == [pytest.approx(3.5)]
