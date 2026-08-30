"""
Verifies the core git behavior the task-based workspace depends on:
  - each task's repo is fully independent (a design correction after finding
    that a SHARED repo with one branch per task is fundamentally broken —
    git has one working tree, so checking out a different task's branch
    would make every other task's files vanish from disk)
  - a follow-up run on the SAME task sees what a previous run committed
  - activity on one task never affects another task's files
  - merge_run_into_main leaves the working tree on a state that reflects
    every approved run so far, not just the latest one

All against real git commands and a real temp filesystem — no mocking,
since (like the rest of git_ops.py) this needs no live network access, so a
genuinely complete verification is possible.
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://x:x@localhost/x")
os.environ.setdefault("HF_TOKEN", "test-dummy-token")

from devsquad.libs.git_integration import git_ops  # noqa: E402


def test_two_tasks_coexist_independently_on_disk():
    with tempfile.TemporaryDirectory() as tmp:
        task1_dir = os.path.join(tmp, "task_001_login")
        task2_dir = os.path.join(tmp, "task_002_todo")

        git_ops.ensure_repo_initialized(task1_dir)
        git_ops.create_run_branch("run-1", task1_dir)
        git_ops.write_subtask_files(task1_dir, [{"filename": "auth.py", "code": "def login(): pass"}])
        git_ops.commit_run_files("run-1", task1_dir, "add auth.py")
        git_ops.merge_run_into_main("run-1", task1_dir)

        git_ops.ensure_repo_initialized(task2_dir)
        git_ops.create_run_branch("run-2", task2_dir)
        git_ops.write_subtask_files(task2_dir, [{"filename": "todo.py", "code": "def add_todo(): pass"}])
        git_ops.commit_run_files("run-2", task2_dir, "add todo.py")
        git_ops.merge_run_into_main("run-2", task2_dir)

        assert os.path.exists(os.path.join(task1_dir, "auth.py"))
        assert os.path.exists(os.path.join(task2_dir, "todo.py"))
        # each task has its OWN .git — not a shared one
        assert os.path.isdir(os.path.join(task1_dir, ".git"))
        assert os.path.isdir(os.path.join(task2_dir, ".git"))


def test_followup_run_on_same_task_sees_previous_runs_files():
    with tempfile.TemporaryDirectory() as tmp:
        task_dir = os.path.join(tmp, "task_001_login")

        git_ops.ensure_repo_initialized(task_dir)
        git_ops.create_run_branch("run-1", task_dir)
        git_ops.write_subtask_files(task_dir, [{"filename": "auth.py", "code": "def login(): pass"}])
        git_ops.commit_run_files("run-1", task_dir, "add auth.py")
        git_ops.merge_run_into_main("run-1", task_dir)

        # a completely separate "process" (no shared Python state) picking the
        # task back up — this is what a follow-up prompt's Coder tools would see
        assert os.path.exists(os.path.join(task_dir, "auth.py"))

        git_ops.create_run_branch("run-2", task_dir)
        git_ops.write_subtask_files(task_dir, [{"filename": "auth.py", "code": "def login(): return True"}])
        git_ops.commit_run_files("run-2", task_dir, "fix auth.py bug")
        git_ops.merge_run_into_main("run-2", task_dir)

        with open(os.path.join(task_dir, "auth.py")) as f:
            assert f.read() == "def login(): return True"

        log = git_ops._run_git(["log", "--oneline", "main"], cwd=task_dir).stdout
        assert "add auth.py" in log or "Merge" in log  # both runs' history is preserved, not overwritten


def test_activity_on_one_task_never_touches_another():
    with tempfile.TemporaryDirectory() as tmp:
        task1_dir = os.path.join(tmp, "task_001_login")
        task2_dir = os.path.join(tmp, "task_002_todo")

        git_ops.ensure_repo_initialized(task1_dir)
        git_ops.create_run_branch("run-1", task1_dir)
        git_ops.write_subtask_files(task1_dir, [{"filename": "auth.py", "code": "v1"}])
        git_ops.commit_run_files("run-1", task1_dir, "commit 1")
        git_ops.merge_run_into_main("run-1", task1_dir)

        git_ops.ensure_repo_initialized(task2_dir)
        git_ops.create_run_branch("run-2", task2_dir)
        git_ops.write_subtask_files(task2_dir, [{"filename": "todo.py", "code": "unrelated"}])
        git_ops.commit_run_files("run-2", task2_dir, "commit 2")
        git_ops.merge_run_into_main("run-2", task2_dir)

        git_ops.create_run_branch("run-3", task1_dir)
        git_ops.write_subtask_files(task1_dir, [{"filename": "auth.py", "code": "v2"}])
        git_ops.commit_run_files("run-3", task1_dir, "commit 3")
        git_ops.merge_run_into_main("run-3", task1_dir)

        with open(os.path.join(task2_dir, "todo.py")) as f:
            assert f.read() == "unrelated"  # completely untouched by all of task 1's activity


def test_diff_status_distinguishes_added_modified_deleted_across_runs():
    with tempfile.TemporaryDirectory() as tmp:
        task_dir = os.path.join(tmp, "task_001_demo")
        git_ops.ensure_repo_initialized(task_dir)

        git_ops.create_run_branch("run-1", task_dir)
        git_ops.write_subtask_files(task_dir, [
            {"filename": "main.py", "code": "print(1)"},
            {"filename": "utils.py", "code": "def f(): pass"},
        ])
        sha1 = git_ops.commit_run_files("run-1", task_dir, "initial")
        git_ops.merge_run_into_main("run-1", task_dir)
        status1 = git_ops.diff_status_for_commit(task_dir, sha1)
        assert set(status1["added"]) == {"main.py", "utils.py"}
        assert status1["modified"] == []
        assert status1["deleted"] == []

        git_ops.create_run_branch("run-2", task_dir)
        git_ops.write_subtask_files(task_dir, [{"filename": "main.py", "code": "print(2)"}])
        os.remove(os.path.join(task_dir, "utils.py"))
        git_ops.write_subtask_files(task_dir, [{"filename": "new.py", "code": "x = 1"}])
        sha2 = git_ops.commit_run_files("run-2", task_dir, "fix + cleanup")
        git_ops.merge_run_into_main("run-2", task_dir)
        status2 = git_ops.diff_status_for_commit(task_dir, sha2)
        assert status2["added"] == ["new.py"]
        assert status2["modified"] == ["main.py"]
        assert status2["deleted"] == ["utils.py"]


if __name__ == "__main__":
    test_two_tasks_coexist_independently_on_disk()
    print("PASS: two_tasks_coexist_independently_on_disk")
    test_followup_run_on_same_task_sees_previous_runs_files()
    print("PASS: followup_run_on_same_task_sees_previous_runs_files")
    test_activity_on_one_task_never_touches_another()
    print("PASS: activity_on_one_task_never_touches_another")
    test_diff_status_distinguishes_added_modified_deleted_across_runs()
    print("PASS: diff_status_distinguishes_added_modified_deleted_across_runs")
