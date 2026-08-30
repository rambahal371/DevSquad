"""
Direct tests of ReActCoderAgent (libs/agents/coder_agent.py) and ToolExecutor
(libs/agents/tools.py), independent of the orchestrator — proves the
tool-calling loop itself works before trusting it wired into the graph.

Contract under test (the candidate-workspace version):
  - the Coder writes REAL files via write_file,
  - finish carries only a summary (the written files ARE the result),
  - finish is rejected until a successful validation (run_tests passing or
    run_program exiting 0) happens AFTER the last file mutation — this closes
    the old gap where "any test ever passed" could smuggle unvalidated edits
    through.
"""
import json
import os
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://x:x@localhost/x")
os.environ.setdefault("HF_TOKEN", "test-dummy-token")

from devsquad.libs.llm_gateway.client import LLMToolResult, ToolCall  # noqa: E402
from devsquad.libs.agents.coder_agent import ReActCoderAgent  # noqa: E402
from devsquad.libs.agents.tools import ToolExecutor  # noqa: E402
from devsquad.libs.sandbox.executor import SandboxResult  # noqa: E402
from devsquad.libs.sandbox.linter import lint_code  # noqa: E402


def _tool_call(name: str, arguments: dict, call_id="c1") -> LLMToolResult:
    args_json = json.dumps(arguments)
    return LLMToolResult(
        tool_calls=[ToolCall(id=call_id, name=name, arguments=args_json)],
        content=None,
        assistant_message={"role": "assistant", "content": None,
                            "tool_calls": [{"id": call_id, "type": "function",
                                             "function": {"name": name, "arguments": args_json}}]},
        tokens_used=5, duration_ms=1,
    )


def _text_reply(text: str) -> LLMToolResult:
    return LLMToolResult(tool_calls=[], content=text,
                          assistant_message={"role": "assistant", "content": text}, tokens_used=5, duration_ms=1)


def _sandbox(ok: bool) -> SandboxResult:
    return SandboxResult(success=ok, stdout="1 passed" if ok else "1 failed", stderr="",
                         exit_code=0 if ok else 1, timed_out=False, mode="subprocess")


CODE = "def f(): return 1"
WRITE = _tool_call("write_file", {"filename": "a.py", "code": CODE})
RUN_TESTS = _tool_call("run_tests", {"test_code": "from a import f\ndef test_f(): assert f() == 1"})
RUN_PROGRAM = _tool_call("run_program", {"filename": "a.py", "stdin": "121\n"})
FINISH = _tool_call("finish", {"summary": "done and verified"})


def test_finish_without_any_file_written_is_rejected_then_recovers():
    calls = [FINISH, WRITE, RUN_TESTS, FINISH]
    with tempfile.TemporaryDirectory() as tmp, \
         patch("devsquad.libs.agents.coder_agent.call_coder_with_tools", side_effect=calls), \
         patch("devsquad.libs.agents.tools.run_in_workspace", return_value=_sandbox(True)):
        executor = ToolExecutor(db=None, repo_id=None, repo_path=tmp)
        result = ReActCoderAgent().write_code("task", executor)
    assert result.filename == "a.py"
    assert result.files_changed == ["a.py"]
    assert [t.name for t in result.tool_trace] == ["finish_rejected", "write_file", "run_tests", "finish"]


def test_finish_without_validation_after_write_is_rejected():
    """Validate-then-edit-then-finish must be rejected: the last write has no
    passing validation after it (this was the real bug in the old hash-check
    fallback, which accepted 'any test ever passed')."""
    edited = _tool_call("write_file", {"filename": "a.py", "code": "def f(): return 2"})
    calls = [WRITE, RUN_TESTS, edited, FINISH, RUN_TESTS, FINISH]
    with tempfile.TemporaryDirectory() as tmp, \
         patch("devsquad.libs.agents.coder_agent.call_coder_with_tools", side_effect=calls), \
         patch("devsquad.libs.agents.tools.run_in_workspace", return_value=_sandbox(True)):
        executor = ToolExecutor(db=None, repo_id=None, repo_path=tmp)
        result = ReActCoderAgent().write_code("task", executor)
    assert [t.name for t in result.tool_trace] == \
        ["write_file", "run_tests", "write_file", "finish_rejected", "run_tests", "finish"]
    assert result.code == "def f(): return 2"  # the final on-disk content


def test_run_program_success_also_satisfies_the_finish_gate():
    """A complete program verified end-to-end with run_program (stdin piped)
    counts as validation — no pytest required for simple runnable programs."""
    calls = [WRITE, RUN_PROGRAM, FINISH]
    with tempfile.TemporaryDirectory() as tmp, \
         patch("devsquad.libs.agents.coder_agent.call_coder_with_tools", side_effect=calls), \
         patch("devsquad.libs.agents.tools.run_in_workspace", return_value=_sandbox(True)):
        executor = ToolExecutor(db=None, repo_id=None, repo_path=tmp)
        result = ReActCoderAgent().write_code("task", executor)
    assert result.filename == "a.py"
    assert [t.name for t in result.tool_trace] == ["write_file", "run_program", "finish"]


def test_failed_program_run_does_not_satisfy_the_gate():
    calls = [WRITE, RUN_PROGRAM, FINISH, RUN_TESTS, FINISH]
    sandbox_results = [_sandbox(False), _sandbox(True)]
    with tempfile.TemporaryDirectory() as tmp, \
         patch("devsquad.libs.agents.coder_agent.call_coder_with_tools", side_effect=calls), \
         patch("devsquad.libs.agents.tools.run_in_workspace", side_effect=sandbox_results):
        executor = ToolExecutor(db=None, repo_id=None, repo_path=tmp)
        result = ReActCoderAgent().write_code("task", executor)
    assert [t.name for t in result.tool_trace] == \
        ["write_file", "run_program", "finish_rejected", "run_tests", "finish"]


def test_search_then_lint_then_write_then_test_then_finish():
    calls = [
        _tool_call("search_codebase", {"query": "existing helpers"}),
        _tool_call("lint_code", {"code": CODE}),
        WRITE, RUN_TESTS, FINISH,
    ]
    with tempfile.TemporaryDirectory() as tmp, \
         patch("devsquad.libs.agents.coder_agent.call_coder_with_tools", side_effect=calls), \
         patch("devsquad.libs.agents.tools.run_in_workspace", return_value=_sandbox(True)):
        executor = ToolExecutor(db=None, repo_id=None, repo_path=tmp)  # repo_id=None -> search short-circuits
        result = ReActCoderAgent().write_code("task", executor)
    assert result.filename == "a.py"
    assert [t.name for t in result.tool_trace] == \
        ["search_codebase", "lint_code", "write_file", "run_tests", "finish"]


def test_plain_text_reply_gets_nudged_not_crashed():
    calls = [_text_reply("I think the answer is 42."), WRITE, RUN_TESTS, FINISH]
    with tempfile.TemporaryDirectory() as tmp, \
         patch("devsquad.libs.agents.coder_agent.call_coder_with_tools", side_effect=calls), \
         patch("devsquad.libs.agents.tools.run_in_workspace", return_value=_sandbox(True)):
        executor = ToolExecutor(db=None, repo_id=None, repo_path=tmp)
        result = ReActCoderAgent().write_code("task", executor)
    assert result.filename == "a.py"  # recovered after the nudge


def test_write_file_actually_writes_and_tracks_changes():
    with tempfile.TemporaryDirectory() as tmp:
        executor = ToolExecutor(db=None, repo_id=None, repo_path=tmp)
        content, record = executor.execute("write_file", {"filename": "pkg/mod.py", "code": "x = 1"})
        assert "Created" in content
        with open(os.path.join(tmp, "pkg", "mod.py"), encoding="utf-8") as f:
            assert f.read() == "x = 1"
        assert executor.changes.written == ["pkg/mod.py"]

        content, _ = executor.execute("write_file", {"filename": "pkg/mod.py", "code": "x = 2"})
        assert "Updated" in content
        assert executor.changes.written == ["pkg/mod.py"]  # no duplicates


def test_write_file_refuses_path_traversal():
    with tempfile.TemporaryDirectory() as tmp:
        os.makedirs(os.path.join(tmp, "project"))
        executor = ToolExecutor(db=None, repo_id=None, repo_path=os.path.join(tmp, "project"))
        content, record = executor.execute("write_file", {"filename": "../evil.py", "code": "x"})
        assert "Refused" in content
        assert record.result_summary == "refused — path traversal"
        assert not os.path.exists(os.path.join(tmp, "evil.py"))
        assert executor.changes.written == []


def test_run_tests_tool_reflects_sandbox_result():
    with tempfile.TemporaryDirectory() as tmp, \
         patch("devsquad.libs.agents.coder_agent.call_coder_with_tools",
               side_effect=[WRITE, RUN_TESTS, FINISH]), \
         patch("devsquad.libs.agents.tools.run_in_workspace", return_value=_sandbox(True)):
        executor = ToolExecutor(db=None, repo_id=None, repo_path=tmp)
        result = ReActCoderAgent().write_code("task", executor)
    tests_record = next(t for t in result.tool_trace if t.name == "run_tests")
    assert tests_record.result_summary == "passed"


# --- linter (pure logic, no mocks needed) ---

def test_lint_catches_real_syntax_error():
    result = lint_code("def f(:\n    return 1")
    assert result.ok is False
    assert "Line" in result.syntax_error


def test_lint_accepts_valid_code():
    result = lint_code("def f():\n    return 1\n")
    assert result.ok is True


if __name__ == "__main__":
    test_finish_without_any_file_written_is_rejected_then_recovers()
    print("PASS: finish_without_any_file_written_is_rejected_then_recovers")
    test_finish_without_validation_after_write_is_rejected()
    print("PASS: finish_without_validation_after_write_is_rejected")
    test_run_program_success_also_satisfies_the_finish_gate()
    print("PASS: run_program_success_also_satisfies_the_finish_gate")
    test_failed_program_run_does_not_satisfy_the_gate()
    print("PASS: failed_program_run_does_not_satisfy_the_gate")
    test_search_then_lint_then_write_then_test_then_finish()
    print("PASS: search_then_lint_then_write_then_test_then_finish")
    test_plain_text_reply_gets_nudged_not_crashed()
    print("PASS: plain_text_reply_gets_nudged_not_crashed")
    test_write_file_actually_writes_and_tracks_changes()
    print("PASS: write_file_actually_writes_and_tracks_changes")
    test_write_file_refuses_path_traversal()
    print("PASS: write_file_refuses_path_traversal")
    test_run_tests_tool_reflects_sandbox_result()
    print("PASS: run_tests_tool_reflects_sandbox_result")
    test_lint_catches_real_syntax_error()
    print("PASS: lint_catches_real_syntax_error")
    test_lint_accepts_valid_code()
    print("PASS: lint_accepts_valid_code")
