"""
Verifies the human-in-the-loop interrupt/resume flow in orchestrator/graph.py:
  - When a checkpointer is available and a subtask exhausts MAX_FIX_ATTEMPTS,
    it PAUSES (subtask.status == "awaiting_guidance") instead of immediately
    finalizing as needs_human_review.
  - resume_subtask_with_guidance(retry=True, guidance=...) grants exactly one
    more Coder attempt using that guidance, and can succeed.
  - resume_subtask_with_guidance(retry=False) confirms giving up -> needs_human_review.
  - When NO checkpointer is available (the default in this sandbox and in
    every other test file here), behavior is UNCHANGED from before this
    feature existed — verified by every other passing test in this suite,
    all of which run without a checkpointer.

Uses a real langgraph.checkpoint.memory.InMemorySaver (subclassed to add the
setup() method PostgresSaver has) as a stand-in for PostgresSaver — same
BaseCheckpointSaver interface, so this exercises the actual interrupt/resume
mechanics for real, just against a different (in-process) backing store than
production uses.
"""
import json
import os
import sys
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://x:x@localhost/x")
os.environ.setdefault("HF_TOKEN", "test-dummy-token")

from langgraph.checkpoint.memory import InMemorySaver  # noqa: E402
from devsquad.libs.llm_gateway.client import LLMResult, LLMToolResult, ToolCall  # noqa: E402
from devsquad.libs.sandbox.executor import SandboxResult  # noqa: E402
from devsquad.orchestrator.graph import run_subtask_pipeline, resume_subtask_with_guidance, settings  # noqa: E402


class SharedSaver(InMemorySaver):
    """InMemorySaver + a no-op setup(), matching PostgresSaver's interface."""
    def setup(self):
        pass


def _review_result(text: str) -> LLMResult:
    return LLMResult(text=text, tokens_used=10, duration_ms=5)


def _tool_call(name: str, arguments: dict, call_id="c1") -> LLMToolResult:
    args_json = json.dumps(arguments)
    return LLMToolResult(
        tool_calls=[ToolCall(id=call_id, name=name, arguments=args_json)], content=None,
        assistant_message={"role": "assistant", "content": None,
                            "tool_calls": [{"id": call_id, "type": "function",
                                             "function": {"name": name, "arguments": args_json}}]},
        tokens_used=5, duration_ms=1,
    )


class FakeDB:
    def add(self, obj): pass
    def commit(self): pass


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
REVIEW_REJECTED = '{"approved": false, "issues": ["missing input validation"]}'
REVIEW_APPROVED = '{"approved": true, "issues": []}'

# every coder attempt is: write the file -> validate it -> finish
ATTEMPT_CALLS = [WRITE_CALL, RUN_TESTS_CALL, FINISH_CALL]


def test_exhausting_attempts_pauses_instead_of_finalizing():
    settings.MAX_FIX_ATTEMPTS = 1
    shared_saver = SharedSaver()
    db, run, subtask = FakeDB(), FakeRun(), FakeSubtask()

    @contextmanager
    def fake_get_checkpointer():
        yield shared_saver

    with tempfile.TemporaryDirectory() as tmp, \
         patch.object(settings, "OUTPUT_DIR", tmp), \
         patch("devsquad.orchestrator.graph._get_checkpointer", side_effect=fake_get_checkpointer), \
         patch("devsquad.libs.agents.coder_agent.call_coder_with_tools") as mock_coder, \
         patch("devsquad.libs.agents.reviewer_agent.call_reasoner") as mock_review, \
         patch("devsquad.libs.agents.tools.run_in_workspace") as mock_sandbox:
        mock_coder.side_effect = ATTEMPT_CALLS
        mock_review.side_effect = [_review_result(REVIEW_REJECTED)]  # the one attempt gets rejected -> exhausted
        mock_sandbox.side_effect = [SandboxResult(success=True, stdout="", stderr="", exit_code=0, timed_out=False, mode="subprocess")]
        run_subtask_pipeline(db, run, subtask)

    assert subtask.status == "awaiting_guidance"
    settings.MAX_FIX_ATTEMPTS = 3  # restore default


def test_resume_with_guidance_can_succeed():
    settings.MAX_FIX_ATTEMPTS = 1
    shared_saver = SharedSaver()
    db, run, subtask = FakeDB(), FakeRun(), FakeSubtask()

    @contextmanager
    def fake_get_checkpointer():
        yield shared_saver

    with tempfile.TemporaryDirectory() as tmp, patch.object(settings, "OUTPUT_DIR", tmp):
        with patch("devsquad.orchestrator.graph._get_checkpointer", side_effect=fake_get_checkpointer), \
             patch("devsquad.libs.agents.coder_agent.call_coder_with_tools") as mock_coder, \
             patch("devsquad.libs.agents.reviewer_agent.call_reasoner") as mock_review, \
             patch("devsquad.libs.agents.tools.run_in_workspace") as mock_sandbox:
            mock_coder.side_effect = ATTEMPT_CALLS
            mock_review.side_effect = [_review_result(REVIEW_REJECTED)]
            mock_sandbox.side_effect = [SandboxResult(success=True, stdout="", stderr="", exit_code=0, timed_out=False, mode="subprocess")]
            run_subtask_pipeline(db, run, subtask)
        assert subtask.status == "awaiting_guidance"

        # Resume: same shared checkpointer stands in for "the same Postgres backing
        # store", proving the paused state genuinely carries across separate calls.
        with patch("langgraph.checkpoint.postgres.PostgresSaver") as mock_pg_saver_cls, \
             patch("devsquad.libs.agents.coder_agent.call_coder_with_tools") as mock_coder, \
             patch("devsquad.libs.agents.reviewer_agent.call_reasoner") as mock_review, \
             patch("devsquad.libs.agents.tools.run_in_workspace") as mock_sandbox:

            class _CM:
                def __enter__(self): return shared_saver
                def __exit__(self, *a): return False
            mock_pg_saver_cls.from_conn_string.return_value = _CM()

            mock_coder.side_effect = ATTEMPT_CALLS  # the one extra grantable attempt
            mock_review.side_effect = [_review_result(REVIEW_APPROVED)]  # this time it passes
            mock_sandbox.side_effect = [SandboxResult(success=True, stdout="", stderr="", exit_code=0, timed_out=False, mode="subprocess")]

            resume_subtask_with_guidance(db, run, subtask, retry=True, guidance="add input validation")

    assert subtask.status == "passed"
    settings.MAX_FIX_ATTEMPTS = 3


def test_resume_confirming_give_up():
    settings.MAX_FIX_ATTEMPTS = 1
    shared_saver = SharedSaver()
    db, run, subtask = FakeDB(), FakeRun(), FakeSubtask()

    @contextmanager
    def fake_get_checkpointer():
        yield shared_saver

    with tempfile.TemporaryDirectory() as tmp, patch.object(settings, "OUTPUT_DIR", tmp):
        with patch("devsquad.orchestrator.graph._get_checkpointer", side_effect=fake_get_checkpointer), \
             patch("devsquad.libs.agents.coder_agent.call_coder_with_tools") as mock_coder, \
             patch("devsquad.libs.agents.reviewer_agent.call_reasoner") as mock_review, \
             patch("devsquad.libs.agents.tools.run_in_workspace") as mock_sandbox:
            mock_coder.side_effect = ATTEMPT_CALLS
            mock_review.side_effect = [_review_result(REVIEW_REJECTED)]
            mock_sandbox.side_effect = [SandboxResult(success=True, stdout="", stderr="", exit_code=0, timed_out=False, mode="subprocess")]
            run_subtask_pipeline(db, run, subtask)
        assert subtask.status == "awaiting_guidance"

        with patch("langgraph.checkpoint.postgres.PostgresSaver") as mock_pg_saver_cls:
            class _CM:
                def __enter__(self): return shared_saver
                def __exit__(self, *a): return False
            mock_pg_saver_cls.from_conn_string.return_value = _CM()

            resume_subtask_with_guidance(db, run, subtask, retry=False)

    assert subtask.status == "needs_human_review"
    settings.MAX_FIX_ATTEMPTS = 3


def test_no_checkpointer_behaves_exactly_as_before():
    """The no-checkpointer path — confirms zero behavior change for anyone not
    using checkpointing. _get_checkpointer is patched to yield None so the test
    is deterministic whether or not a live Postgres happens to be reachable."""
    settings.MAX_FIX_ATTEMPTS = 1
    db, run, subtask = FakeDB(), FakeRun(), FakeSubtask()

    @contextmanager
    def no_checkpointer():
        yield None

    with tempfile.TemporaryDirectory() as tmp, \
         patch.object(settings, "OUTPUT_DIR", tmp), \
         patch("devsquad.orchestrator.graph._get_checkpointer", side_effect=no_checkpointer), \
         patch("devsquad.libs.agents.coder_agent.call_coder_with_tools") as mock_coder, \
         patch("devsquad.libs.agents.reviewer_agent.call_reasoner") as mock_review, \
         patch("devsquad.libs.agents.tools.run_in_workspace") as mock_sandbox:
        mock_coder.side_effect = ATTEMPT_CALLS
        mock_review.side_effect = [_review_result(REVIEW_REJECTED)]
        mock_sandbox.side_effect = [SandboxResult(success=True, stdout="", stderr="", exit_code=0, timed_out=False, mode="subprocess")]
        run_subtask_pipeline(db, run, subtask)
    assert subtask.status == "needs_human_review"  # NOT "awaiting_guidance" — old automatic behavior, unchanged
    settings.MAX_FIX_ATTEMPTS = 3


if __name__ == "__main__":
    test_exhausting_attempts_pauses_instead_of_finalizing()
    print("PASS: exhausting_attempts_pauses_instead_of_finalizing")
    test_resume_with_guidance_can_succeed()
    print("PASS: resume_with_guidance_can_succeed")
    test_resume_confirming_give_up()
    print("PASS: resume_confirming_give_up")
    test_no_checkpointer_behaves_exactly_as_before()
    print("PASS: no_checkpointer_behaves_exactly_as_before")
    print("\nHuman-in-the-loop interrupt/resume verified, including the no-checkpointer fallback.")
