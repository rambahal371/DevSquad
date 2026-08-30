"""
CLI entrypoint: run one feature request through the full pipeline and
prompt for approval in the terminal.

Usage: python -m devsquad.scripts.run_pipeline "Add a REST endpoint to..." [repo_id]

The run works exactly like an API-submitted one: the router picks (or
creates) a project workspace, agents write to a candidate git branch
inside it, and approval here merges that branch into main — the same
thing POST /tasks/{id}/approve does, minus per-file rejection (use the
web UI for that).
"""
import sys

from devsquad.db.database import SessionLocal
from devsquad.db.models import Run
from devsquad.orchestrator import task_manager
from devsquad.orchestrator.graph import run_full_pipeline
from devsquad.libs.git_integration import git_ops


def main():
    if len(sys.argv) < 2:
        print('Usage: python -m devsquad.scripts.run_pipeline "feature request text" [repo_id]')
        sys.exit(1)

    feature_request = sys.argv[1]
    repo_id = sys.argv[2] if len(sys.argv) > 2 else None
    db = SessionLocal()
    run = Run(feature_request=feature_request, repo_id=repo_id, status="planning")
    db.add(run)
    db.commit()
    db.refresh(run)
    print(f"Started run {run.id}")

    run_full_pipeline(db, run)
    db.refresh(run)
    print(f"Pipeline finished with status: {run.status}")

    if run.status == "awaiting_approval" and run.task:
        task_path = task_manager.task_dir(run.task)
        branch = git_ops.run_branch_name(run.id)

        if git_ops.branch_exists(task_path, branch):
            print(f"\n--- CANDIDATE CHANGES (branch {branch} vs main) ---\n")
            for f in git_ops.diff_files(task_path, branch):
                print(f"[{f['status']}] {f['filename']}")
                if f.get("diff"):
                    print(f["diff"])

            answer = input("\nApprove and merge these changes into main? (y/n): ").strip().lower()
            if answer == "y":
                git_ops.checkout_branch(task_path, branch)
                git_ops.commit_all(task_path, f"devsquad: final candidate for run {run.id}")
                git_ops.merge_run_into_main(run.id, task_path)
                run.status = "done"
                print(f"Approved — merged into main at {task_path}")
            else:
                git_ops.discard_run_branch(run.id, task_path)
                run.status = "rejected"
                print("Rejected — candidate branch discarded, workspace restored.")
        else:
            answer = input("\nNo candidate branch found. Mark run approved anyway? (y/n): ").strip().lower()
            run.status = "done" if answer == "y" else "rejected"
        db.commit()

    db.close()


if __name__ == "__main__":
    main()
