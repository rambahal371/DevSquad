"""
Tests eval/run_eval.py's new metrics logic (_scenario_metrics, _write_report,
_append_history, _load_history) against fake/seeded data — decoupled from a
real Postgres query engine (RunMetric/AgentEvent use Postgres-specific
UUID/JSONB column types that don't map cleanly to SQLite for a lightweight
test), so this verifies the AGGREGATION MATH and file I/O are correct, not
real SQL query behavior. The full run_eval() end-to-end flow needs a real
LLM key + Postgres and is not exercised here — see the honest note at the
top of run_eval.py.
"""
import json
import os
import sys
import tempfile
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://x:x@localhost/x")
os.environ.setdefault("HF_TOKEN", "test-dummy-token")

from devsquad.eval import run_eval as ev  # noqa: E402


class FakeQuery:
    def __init__(self, rows):
        self.rows = rows

    def filter(self, *args, **kwargs):
        return self  # test seeds exactly the rows for the run_id being queried

    def all(self):
        return self.rows


class FakeDB:
    def __init__(self, metrics, events):
        self._metrics = metrics
        self._events = events

    def query(self, model):
        name = getattr(model, "__name__", "")
        if name == "RunMetric":
            return FakeQuery(self._metrics)
        if name == "AgentEvent":
            return FakeQuery(self._events)
        return FakeQuery([])


def test_scenario_metrics_aggregates_tokens_cost_duration():
    metrics = [
        SimpleNamespace(tokens_used=100, estimated_cost_cents=5, duration_ms=200),
        SimpleNamespace(tokens_used=50, estimated_cost_cents=2, duration_ms=100),
        SimpleNamespace(tokens_used=None, estimated_cost_cents=None, duration_ms=50),  # missing values shouldn't crash the sum
    ]
    db = FakeDB(metrics, events=[])
    agg = ev._scenario_metrics(db, "run-1")
    assert agg["total_tokens"] == 150
    assert agg["estimated_cost_cents"] == 7
    assert agg["total_duration_ms"] == 350


def test_scenario_metrics_counts_tool_calls_from_code_generated_events():
    events = [
        SimpleNamespace(event_type="code_generated", payload={
            "tool_calls": [{"name": "search_codebase"}, {"name": "run_tests"}, {"name": "finish"}],
        }),
        SimpleNamespace(event_type="code_generated", payload={"tool_calls": [{"name": "finish"}]}),
        SimpleNamespace(event_type="review_result", payload={}),  # wrong event_type — should be ignored by the fake filter in a real query, but our FakeQuery returns everything passed in, so this specifically tests .get() safety on a payload with no tool_calls key
    ]
    db = FakeDB(metrics=[], events=events)
    agg = ev._scenario_metrics(db, "run-1")
    assert agg["tool_calls_used"] == 4  # 3 + 1; the review_result event contributes 0 via .get(..., []) default


def test_write_report_includes_totals_and_table(tmp_path=None):
    results = [
        {"id": "s1", "success": True, "max_fix_attempts": 1, "duration_s": 2.5,
         "total_tokens": 500, "estimated_cost_cents": 10, "tool_calls_used": 3, "total_duration_ms": 1000},
        {"id": "s2", "success": False, "max_fix_attempts": 3, "duration_s": 8.1,
         "total_tokens": 1200, "estimated_cost_cents": 30, "tool_calls_used": 7, "total_duration_ms": 4000},
    ]
    orig_report_file, orig_history_file = ev.REPORT_FILE, ev.HISTORY_FILE
    with tempfile.TemporaryDirectory() as tmp:
        ev.REPORT_FILE = os.path.join(tmp, "report.md")
        ev.HISTORY_FILE = os.path.join(tmp, "history.json")
        try:
            ev._write_report(results)
            with open(ev.REPORT_FILE, encoding="utf-8") as f:
                content = f.read()
            assert "Success rate: 1/2 (50%)" in content
            assert "Total tokens: 1700" in content
            assert "s1" in content and "s2" in content
        finally:
            ev.REPORT_FILE, ev.HISTORY_FILE = orig_report_file, orig_history_file


def test_history_roundtrip_and_cap_at_50():
    results = [
        {"id": "s1", "success": True, "max_fix_attempts": 1, "duration_s": 1.0,
         "total_tokens": 100, "estimated_cost_cents": 1, "tool_calls_used": 2, "total_duration_ms": 500},
    ]
    orig_history_file = ev.HISTORY_FILE
    with tempfile.TemporaryDirectory() as tmp:
        ev.HISTORY_FILE = os.path.join(tmp, "history.json")
        try:
            assert ev._load_history() == []
            for _ in range(55):
                ev._append_history(results)
            history = ev._load_history()
            assert len(history) == 50  # capped, not unbounded
            assert history[-1]["success_rate"] == 100
            assert history[-1]["total_tokens"] == 100
        finally:
            ev.HISTORY_FILE = orig_history_file


if __name__ == "__main__":
    test_scenario_metrics_aggregates_tokens_cost_duration()
    print("PASS: scenario_metrics_aggregates_tokens_cost_duration")
    test_scenario_metrics_counts_tool_calls_from_code_generated_events()
    print("PASS: scenario_metrics_counts_tool_calls_from_code_generated_events")
    test_write_report_includes_totals_and_table()
    print("PASS: write_report_includes_totals_and_table")
    test_history_roundtrip_and_cap_at_50()
    print("PASS: history_roundtrip_and_cap_at_50")
