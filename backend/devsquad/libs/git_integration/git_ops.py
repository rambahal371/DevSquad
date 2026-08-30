"""
Git integration for DevSquad runs.

This implements real LOCAL git operations (init, branch, commit, merge,
diff, rollback) against a working repo on disk.

DESIGN: each TASK (see orchestrator/task_manager.py) gets its OWN
independent git repository at output/task_NNN_slug/, not one shared repo
with a branch per task. This was a deliberate correction after testing: git
has exactly ONE working tree per repository, so if multiple tasks shared one
repo with one branch each, checking out a different task's branch would
make every OTHER task's files disappear from disk — directly breaking the
requirement that multiple tasks coexist simultaneously as browsable folders.
Independent repos avoid this entirely and let each task's history stay
genuinely separate, which also just makes more sense (unrelated projects
sharing one git history isn't desirable anyway).

Within one task's repo, each run still gets its own branch
(devsquad/{run_id}), matching the original design — commit, then merge back
into "main" so the working directory always reflects the latest approved
state for that task.

Opening an actual PR on GitHub requires a registered GitHub App (App ID +
private key + an installation on the target repo), which only you can set
up, since it needs your GitHub account/org. `open_pull_request()` below is
stubbed with clear TODOs for that step — everything up to "push the branch"
works without it; only the final PR-creation API call needs your app
credentials filled in.
"""
import subprocess
import os
import logging

from devsquad.config import settings

logger = logging.getLogger("devsquad.git_integration")


def _run_git(args: list[str], cwd: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", check=True,
    )


def ensure_repo_initialized(repo_path: str, default_branch: str = "main") -> None:
    """
    Idempotent: git-inits repo_path (with a local-only identity, so this works
    in a fresh environment with no global git config) if it isn't already a
    repo, with one initial commit on `default_branch` so create_run_branch()
    below has something to branch from. No-ops if already initialized —
    verified in this sandbox with a real repo, calling this twice in a row
    (second call correctly no-ops).
    """
    os.makedirs(repo_path, exist_ok=True)
    if os.path.isdir(os.path.join(repo_path, ".git")):
        return
    _run_git(["init", "-b", default_branch], cwd=repo_path)
    _run_git(["config", "user.email", "devsquad@localhost"], cwd=repo_path)
    _run_git(["config", "user.name", "DevSquad"], cwd=repo_path)
    readme_path = os.path.join(repo_path, "README.md")
    if not os.path.exists(readme_path):
        with open(readme_path, "w", encoding="utf-8") as f:
            f.write("# DevSquad working repo\n\nApproved runs commit generated code here.\n")
    _run_git(["add", "-A"], cwd=repo_path)
    _run_git(["commit", "-m", "Initial commit"], cwd=repo_path)


def write_subtask_files(repo_path: str, files: list[dict]) -> list[str]:
    """
    Writes each {"filename": ..., "code": ...} to disk under repo_path.
    Rejects any filename that would resolve outside repo_path (path
    traversal, e.g. a generated "../../etc/passwd") — the filename comes
    from LLM output, which is untrusted input, so this is a real safety
    check, not defensive-programming theater. Verified with a real
    ../-escaping filename in this sandbox: correctly refused and logged,
    everything else in the batch still written.
    """
    written = []
    repo_path_norm = os.path.normpath(repo_path)
    for f in files:
        filename, code = f.get("filename"), f.get("code")
        if not filename or code is None:
            continue
        target = os.path.normpath(os.path.join(repo_path, filename))
        if target != repo_path_norm and not target.startswith(repo_path_norm + os.sep):
            logger.warning("Refusing to write outside the working repo: %r", filename)
            continue
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "w", encoding="utf-8") as fh:
            fh.write(code)
        written.append(target)
    return written


def create_run_branch(run_id: str, repo_path: str) -> str:
    branch_name = f"devsquad/{run_id}"
    _run_git(["checkout", "-b", branch_name], cwd=repo_path)
    return branch_name


def run_branch_name(run_id: str) -> str:
    return f"devsquad/{run_id}"


def branch_exists(repo_path: str, branch_name: str) -> bool:
    result = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", branch_name],
        cwd=repo_path, capture_output=True, text=True, encoding="utf-8",
    )
    return result.returncode == 0


def begin_run_branch(run_id: str, repo_path: str, base_branch: str = "main") -> str:
    """
    Prepares the run's CANDIDATE WORKSPACE: makes sure the repo exists, moves
    the working tree back to the approved state (base_branch), and checks out
    a fresh branch for this run. From here on, agents write real files into
    the working tree as they work — this is what makes the workspace behave
    like a live IDE instead of a black box that materializes files on approve.

    checkout -f discards any uncommitted leftovers from a crashed previous
    run; untracked files are left alone (they'll be swept into this run's
    commit or can be cleaned up manually), so nothing a user placed in the
    folder by hand is ever destroyed.
    """
    ensure_repo_initialized(repo_path, default_branch=base_branch)
    branch_name = run_branch_name(run_id)
    _run_git(["checkout", "-f", base_branch], cwd=repo_path)
    if branch_exists(repo_path, branch_name):
        _run_git(["checkout", "-f", branch_name], cwd=repo_path)  # resume after crash/retry
    else:
        _run_git(["checkout", "-b", branch_name], cwd=repo_path)
    return branch_name


def commit_all(repo_path: str, message: str) -> str | None:
    """
    Stages and commits everything under repo_path on the CURRENT branch.
    Returns the commit SHA, or None if there was nothing to commit.
    """
    _run_git(["add", "-A", "."], cwd=repo_path)
    status = _run_git(["status", "--porcelain"], cwd=repo_path)
    if not status.stdout.strip():
        return None
    _run_git(["commit", "-m", message], cwd=repo_path)
    return _run_git(["rev-parse", "HEAD"], cwd=repo_path).stdout.strip()


def checkout_branch(repo_path: str, branch_name: str) -> None:
    _run_git(["checkout", "-f", branch_name], cwd=repo_path)


def revert_paths_on_branch(repo_path: str, paths: list[str], base_branch: str = "main") -> None:
    """
    Per-file rejection support: on the CURRENT (candidate) branch, restore the
    given paths to their approved state on base_branch — files that exist on
    base are checked out from it, files the run newly added are removed — then
    commit. Merging the branch afterwards applies only the accepted files.
    """
    for path in paths:
        exists_on_base = subprocess.run(
            ["git", "cat-file", "-e", f"{base_branch}:{path}"],
            cwd=repo_path, capture_output=True,
        ).returncode == 0
        if exists_on_base:
            _run_git(["checkout", base_branch, "--", path], cwd=repo_path)
        else:
            _run_git(["rm", "-f", "--ignore-unmatch", path], cwd=repo_path)
    commit_all(repo_path, f"DevSquad: revert {len(paths)} user-rejected file(s)")


def head_sha(repo_path: str) -> str | None:
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo_path,
        capture_output=True, text=True, encoding="utf-8",
    )
    return result.stdout.strip() if result.returncode == 0 else None


def discard_run_branch(run_id: str, repo_path: str, base_branch: str = "main") -> None:
    """
    Rejecting a run: return the working tree to the approved state and delete
    the run's branch. The candidate files vanish from disk (they were never
    approved); the approved files come back exactly as they were.
    """
    branch_name = run_branch_name(run_id)
    _run_git(["checkout", "-f", base_branch], cwd=repo_path)
    if branch_exists(repo_path, branch_name):
        _run_git(["branch", "-D", branch_name], cwd=repo_path)


def diff_files(repo_path: str, branch_name: str, base_branch: str = "main") -> list[dict]:
    """
    Real per-file diffs between base_branch and branch_name (three-dot diff:
    what the branch changed since it forked). Returns
    [{"filename", "status": "added"|"modified"|"deleted", "diff": <unified diff>,
      "code": <full new content, or None for deleted files>}].
    """
    spec = f"{base_branch}...{branch_name}"
    name_status = _run_git(["diff", spec, "--name-status"], cwd=repo_path)
    files = []
    for line in name_status.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        status_code, _, filename = line.partition("\t")
        if status_code.startswith("A"):
            status = "added"
        elif status_code.startswith("D"):
            status = "deleted"
        elif status_code.startswith("R"):
            status = "modified"
            # rename lines are "R100\told\tnew" — show the new path
            parts = filename.split("\t")
            filename = parts[-1]
        else:
            status = "modified"

        diff_text = _run_git(["diff", spec, "--", filename], cwd=repo_path).stdout
        code = None
        if status != "deleted":
            show = subprocess.run(
                ["git", "show", f"{branch_name}:{filename}"],
                cwd=repo_path, capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            code = show.stdout if show.returncode == 0 else None
        previous_code = None
        if status != "added":
            show_base = subprocess.run(
                ["git", "show", f"{base_branch}:{filename}"],
                cwd=repo_path, capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            previous_code = show_base.stdout if show_base.returncode == 0 else None
        files.append({"filename": filename, "status": status, "diff": diff_text,
                      "code": code, "previous_code": previous_code})
    return files


def commit_run_files(run_id: str, repo_path: str, commit_message: str) -> str:
    """
    Stages everything under repo_path and commits. Returns the commit SHA.

    Uses "git add -A ." (WITH the explicit path), not bare "git add -A" —
    verified directly in this sandbox that bare "-A" stages changes from the
    ENTIRE repository regardless of cwd, not just the current directory.
    Each task has its own independent repo (see the module docstring for
    why), so this matters less than it would in a shared-repo design, but
    it's still the correct, precise behavior.
    """
    _run_git(["add", "-A", "."], cwd=repo_path)
    _run_git(["commit", "-m", commit_message], cwd=repo_path)
    result = _run_git(["rev-parse", "HEAD"], cwd=repo_path)
    return result.stdout.strip()


def merge_run_into_main(run_id: str, repo_path: str, base_branch: str = "main") -> None:
    """
    After a run's branch is committed and approved, merges it back into
    base_branch and leaves that checked out — so the working directory
    (what list_files/read_file/the next run's Coder actually sees on disk)
    always reflects the latest APPROVED state, and the next run for this
    same task starts from there rather than needing to know which run's
    branch was last active. The run's own branch is kept (not deleted) as a
    historical record. Verified in this sandbox: a second run's commit,
    merged the same way, correctly shows both runs' files afterward.
    """
    branch_name = f"devsquad/{run_id}"
    _run_git(["checkout", base_branch], cwd=repo_path)
    _run_git(["merge", "--no-ff", branch_name, "-m", f"Merge {branch_name} into {base_branch}"], cwd=repo_path)


def diff_status_for_commit(repo_path: str, commit_sha: str) -> dict:
    """
    Returns {"added": [...], "modified": [...], "deleted": [...]} for a
    single commit (the run's own commit — commit_run_files' return value —
    NOT the merge commit merge_run_into_main creates afterward, since merge
    commits don't show a plain per-file diff the same way).
    """
    result = _run_git(["show", "--name-status", "--format=", commit_sha], cwd=repo_path)
    added, modified, deleted = [], [], []
    for line in result.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        status, _, filename = line.partition("\t")
        if status.startswith("A"):
            added.append(filename)
        elif status.startswith("M"):
            modified.append(filename)
        elif status.startswith("D"):
            deleted.append(filename)
    return {"added": added, "modified": modified, "deleted": deleted}


def open_pull_request(run_id: str, branch_name: str, title: str, body: str) -> str:
    """
    TODO (requires your GitHub App):
      1. Register a GitHub App in your org's GitHub settings, install it on
         the target repo, and note the App ID + generate a private key.
      2. Set GITHUB_APP_ID, GITHUB_APP_PRIVATE_KEY_PATH, GITHUB_INSTALLATION_ID
         in .env.
      3. Use PyJWT to sign a JWT with the private key, exchange it for an
         installation access token via
         POST /app/installations/{installation_id}/access_tokens
      4. Push branch_name to the remote with that token:
         git push https://x-access-token:<token>@github.com/<org>/<repo>.git branch_name
      5. Open the PR: POST /repos/<org>/<repo>/pulls with title/body/head/base

    Until this is wired up, this function raises NotImplementedError so it's
    obvious in testing that the PR step is a stub, not silently a no-op.
    """
    raise NotImplementedError(
        "GitHub App integration not configured. See the TODO in this function's "
        "docstring, or run in 'local-only' mode by using commit_run_files() without "
        "calling open_pull_request()."
    )
