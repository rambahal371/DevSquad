"""
Real end-to-end test of the git integration (libs/git_integration/git_ops.py)
against an actual temporary git repo — no mocking, since unlike every other
live-service integration in this codebase, git needs no network access, so
this is one place a genuinely complete verification is possible.
"""
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://x:x@localhost/x")
os.environ.setdefault("HF_TOKEN", "test-dummy-token")

from devsquad.libs.git_integration import git_ops  # noqa: E402


def test_ensure_repo_initialized_creates_repo_with_initial_commit():
    with tempfile.TemporaryDirectory() as tmp:
        repo_path = os.path.join(tmp, "repo")
        git_ops.ensure_repo_initialized(repo_path)
        assert os.path.isdir(os.path.join(repo_path, ".git"))
        log = git_ops._run_git(["log", "--oneline"], cwd=repo_path)
        assert "Initial commit" in log.stdout


def test_ensure_repo_initialized_is_idempotent():
    with tempfile.TemporaryDirectory() as tmp:
        repo_path = os.path.join(tmp, "repo")
        git_ops.ensure_repo_initialized(repo_path)
        first_commits = git_ops._run_git(["log", "--oneline"], cwd=repo_path).stdout
        git_ops.ensure_repo_initialized(repo_path)  # should no-op, not error or add a second commit
        second_commits = git_ops._run_git(["log", "--oneline"], cwd=repo_path).stdout
        assert first_commits == second_commits


def test_write_subtask_files_writes_to_disk():
    with tempfile.TemporaryDirectory() as tmp:
        files = [
            {"filename": "solution.py", "code": "def f():\n    return 1\n"},
            {"filename": "nested/dir/helper.py", "code": "x = 1\n"},
        ]
        written = git_ops.write_subtask_files(tmp, files)
        assert len(written) == 2
        with open(os.path.join(tmp, "solution.py")) as f:
            assert f.read() == "def f():\n    return 1\n"
        assert os.path.exists(os.path.join(tmp, "nested/dir/helper.py"))


def test_write_subtask_files_refuses_path_traversal():
    with tempfile.TemporaryDirectory() as tmp:
        files = [
            {"filename": "../../../etc/evil.py", "code": "malicious = True"},
            {"filename": "safe.py", "code": "safe = True"},
        ]
        written = git_ops.write_subtask_files(tmp, files)
        assert len(written) == 1  # only safe.py written
        assert not os.path.exists(os.path.join(os.path.dirname(tmp), "etc", "evil.py"))
        assert os.path.exists(os.path.join(tmp, "safe.py"))


def test_full_approve_flow_branch_write_commit():
    """The exact sequence api/main.py's approve endpoint runs, end to end, against a real repo."""
    with tempfile.TemporaryDirectory() as tmp:
        repo_path = os.path.join(tmp, "repo")
        run_id = "test-run-123"
        files = [{"filename": "solution.py", "code": "def add(a, b):\n    return a + b\n"}]

        git_ops.ensure_repo_initialized(repo_path)
        branch_name = git_ops.create_run_branch(run_id, repo_path)
        git_ops.write_subtask_files(repo_path, files)
        commit_sha = git_ops.commit_run_files(run_id, repo_path, "DevSquad: add function")

        assert branch_name == f"devsquad/{run_id}"
        assert len(commit_sha) == 40  # a real SHA-1 hex digest

        current_branch = git_ops._run_git(["branch", "--show-current"], cwd=repo_path).stdout.strip()
        assert current_branch == branch_name

        diff = git_ops.diff_files(repo_path, branch_name, base_branch="main")
        assert any(f["filename"] == "solution.py" for f in diff)
        assert any("return a + b" in (f.get("code") or "") for f in diff)

        with open(os.path.join(repo_path, "solution.py")) as f:
            assert f.read() == "def add(a, b):\n    return a + b\n"


def test_rollback_removes_branch_and_returns_to_base():
    with tempfile.TemporaryDirectory() as tmp:
        repo_path = os.path.join(tmp, "repo")
        run_id = "test-run-456"
        git_ops.ensure_repo_initialized(repo_path)
        git_ops.create_run_branch(run_id, repo_path)
        git_ops.write_subtask_files(repo_path, [{"filename": "x.py", "code": "x = 1"}])
        git_ops.commit_run_files(run_id, repo_path, "test commit")

        git_ops.discard_run_branch(run_id, repo_path)

        current_branch = git_ops._run_git(["branch", "--show-current"], cwd=repo_path).stdout.strip()
        assert current_branch == "main"
        branches = git_ops._run_git(["branch"], cwd=repo_path).stdout
        assert f"devsquad/{run_id}" not in branches


def test_open_pull_request_still_correctly_stubbed():
    try:
        git_ops.open_pull_request("run-1", "devsquad/run-1", "title", "body")
        assert False, "expected NotImplementedError"
    except NotImplementedError:
        pass


if __name__ == "__main__":
    test_ensure_repo_initialized_creates_repo_with_initial_commit()
    print("PASS: ensure_repo_initialized_creates_repo_with_initial_commit")
    test_ensure_repo_initialized_is_idempotent()
    print("PASS: ensure_repo_initialized_is_idempotent")
    test_write_subtask_files_writes_to_disk()
    print("PASS: write_subtask_files_writes_to_disk")
    test_write_subtask_files_refuses_path_traversal()
    print("PASS: write_subtask_files_refuses_path_traversal")
    test_full_approve_flow_branch_write_commit()
    print("PASS: full_approve_flow_branch_write_commit")
    test_rollback_removes_branch_and_returns_to_base()
    print("PASS: rollback_removes_branch_and_returns_to_base")
    test_open_pull_request_still_correctly_stubbed()
    print("PASS: open_pull_request_still_correctly_stubbed")
    print("\nFull git flow verified end-to-end against real git — no mocking needed.")
