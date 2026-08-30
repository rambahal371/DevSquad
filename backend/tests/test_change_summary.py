"""
Tests build_change_summary() (orchestrator/change_summary.py) against
realistic fake data — this is a pure function, so no DB/FastAPI mocking is
needed, just plausible input shapes matching what the real ORM rows and git
diff_status_for_commit() actually produce.
"""
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://x:x@localhost/x")
os.environ.setdefault("HF_TOKEN", "test-dummy-token")

from devsquad.orchestrator.change_summary import build_change_summary  # noqa: E402


def _run(status="done"):
    return SimpleNamespace(id="run-1", status=status)


def _task():
    return SimpleNamespace(id="task-1", slug="task_001_demo", name="demo")


def _subtask(status, attempt_count=1, description="do the thing"):
    return SimpleNamespace(status=status, attempt_count=attempt_count, description=description)


def _event(event_type, payload):
    return SimpleNamespace(event_type=event_type, payload=payload)


def test_clean_run_first_try_no_issues():
    subtasks = [_subtask("passed", attempt_count=1)]
    events = [
        _event("review_result", {"approved": True, "issues": []}),
        _event("code_generated", {"tool_calls": [{"name": "run_tests", "result": "passed"}, {"name": "finish", "result": "loop ended"}]}),
    ]
    summary = build_change_summary(_run(), _task(), subtasks, events, {"added": ["main.py"], "modified": [], "deleted": []})
    assert summary["files_created"] == ["main.py"]
    assert summary["errors_found"] == []
    assert summary["subtasks_fixed_after_retry"] == 0
    assert summary["validation"] == {"tests_run": 1, "tests_passed": 1}
    assert summary["remaining_issues"] == []


def test_run_with_review_rejection_then_fix():
    subtasks = [_subtask("passed", attempt_count=2)]
    events = [
        _event("review_result", {"approved": False, "issues": ["missing input validation"]}),
        _event("review_result", {"approved": True, "issues": []}),
    ]
    summary = build_change_summary(_run(), _task(), subtasks, events, {"added": [], "modified": ["auth.py"], "deleted": []})
    assert summary["errors_found"] == ["missing input validation"]
    assert summary["subtasks_fixed_after_retry"] == 1
    assert summary["files_modified"] == ["auth.py"]


def test_finish_rejected_for_unverified_code_is_counted():
    events = [
        _event("code_generated", {"tool_calls": [
            {"name": "finish_rejected", "result": "rejected — no passing run_tests call yet"},
            {"name": "run_tests", "result": "passed"},
            {"name": "finish", "result": "loop ended"},
        ]}),
    ]
    summary = build_change_summary(_run(), _task(), [_subtask("passed")], events, {"added": [], "modified": [], "deleted": []})
    assert summary["finish_attempts_rejected_for_unverified_code"] == 1


def test_needs_human_review_and_git_failure_surface_as_remaining_issues():
    subtasks = [_subtask("needs_human_review", attempt_count=3, description="handle the tricky edge case")]
    events = [_event("git_commit_failed", {"error": "disk full"})]
    summary = build_change_summary(_run("needs_human_review"), _task(), subtasks, events,
                                     {"added": [], "modified": [], "deleted": []})
    assert any("handle the tricky edge case" in issue for issue in summary["remaining_issues"])
    assert any("disk full" in issue for issue in summary["remaining_issues"])


def test_awaiting_guidance_surfaces_as_remaining_issue():
    subtasks = [_subtask("awaiting_guidance", attempt_count=3)]
    summary = build_change_summary(_run("needs_human_review"), _task(), subtasks, [], {"added": [], "modified": [], "deleted": []})
    assert any("awaiting your guidance" in issue for issue in summary["remaining_issues"])


def test_no_task_gives_none_project():
    summary = build_change_summary(_run(), None, [], [], {"added": [], "modified": [], "deleted": []})
    assert summary["project"] is None


def test_deleted_files_reflected():
    summary = build_change_summary(_run(), _task(), [], [], {"added": [], "modified": [], "deleted": ["old_helper.py"]})
    assert summary["files_deleted"] == ["old_helper.py"]


if __name__ == "__main__":
    test_clean_run_first_try_no_issues()
    print("PASS: clean_run_first_try_no_issues")
    test_run_with_review_rejection_then_fix()
    print("PASS: run_with_review_rejection_then_fix")
    test_finish_rejected_for_unverified_code_is_counted()
    print("PASS: finish_rejected_for_unverified_code_is_counted")
    test_needs_human_review_and_git_failure_surface_as_remaining_issues()
    print("PASS: needs_human_review_and_git_failure_surface_as_remaining_issues")
    test_awaiting_guidance_surfaces_as_remaining_issue()
    print("PASS: awaiting_guidance_surfaces_as_remaining_issue")
    test_no_task_gives_none_project()
    print("PASS: no_task_gives_none_project")
    test_deleted_files_reflected()
    print("PASS: deleted_files_reflected")
