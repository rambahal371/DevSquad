"""
Evaluation harness. Runs the full pipeline against every scenario in
tasks.json, auto-approving the human gate (clearly logged as eval mode), and
reports success rate, fix-loop attempts, tool usage, token/cost usage, and
duration per scenario — plus a trend across eval runs over time
(eval/history.json), so you can show *improving* metrics as you tune
prompts, not just a single snapshot. This is your evidence layer for
demonstrating the system objectively rather than just "trust me, it works."

Usage: python -m devsquad.eval.run_eval

HONEST NOTE: this needs a real LLM API key and a real Postgres connection to
actually run (it exercises the real pipeline end to end) — neither is
available in the environment that extended this file with metrics/history
tracking, so the aggregation and reporting logic (_scenario_metrics,
_write_report, _append_history) is unit-tested directly against fake data
in tests/test_eval_metrics.py, but the full `run_eval()` end-to-end flow
itself is unverified here. Run it for real once you're ready to demo.
"""
import json
import time
import os
from datetime import datetime, timezone

from devsquad.db.database import SessionLocal
from devsquad.db.models import Run, Subtask, RunMetric, AgentEvent
from devsquad.orchestrator.graph import run_full_pipeline

TASKS_FILE = os.path.join(os.path.dirname(__file__), "tasks.json")
REPORT_FILE = os.path.join(os.path.dirname(__file__), "report.md")
HISTORY_FILE = os.path.join(os.path.dirname(__file__), "history.json")


def _scenario_metrics(db, run_id: str) -> dict:
    """Aggregates RunMetric + AgentEvent rows for one run into report-ready numbers."""
    metrics = db.query(RunMetric).filter(RunMetric.run_id == run_id).all()
    total_tokens = sum(m.tokens_used or 0 for m in metrics)
    total_cost_cents = sum(m.estimated_cost_cents or 0 for m in metrics)
    total_duration_ms = sum(m.duration_ms or 0 for m in metrics)

    code_events = db.query(AgentEvent).filter(
        AgentEvent.run_id == run_id, AgentEvent.event_type == "code_generated",
    ).all()
    tool_calls_used = sum(len((e.payload or {}).get("tool_calls", [])) for e in code_events)

    return {
        "total_tokens": total_tokens,
        "estimated_cost_cents": total_cost_cents,
        "total_duration_ms": total_duration_ms,
        "tool_calls_used": tool_calls_used,
    }


def run_eval():
    with open(TASKS_FILE, encoding="utf-8") as f:
        scenarios = json.load(f)

    results = []
    for scenario in scenarios:
        db = SessionLocal()
        start = time.monotonic()
        run = Run(feature_request=scenario["feature_request"], status="planning")
        db.add(run)
        db.commit()
        db.refresh(run)

        try:
            run_full_pipeline(db, run)
            db.refresh(run)
        except Exception as exc:  # noqa: BLE001
            run.status = "failed_llm_error"
            db.commit()
            print(f"[EVAL MODE] {scenario['id']} crashed: {exc}")

        duration_s = time.monotonic() - start
        subtasks = db.query(Subtask).filter(Subtask.run_id == run.id).all()
        max_attempts = max((s.attempt_count for s in subtasks), default=0)
        success = run.status == "awaiting_approval"  # all subtasks passed

        if success:
            run.status = "done"  # EVAL MODE — auto-approved, never do this outside eval
            db.commit()
            print(f"[EVAL MODE — auto-approved] {scenario['id']}")

        agg = _scenario_metrics(db, run.id)
        results.append({
            "id": scenario["id"], "success": success,
            "max_fix_attempts": max_attempts, "duration_s": round(duration_s, 1),
            **agg,
        })
        db.close()

    _write_report(results)
    _append_history(results)
    return results


def _write_report(results: list[dict]):
    success_count = sum(1 for r in results if r["success"])
    total_tokens = sum(r["total_tokens"] for r in results)
    total_cost_cents = sum(r["estimated_cost_cents"] for r in results)
    total_tool_calls = sum(r["tool_calls_used"] for r in results)

    lines = [
        "# DevSquad Evaluation Report", "",
        f"Success rate: {success_count}/{len(results)} ({100 * success_count / len(results):.0f}%)  ",
        f"Total tokens: {total_tokens} | Estimated cost: ${total_cost_cents / 100:.4f} | Total tool calls: {total_tool_calls}",
        "",
        "| Scenario | Success | Fix Attempts | Tool Calls | Tokens | Est. Cost | Duration (s) |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in results:
        lines.append(
            f"| {r['id']} | {'✅' if r['success'] else '❌'} | {r['max_fix_attempts']} | "
            f"{r['tool_calls_used']} | {r['total_tokens']} | ${r['estimated_cost_cents'] / 100:.4f} | {r['duration_s']} |"
        )

    history = _load_history()
    if history:
        lines += ["", "## Trend across eval runs", "",
                  "| Run | Success Rate | Avg Fix Attempts | Total Tokens |", "|---|---|---|---|"]
        for h in history[-10:]:
            lines.append(f"| {h['timestamp']} | {h['success_rate']}% | {h['avg_fix_attempts']} | {h['total_tokens']} |")

    with open(REPORT_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print(f"\nReport written to {REPORT_FILE}")


def _load_history() -> list[dict]:
    if not os.path.exists(HISTORY_FILE):
        return []
    with open(HISTORY_FILE, encoding="utf-8") as f:
        return json.load(f)


def _append_history(results: list[dict]) -> None:
    """
    Rolls this run's summary into history.json so the report can show a
    trend across eval runs over time instead of just one snapshot. Keeps the
    last 50 entries — a cadence, not an unbounded log.
    """
    history = _load_history()
    success_count = sum(1 for r in results if r["success"])
    history.append({
        "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "success_rate": round(100 * success_count / len(results)),
        "avg_fix_attempts": round(sum(r["max_fix_attempts"] for r in results) / len(results), 1),
        "total_tokens": sum(r["total_tokens"] for r in results),
    })
    history = history[-50:]
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history, f, indent=2)


if __name__ == "__main__":
    run_eval()
