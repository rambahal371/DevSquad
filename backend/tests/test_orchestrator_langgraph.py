"""
Verifies the restructured run_subtask_pipeline (ReAct-Coder -> Review, no
separate Test node — testing is now a tool the Coder calls on itself)
against the key behavioral paths:

1. Coder writes a file, validates it, finishes; review approves -> passed, 1 outer attempt.
2. Review rejects once, coder retries, review approves second time -> passed, 2 outer attempts.
3. Coder's OWN internal loop: run_tests fails once, coder retries, run_tests
   passes, then finishes — all within ONE outer attempt.
4. Every outer attempt gets rejected by Review until MAX_FIX_ATTEMPTS is
   exhausted -> needs_human_review.
5. Coder never calls finish() within its iteration budget -> raises ValueError.
6. NEW — simple complexity route: the Reviewer is skipped entirely; the
   Coder's own validation gate is the check.

Mocks call_coder_with_tools (native tool-calling) and call_reasoner
(Reviewer) plus the workspace sandbox call the run_tests tool makes
internally. Zero network/DB required. The Coder writes REAL files into a
temp OUTPUT_DIR (the candidate-workspace contract).
"""
import json
import os
import sys
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://x:x@localhost/x")
os.environ.setdefault("HF_TOKEN", "test-dummy-token")

from devsquad.libs.llm_gateway.client import LLMResult, LLMToolResult, ToolCall  # noqa: E402
from devsquad.libs.sandbox.executor import SandboxResult  # noqa: E402
from devsquad.orchestrator.graph import run_subtask_pipeline, settings  # noqa: E402


def _review_result(text: str) -> LLMResult:
    return LLMResult(text=text, tokens_used=10, duration_ms=5)


def _tool_call(name: str, arguments: dict, call_id: str = "call_1") -> LLMToolResult:
    args_json = json.dumps(arguments)
    return LLMToolResult(
        tool_calls=[ToolCall(id=call_id, name=name, arguments=args_json)],
        content=None,
        assistant_message={"role": "assistant", "content": None, "tool_calls": [
            {"id": call_id, "type": "function", "function": {"name": name, "arguments": args_json}},
        ]},
        tokens_used=10, duration_ms=5,
    )


class FakeDB:
    def __init__(self):
        self.added, self.commits = [], 0

    def add(self, obj):
        self.added.append(obj)

    def commit(self):
        self.commits += 1


@dataclass
class FakeRun:
    id: str = "run-1"
    repo_id: str | None = None
    task_id: str | None = None
    feature_request: str = "do the thing"
    complexity: str | None = "medium"


@dataclass
class FakeSubtask:
    id: str = "subtask-1"
    description: str = "do the thing"
    status: str = "pending"
    attempt_count: int = 0
    target_files: list = field(default_factory=list)
    generated_filename: str | None = None
    generated_code: str | None = None


WRITE_CALL = _tool_call("write_file", {"filename": "solution.py", "code": "def f(): return 1"})
RUN_TESTS_CALL = _tool_call("run_tests", {"test_code": "from solution import f\ndef test_f(): assert f() == 1"})
FINISH_CALL = _tool_call("finish", {"summary": "wrote solution.py, tests pass"})
REVIEW_APPROVED = "{\"approved\": true, \"issues\": []}"
REVIEW_REJECTED = "{\"approved\": false, \"issues\": [\"missing input validation\"]}"


@contextmanager
def _no_checkpointer():
    """Deterministic no-checkpointer path regardless of whether a live
    Postgres happens to be reachable on the machine running the tests."""
    yield None


def _sandbox_ok(ok: bool) -> SandboxResult:
    return SandboxResult(success=ok, stdout="", stderr="", exit_code=0 if ok else 1,
                         timed_out=False, mode="subprocess")


def _run_case(coder_tool_calls, sandbox_results, review_side_effect, max_attempts=3,
              complexity="medium"):
    db, run, subtask = FakeDB(), FakeRun(complexity=complexity), FakeSubtask()
    settings.MAX_FIX_ATTEMPTS = max_attempts
    with tempfile.TemporaryDirectory() as tmp, \
         patch.object(settings, "OUTPUT_DIR", tmp), \
         patch("devsquad.orchestrator.graph._get_checkpointer", side_effect=_no_checkpointer), \
         patch("devsquad.libs.agents.coder_agent.call_coder_with_tools") as mock_coder, \
         patch("devsquad.libs.agents.reviewer_agent.call_reasoner") as mock_review, \
         patch("devsquad.libs.agents.tools.run_in_workspace") as mock_sandbox:
        mock_coder.side_effect = coder_tool_calls
        mock_review.side_effect = [_review_result(t) for t in review_side_effect]
        mock_sandbox.side_effect = [_sandbox_ok(ok) for ok in sandbox_results]
        run_subtask_pipeline(db, run, subtask)
        review_calls = mock_review.call_count
    return subtask, review_calls


def test_passes_on_first_attempt():
    subtask, _ = _run_case(
        coder_tool_calls=[WRITE_CALL, RUN_TESTS_CALL, FINISH_CALL],
        sandbox_results=[True],
        review_side_effect=[REVIEW_APPROVED],
    )
    assert subtask.status == "passed"
    assert subtask.attempt_count == 1
    assert subtask.generated_filename == "solution.py"
    assert subtask.generated_code == "def f(): return 1"  # read back from the real workspace file


def test_passes_after_review_rejection_then_approval():
    subtask, _ = _run_case(
        coder_tool_calls=[WRITE_CALL, RUN_TESTS_CALL, FINISH_CALL] * 2,
        sandbox_results=[True, True],
        review_side_effect=[REVIEW_REJECTED, REVIEW_APPROVED],
    )
    assert subtask.status == "passed"
    assert subtask.attempt_count == 2


def test_internal_test_failure_retried_within_one_outer_attempt():
    """The new architecture's version of 'a test failure triggers a retry' —
    it happens inside the Coder's own tool loop, not as a separate outer node."""
    subtask, _ = _run_case(
        coder_tool_calls=[WRITE_CALL, RUN_TESTS_CALL, RUN_TESTS_CALL, FINISH_CALL],
        sandbox_results=[False, True],
        review_side_effect=[REVIEW_APPROVED],
    )
    assert subtask.status == "passed"
    assert subtask.attempt_count == 1


def test_exhausts_attempts_needs_human_review():
    subtask, _ = _run_case(
        coder_tool_calls=[WRITE_CALL, RUN_TESTS_CALL, FINISH_CALL] * 3,
        sandbox_results=[True, True, True],
        review_side_effect=[REVIEW_REJECTED, REVIEW_REJECTED, REVIEW_REJECTED],
        max_attempts=3,
    )
    assert subtask.status == "needs_human_review"
    assert subtask.attempt_count == 3


def test_simple_complexity_skips_reviewer_entirely():
    """The complexity router's 'simple' path: one coder pass, no Reviewer LLM
    call at all — the Coder's own validation gate (tests/program must pass
    after the last write) is the check."""
    subtask, review_calls = _run_case(
        coder_tool_calls=[WRITE_CALL, RUN_TESTS_CALL, FINISH_CALL],
        sandbox_results=[True],
        review_side_effect=[],  # would raise StopIteration if the Reviewer were called
        complexity="simple",
    )
    assert subtask.status == "passed"
    assert subtask.attempt_count == 1
    assert review_calls == 0


def test_coder_never_finishing_raises():
    """
    LangGraph retries a failed node internally before letting the exception
    propagate, so this feeds an unbounded stream of run_tests calls rather
    than a fixed list — what's verified is that ReActCoderAgent raising
    "did not call finish" is the error that ultimately surfaces.
    """
    import itertools
    settings.CODER_MAX_TOOL_ITERATIONS = 2
    db, run, subtask = FakeDB(), FakeRun(), FakeSubtask()
    with tempfile.TemporaryDirectory() as tmp, \
         patch.object(settings, "OUTPUT_DIR", tmp), \
         patch("devsquad.orchestrator.graph._get_checkpointer", side_effect=_no_checkpointer), \
         patch("devsquad.libs.agents.coder_agent.call_coder_with_tools") as mock_coder, \
         patch("devsquad.libs.agents.reviewer_agent.call_reasoner") as mock_review, \
         patch("devsquad.libs.agents.tools.run_in_workspace") as mock_sandbox:
        mock_coder.side_effect = itertools.repeat(RUN_TESTS_CALL)
        mock_review.side_effect = []
        mock_sandbox.side_effect = itertools.repeat(_sandbox_ok(True))
        with pytest.raises(ValueError, match="did not call finish"):
            run_subtask_pipeline(db, run, subtask)
    settings.CODER_MAX_TOOL_ITERATIONS = 6


if __name__ == "__main__":
    test_passes_on_first_attempt()
    print("PASS: passes_on_first_attempt")
    test_passes_after_review_rejection_then_approval()
    print("PASS: passes_after_review_rejection_then_approval")
    test_internal_test_failure_retried_within_one_outer_attempt()
    print("PASS: internal_test_failure_retried_within_one_outer_attempt")
    test_exhausts_attempts_needs_human_review()
    print("PASS: exhausts_attempts_needs_human_review")
    test_simple_complexity_skips_reviewer_entirely()
    print("PASS: simple_complexity_skips_reviewer_entirely")
    test_coder_never_finishing_raises()
    print("PASS: coder_never_finishing_raises")
    print("\nAll behavioral paths verified against the ReAct-Coder + candidate-workspace architecture.")
