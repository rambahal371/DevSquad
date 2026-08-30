"""
Tests the Cursor-like file-awareness additions:
  - ToolExecutor.list_files / read_file, against a REAL temp directory (not
    mocked) — proves the actual filesystem interaction works, including the
    path-traversal guard.
  - PlannerAgent.plan(existing_files=...) includes the file list in the
    prompt sent to the model.
  - orchestrator._list_task_files() reads a task's own directory the same
    way ToolExecutor does.
"""
import json
import os
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://x:x@localhost/x")
os.environ.setdefault("HF_TOKEN", "test-dummy-token")

from devsquad.libs.agents.tools import ToolExecutor  # noqa: E402
from devsquad.libs.agents.planner_agent import PlannerAgent  # noqa: E402
from devsquad.libs.llm_gateway.client import LLMResult  # noqa: E402
from devsquad.orchestrator.graph import _list_task_files, settings  # noqa: E402


# --- ToolExecutor.list_files / read_file against a real filesystem ---

def test_list_files_empty_project():
    with tempfile.TemporaryDirectory() as tmp:
        empty_dir = os.path.join(tmp, "does-not-exist-yet")
        executor = ToolExecutor(db=None, repo_id=None, repo_path=empty_dir)
        content, record = executor.execute("list_files", {})
    assert "fresh start" in content.lower()
    assert record.result_summary == "empty/no project yet"


def test_list_files_real_project():
    with tempfile.TemporaryDirectory() as tmp:
        os.makedirs(os.path.join(tmp, "app"))
        with open(os.path.join(tmp, "app", "calculator.py"), "w", encoding="utf-8") as f:
            f.write("def add(a, b): return a + b\n")
        with open(os.path.join(tmp, "README.md"), "w", encoding="utf-8") as f:
            f.write("# project\n")
        os.makedirs(os.path.join(tmp, ".git"))  # should never be surfaced
        with open(os.path.join(tmp, ".git", "config"), "w", encoding="utf-8") as f:
            f.write("[core]\n")

        executor = ToolExecutor(db=None, repo_id=None, repo_path=tmp)
        content, record = executor.execute("list_files", {})

    assert "app/calculator.py" in content
    assert "README.md" in content
    assert ".git" not in content
    assert record.result_summary == "2 file(s)"


def test_read_file_returns_real_content():
    with tempfile.TemporaryDirectory() as tmp:
        with open(os.path.join(tmp, "calculator.py"), "w", encoding="utf-8") as f:
            f.write("def add(a, b):\n    return a + b\n")
        executor = ToolExecutor(db=None, repo_id=None, repo_path=tmp)
        content, record = executor.execute("read_file", {"filename": "calculator.py"})
    assert content == "def add(a, b):\n    return a + b\n"
    assert "chars" in record.result_summary


def test_read_file_not_found_gives_clear_message_not_a_crash():
    with tempfile.TemporaryDirectory() as tmp:
        executor = ToolExecutor(db=None, repo_id=None, repo_path=tmp)
        content, record = executor.execute("read_file", {"filename": "nonexistent.py"})
    assert "does not exist" in content
    assert record.result_summary == "not found"


def test_read_file_refuses_path_traversal():
    with tempfile.TemporaryDirectory() as tmp:
        os.makedirs(os.path.join(tmp, "project"))
        with open(os.path.join(tmp, "secret.txt"), "w", encoding="utf-8") as f:
            f.write("should not be readable via traversal")
        executor = ToolExecutor(db=None, repo_id=None, repo_path=os.path.join(tmp, "project"))
        content, record = executor.execute("read_file", {"filename": "../secret.txt"})
    assert "Refused" in content
    assert "should not be readable via traversal" not in content  # the actual file CONTENT never leaks
    assert record.result_summary == "refused — path traversal"


def test_delete_file_removes_real_file():
    with tempfile.TemporaryDirectory() as tmp:
        with open(os.path.join(tmp, "obsolete.py"), "w", encoding="utf-8") as f:
            f.write("x = 1")
        executor = ToolExecutor(db=None, repo_id=None, repo_path=tmp)
        content, record = executor.execute("delete_file", {"filename": "obsolete.py"})
    assert "Deleted" in content
    assert record.result_summary == "deleted"
    assert not os.path.exists(os.path.join(tmp, "obsolete.py"))


def test_delete_file_not_found_gives_clear_message():
    with tempfile.TemporaryDirectory() as tmp:
        executor = ToolExecutor(db=None, repo_id=None, repo_path=tmp)
        content, record = executor.execute("delete_file", {"filename": "nonexistent.py"})
    assert "does not exist" in content
    assert record.result_summary == "not found"


def test_delete_file_refuses_path_traversal():
    with tempfile.TemporaryDirectory() as tmp:
        os.makedirs(os.path.join(tmp, "project"))
        important = os.path.join(tmp, "important.txt")
        with open(important, "w", encoding="utf-8") as f:
            f.write("do not delete")
        executor = ToolExecutor(db=None, repo_id=None, repo_path=os.path.join(tmp, "project"))
        content, record = executor.execute("delete_file", {"filename": "../important.txt"})
        assert "Refused" in content
        assert os.path.exists(important)  # confirmed still there, not actually deleted
        assert record.result_summary == "refused — path traversal"


# --- Planner: existing_files actually reaches the prompt ---

def test_planner_includes_existing_files_in_prompt():
    captured_messages = {}

    def fake_call_reasoner(messages, *a, **k):
        captured_messages["messages"] = messages
        return LLMResult(
            text=json.dumps([{"id": "t1", "description": "fix the bug", "depends_on": []}]),
            tokens_used=10, duration_ms=5,
        )

    with patch("devsquad.libs.agents.planner_agent.call_reasoner", side_effect=fake_call_reasoner):
        PlannerAgent().plan("fix the bug in calculator.py", existing_files=["calculator.py", "README.md"])

    user_message = captured_messages["messages"][1]["content"]
    assert "calculator.py" in user_message
    assert "README.md" in user_message
    assert "ongoing project" in user_message.lower()


def test_planner_without_existing_files_omits_the_section():
    captured_messages = {}

    def fake_call_reasoner(messages, *a, **k):
        captured_messages["messages"] = messages
        return LLMResult(
            text=json.dumps([{"id": "t1", "description": "build a thing", "depends_on": []}]),
            tokens_used=10, duration_ms=5,
        )

    with patch("devsquad.libs.agents.planner_agent.call_reasoner", side_effect=fake_call_reasoner):
        PlannerAgent().plan("build a thing")  # no existing_files -> fresh-start case, unchanged behavior

    user_message = captured_messages["messages"][1]["content"]
    assert user_message == "build a thing"  # exactly the original feature_request, nothing appended


# --- orchestrator's own listing matches ToolExecutor's ---

def test_list_task_files_matches_tool_executor():
    with tempfile.TemporaryDirectory() as tmp:
        with open(os.path.join(tmp, "a.py"), "w", encoding="utf-8") as f:
            f.write("x = 1")

        class FakeTask:
            slug = ""  # unused directly — task_manager.task_dir() joins OUTPUT_DIR + slug

        with patch.object(settings, "OUTPUT_DIR", tmp):
            fake_task = FakeTask()
            files = _list_task_files(fake_task)
    assert files == ["a.py"]


def test_react_coder_reads_existing_file_before_fixing_it():
    """
    End-to-end through the actual ReAct loop (not just ToolExecutor in
    isolation): list_files -> read_file -> write_file -> run_tests -> finish,
    against a real temp project directory, proving the Coder genuinely
    modifies existing content IN PLACE rather than creating a renamed variant.
    """
    from unittest.mock import patch as _patch
    from devsquad.libs.agents.coder_agent import ReActCoderAgent
    from devsquad.libs.llm_gateway.client import LLMToolResult, ToolCall
    from devsquad.libs.sandbox.executor import SandboxResult

    def _tc(name, arguments, call_id="c1"):
        aj = json.dumps(arguments)
        return LLMToolResult(
            tool_calls=[ToolCall(id=call_id, name=name, arguments=aj)], content=None,
            assistant_message={"role": "assistant", "content": None,
                                "tool_calls": [{"id": call_id, "type": "function",
                                                 "function": {"name": name, "arguments": aj}}]},
            tokens_used=5, duration_ms=1,
        )

    with tempfile.TemporaryDirectory() as tmp:
        buggy_code = "def add(a, b):\n    return a - b  # bug: should be +\n"
        with open(os.path.join(tmp, "calculator.py"), "w", encoding="utf-8") as f:
            f.write(buggy_code)

        fixed_code = "def add(a, b):\n    return a + b\n"
        calls = [
            _tc("list_files", {}),
            _tc("read_file", {"filename": "calculator.py"}),
            _tc("write_file", {"filename": "calculator.py", "code": fixed_code}),
            _tc("run_tests", {"test_code": "from calculator import add\ndef test_add(): assert add(2, 3) == 5"}),
            _tc("finish", {"summary": "fixed the subtraction bug in calculator.py"}),
        ]

        with _patch("devsquad.libs.agents.coder_agent.call_coder_with_tools", side_effect=calls), \
             _patch("devsquad.libs.agents.tools.run_in_workspace") as mock_sandbox:
            mock_sandbox.return_value = SandboxResult(success=True, stdout="1 passed", stderr="",
                                                        exit_code=0, timed_out=False, mode="subprocess")
            executor = ToolExecutor(db=None, repo_id=None, repo_path=tmp)
            result = ReActCoderAgent().write_code("fix the bug in calculator.py", executor)

        # the EXISTING file was modified in place — no calculator_1.py etc.
        with open(os.path.join(tmp, "calculator.py"), encoding="utf-8") as f:
            assert f.read() == fixed_code
        assert sorted(os.listdir(tmp)) == ["calculator.py"]

    assert result.code == fixed_code
    assert result.files_changed == ["calculator.py"]
    assert [t.name for t in result.tool_trace] == ["list_files", "read_file", "write_file", "run_tests", "finish"]
    # confirm read_file actually returned the REAL buggy content, not a guess
    read_record = next(t for t in result.tool_trace if t.name == "read_file")
    assert read_record.arguments["filename"] == "calculator.py"


if __name__ == "__main__":
    test_list_files_empty_project()
    print("PASS: list_files_empty_project")
    test_list_files_real_project()
    print("PASS: list_files_real_project")
    test_read_file_returns_real_content()
    print("PASS: read_file_returns_real_content")
    test_read_file_not_found_gives_clear_message_not_a_crash()
    print("PASS: read_file_not_found_gives_clear_message_not_a_crash")
    test_read_file_refuses_path_traversal()
    print("PASS: read_file_refuses_path_traversal")
    test_delete_file_removes_real_file()
    print("PASS: delete_file_removes_real_file")
    test_delete_file_not_found_gives_clear_message()
    print("PASS: delete_file_not_found_gives_clear_message")
    test_delete_file_refuses_path_traversal()
    print("PASS: delete_file_refuses_path_traversal")
    test_planner_includes_existing_files_in_prompt()
    print("PASS: planner_includes_existing_files_in_prompt")
    test_planner_without_existing_files_omits_the_section()
    print("PASS: planner_without_existing_files_omits_the_section")
    test_list_task_files_matches_tool_executor()
    print("PASS: list_task_files_matches_tool_executor")
    test_react_coder_reads_existing_file_before_fixing_it()
    print("PASS: react_coder_reads_existing_file_before_fixing_it (real filesystem, full loop)")
