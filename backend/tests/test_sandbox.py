"""
Tests the subprocess fallback path directly (Docker path needs a Docker
daemon, which this environment doesn't have — these exercise the code that
WILL run without Docker installed, e.g. in CI or a minimal dev box).
"""
from devsquad.libs.sandbox.executor import run_in_sandbox


def test_safe_code_runs_and_captures_output():
    result = run_in_sandbox('print("hello")', timeout_seconds=5)
    assert result.success
    assert "hello" in result.stdout
    assert not result.timed_out


def test_infinite_loop_is_killed_by_timeout():
    result = run_in_sandbox("while True:\n    pass", timeout_seconds=2)
    assert result.timed_out
    assert not result.success


def test_code_with_tests_runs_pytest():
    code = "def add(a, b):\n    return a + b\n"
    test_code = "from solution import add\n\ndef test_add():\n    assert add(2, 3) == 5\n"
    result = run_in_sandbox(code, test_code=test_code, timeout_seconds=10)
    assert result.success
