"""
Builds the structured "change summary" for a run: task, files created/
modified/deleted, errors found/fixed, validation result, and remaining
issues. Kept as a pure function (no DB session, no FastAPI dependencies) so
it's directly unit-testable — api/main.py's GET /tasks/{run_id}/summary
gathers the DB rows and git diff, then hands them to this.
"""


def build_change_summary(run, task, subtasks, events, files_changed: dict) -> dict:
    errors_found = []
    for e in events:
        if e.event_type == "review_result" and not e.payload.get("approved", True):
            errors_found.extend(e.payload.get("issues") or [])

    rejected_finishes = 0
    tests_run = 0
    tests_passed = 0
    for e in events:
        if e.event_type != "code_generated":
            continue
        for tc in (e.payload.get("tool_calls") or []):
            if tc.get("name") == "finish_rejected":
                rejected_finishes += 1
            elif tc.get("name") == "run_tests":
                tests_run += 1
                if tc.get("result") == "passed":
                    tests_passed += 1

    subtasks_fixed_after_retry = sum(1 for s in subtasks if s.status == "passed" and s.attempt_count > 1)

    remaining_issues = []
    for s in subtasks:
        if s.status == "needs_human_review":
            remaining_issues.append(
                f"Subtask '{s.description[:60]}' needs human review after {s.attempt_count} attempt(s)"
            )
        elif s.status == "awaiting_guidance":
            remaining_issues.append(f"Subtask '{s.description[:60]}' is awaiting your guidance")

    git_failed_event = next((e for e in events if e.event_type == "git_commit_failed"), None)
    if git_failed_event:
        remaining_issues.append(f"Git commit failed: {git_failed_event.payload.get('error')}")

    return {
        "run_id": run.id,
        "project": {"id": task.id, "slug": task.slug, "name": task.name} if task else None,
        "status": run.status,
        "files_created": files_changed.get("added", []),
        "files_modified": files_changed.get("modified", []),
        "files_deleted": files_changed.get("deleted", []),
        "errors_found": errors_found,
        "finish_attempts_rejected_for_unverified_code": rejected_finishes,
        "subtasks_fixed_after_retry": subtasks_fixed_after_retry,
        "validation": {"tests_run": tests_run, "tests_passed": tests_passed},
        "remaining_issues": remaining_issues,
    }
