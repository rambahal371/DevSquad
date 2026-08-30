"""
Tests for the two Phase-A cornerstones:

1. RouterAgent (libs/agents/router_agent.py) — the single LLM call that
   replaces task-resolution + planning and adds complexity + a file plan.
   Its code-level sanity checks are what structurally prevent the old
   duplicate-file problem (two subtasks owning the same file, simple asks
   fanned into multiple subtasks), so they're tested directly.

2. The candidate-workspace git lifecycle (libs/git_integration/git_ops.py):
   begin_run_branch -> agents write real files -> commit_all -> diff_files
   -> merge on approve / discard_run_branch on reject. Real git commands
   against a real temp filesystem, no mocking.
"""
import json
import os
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://x:x@localhost/x")
os.environ.setdefault("HF_TOKEN", "test-dummy-token")

from devsquad.libs.agents.router_agent import RouterAgent  # noqa: E402
from devsquad.libs.llm_gateway.client import LLMResult  # noqa: E402
from devsquad.libs.llm_gateway.schemas import RouteSchema  # noqa: E402
from devsquad.libs.git_integration import git_ops  # noqa: E402


def _llm(text: str) -> LLMResult:
    return LLMResult(text=text, tokens_used=10, duration_ms=5)


# --- RouterAgent: prompt plumbing + parsing ---

def test_router_single_call_returns_full_route():
    response = {
        "task_action": "new", "task_slug": None, "slug_hint": "palindrome_checker",
        "complexity": "simple", "deliverable": "program",
        "file_plan": [{"path": "palindrome.py", "action": "create", "purpose": "the program"}],
        "subtasks": [{"id": "t1", "description": "write palindrome.py", "files": ["palindrome.py"], "depends_on": []}],
    }
    with patch("devsquad.libs.agents.router_agent.call_reasoner", return_value=_llm(json.dumps(response))) as mock_llm:
        result = RouterAgent().route("create a palindrome checker program")
    assert mock_llm.call_count == 1  # ONE llm call for resolution + complexity + plan
    assert result.route.complexity == "simple"
    assert result.route.deliverable == "program"
    assert [fp.path for fp in result.route.file_plan] == ["palindrome.py"]
    # no existing projects -> the prompt says task_action must be "new"
    user_msg = mock_llm.call_args[0][0][1]["content"]
    assert "no existing projects" in user_msg


def test_router_includes_existing_projects_and_files_in_prompt():
    response = {
        "task_action": "continue", "task_slug": "task_001_calculator", "slug_hint": None,
        "complexity": "simple", "deliverable": "modification",
        "file_plan": [{"path": "calculator.py", "action": "modify", "purpose": "fix bug"}],
        "subtasks": [{"id": "t1", "description": "fix calculator.py", "files": ["calculator.py"], "depends_on": []}],
    }
    projects = [{"slug": "task_001_calculator", "description": "a calculator", "files": ["calculator.py", "README.md"]}]
    with patch("devsquad.libs.agents.router_agent.call_reasoner", return_value=_llm(json.dumps(response))) as mock_llm:
        result = RouterAgent().route("fix the bug in the calculator", existing_projects=projects)
    user_msg = mock_llm.call_args[0][0][1]["content"]
    assert "task_001_calculator" in user_msg
    assert "calculator.py" in user_msg
    assert result.route.task_action == "continue"
    assert result.route.file_plan[0].action == "modify"


def test_router_retries_once_on_invalid_json():
    good = {
        "task_action": "new", "slug_hint": "thing", "complexity": "simple", "deliverable": "program",
        "file_plan": [], "subtasks": [{"id": "t1", "description": "do it", "files": [], "depends_on": []}],
    }
    with patch("devsquad.libs.agents.router_agent.call_reasoner",
               side_effect=[_llm("sorry, here's some prose"), _llm(json.dumps(good))]) as mock_llm:
        result = RouterAgent().route("do the thing")
    assert mock_llm.call_count == 2
    assert result.route.slug_hint == "thing"


# --- RouterAgent._sanity_check: the anti-duplication invariants, in code ---

def test_sanity_check_collapses_simple_to_one_subtask():
    route = RouteSchema(
        task_action="new", slug_hint="x", complexity="simple", deliverable="program",
        file_plan=[{"path": "a.py", "action": "create", "purpose": ""}],
        subtasks=[
            {"id": "t1", "description": "write a.py", "files": ["a.py"], "depends_on": []},
            {"id": "t2", "description": "add input handling", "files": ["a.py"], "depends_on": ["t1"]},
            {"id": "t3", "description": "verify", "files": [], "depends_on": ["t2"]},
        ],
    )
    checked = RouterAgent._sanity_check(route)
    assert len(checked.subtasks) == 1
    assert "write a.py" in checked.subtasks[0].description
    assert "add input handling" in checked.subtasks[0].description
    assert checked.subtasks[0].files == ["a.py"]  # merged, not duplicated


def test_sanity_check_no_two_subtasks_own_the_same_file():
    route = RouteSchema(
        task_action="new", slug_hint="x", complexity="medium", deliverable="api",
        file_plan=[{"path": "app.py", "action": "create", "purpose": ""},
                   {"path": "models.py", "action": "create", "purpose": ""}],
        subtasks=[
            {"id": "t1", "description": "models", "files": ["models.py", "app.py"], "depends_on": []},
            {"id": "t2", "description": "routes", "files": ["app.py"], "depends_on": ["t1"]},
        ],
    )
    checked = RouterAgent._sanity_check(route)
    assert checked.subtasks[0].files == ["models.py", "app.py"]
    assert checked.subtasks[1].files == []  # app.py already owned by t1 — never assigned twice


def test_sanity_check_adds_missing_file_plan_entries():
    route = RouteSchema(
        task_action="new", slug_hint="x", complexity="medium", deliverable="module",
        file_plan=[],
        subtasks=[{"id": "t1", "description": "write util.py", "files": ["util.py"], "depends_on": []}],
    )
    checked = RouterAgent._sanity_check(route)
    assert [fp.path for fp in checked.file_plan] == ["util.py"]


# --- Candidate workspace git lifecycle: real git, real files ---

def _write(path: str, content: str) -> None:
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)


def test_candidate_branch_lifecycle_approve():
    """begin -> write -> commit_all -> diff_files -> merge == the approve path."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = os.path.join(tmp, "task_001_demo")
        branch = git_ops.begin_run_branch("run-1", repo)
        assert branch == "devsquad/run-1"

        _write(os.path.join(repo, "palindrome.py"), "print('v1')")
        sha = git_ops.commit_all(repo, "candidate")
        assert sha is not None

        files = git_ops.diff_files(repo, branch)
        assert [(f["filename"], f["status"]) for f in files] == [("palindrome.py", "added")]
        assert files[0]["code"] == "print('v1')"
        assert "+print('v1')" in files[0]["diff"]

        git_ops.merge_run_into_main("run-1", repo)
        # approved state on disk, on main
        with open(os.path.join(repo, "palindrome.py"), encoding="utf-8") as f:
            assert f.read() == "print('v1')"


def test_candidate_branch_lifecycle_reject_restores_previous_state():
    with tempfile.TemporaryDirectory() as tmp:
        repo = os.path.join(tmp, "task_001_demo")
        # run 1: approved baseline
        git_ops.begin_run_branch("run-1", repo)
        _write(os.path.join(repo, "app.py"), "version = 1")
        git_ops.commit_all(repo, "run 1")
        git_ops.merge_run_into_main("run-1", repo)

        # run 2: candidate modifies the file and adds another, then gets REJECTED
        git_ops.begin_run_branch("run-2", repo)
        _write(os.path.join(repo, "app.py"), "version = 2")
        _write(os.path.join(repo, "extra.py"), "x = 1")
        git_ops.commit_all(repo, "run 2 candidate")

        git_ops.discard_run_branch("run-2", repo)

        # previous approved state fully restored — modification undone, extra file gone
        with open(os.path.join(repo, "app.py"), encoding="utf-8") as f:
            assert f.read() == "version = 1"
        assert not os.path.exists(os.path.join(repo, "extra.py"))
        assert not git_ops.branch_exists(repo, "devsquad/run-2")


def test_second_run_branches_from_main_not_from_unapproved_candidate():
    """A new run must NEVER inherit another run's unapproved work."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = os.path.join(tmp, "task_001_demo")
        git_ops.begin_run_branch("run-1", repo)
        _write(os.path.join(repo, "pending.py"), "unapproved")
        git_ops.commit_all(repo, "run 1 candidate (never approved)")

        git_ops.begin_run_branch("run-2", repo)
        # run-1's unapproved candidate file is NOT visible in run-2's workspace
        assert not os.path.exists(os.path.join(repo, "pending.py"))
        # ... but run-1's branch still exists and can still be approved later
        assert git_ops.branch_exists(repo, "devsquad/run-1")


def test_diff_files_reports_modified_and_deleted():
    with tempfile.TemporaryDirectory() as tmp:
        repo = os.path.join(tmp, "task_001_demo")
        git_ops.begin_run_branch("run-1", repo)
        _write(os.path.join(repo, "keep.py"), "one")
        _write(os.path.join(repo, "gone.py"), "bye")
        git_ops.commit_all(repo, "baseline")
        git_ops.merge_run_into_main("run-1", repo)

        branch = git_ops.begin_run_branch("run-2", repo)
        _write(os.path.join(repo, "keep.py"), "two")
        os.remove(os.path.join(repo, "gone.py"))
        git_ops.commit_all(repo, "changes")

        by_name = {f["filename"]: f for f in git_ops.diff_files(repo, branch)}
        assert by_name["keep.py"]["status"] == "modified"
        assert by_name["keep.py"]["code"] == "two"
        assert by_name["gone.py"]["status"] == "deleted"
        assert by_name["gone.py"]["code"] is None


if __name__ == "__main__":
    test_router_single_call_returns_full_route()
    print("PASS: router_single_call_returns_full_route")
    test_router_includes_existing_projects_and_files_in_prompt()
    print("PASS: router_includes_existing_projects_and_files_in_prompt")
    test_router_retries_once_on_invalid_json()
    print("PASS: router_retries_once_on_invalid_json")
    test_sanity_check_collapses_simple_to_one_subtask()
    print("PASS: sanity_check_collapses_simple_to_one_subtask")
    test_sanity_check_no_two_subtasks_own_the_same_file()
    print("PASS: sanity_check_no_two_subtasks_own_the_same_file")
    test_sanity_check_adds_missing_file_plan_entries()
    print("PASS: sanity_check_adds_missing_file_plan_entries")
    test_candidate_branch_lifecycle_approve()
    print("PASS: candidate_branch_lifecycle_approve")
    test_candidate_branch_lifecycle_reject_restores_previous_state()
    print("PASS: candidate_branch_lifecycle_reject_restores_previous_state")
    test_second_run_branches_from_main_not_from_unapproved_candidate()
    print("PASS: second_run_branches_from_main_not_from_unapproved_candidate")
    test_diff_files_reports_modified_and_deleted()
    print("PASS: diff_files_reports_modified_and_deleted")
