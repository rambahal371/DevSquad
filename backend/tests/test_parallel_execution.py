"""
Verifies _topological_levels() (level-grouping for parallel execution) and
run_full_pipeline()'s actual concurrent behavior — that independent subtasks
really do run at the same time now, not just that the scheduling logic looks
right on paper.
"""
import os
import sys
import time
from dataclasses import dataclass, field
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://x:x@localhost/x")
os.environ.setdefault("HF_TOKEN", "test-dummy-token")

from devsquad.orchestrator.graph import _topological_levels, run_full_pipeline, settings  # noqa: E402


@dataclass
class FakeSubtask:
    id: str
    depends_on: list = field(default_factory=list)
    status: str = "pending"


# --- _topological_levels: pure logic, no mocks needed ---

def test_independent_subtasks_form_one_level():
    a, b, c = FakeSubtask("a"), FakeSubtask("b"), FakeSubtask("c")
    levels = _topological_levels([a, b, c])
    assert len(levels) == 1
    assert {st.id for st in levels[0]} == {"a", "b", "c"}


def test_linear_chain_forms_one_level_each():
    a, b, c = FakeSubtask("a"), FakeSubtask("b", ["a"]), FakeSubtask("c", ["b"])
    levels = _topological_levels([c, b, a])
    assert [ [st.id for st in level] for level in levels ] == [["a"], ["b"], ["c"]]


def test_diamond_forms_three_levels_with_middle_pair_together():
    a = FakeSubtask("a")
    b = FakeSubtask("b", ["a"])
    c = FakeSubtask("c", ["a"])
    d = FakeSubtask("d", ["b", "c"])
    levels = _topological_levels([d, c, b, a])
    assert len(levels) == 3
    assert [st.id for st in levels[0]] == ["a"]
    assert {st.id for st in levels[1]} == {"b", "c"}  # b and c are independent of each other -> same level
    assert [st.id for st in levels[2]] == ["d"]


def test_cycle_and_unresolvable_dependency_excluded_same_as_topological_order():
    a = FakeSubtask("a", ["b"])
    b = FakeSubtask("b", ["a"])  # cycle
    c = FakeSubtask("c", ["nonexistent"])  # unresolvable
    d = FakeSubtask("d")  # fine, independent
    levels = _topological_levels([a, b, c, d])
    all_ids = {st.id for level in levels for st in level}
    assert all_ids == {"d"}  # only d resolves; a/b/c never do


# --- run_full_pipeline: proves subtasks in the same level actually run concurrently ---

class FakeTask:
    id = "task-1"
    slug = "task_001_test"


class FakeDBBase:
    def add(self, obj): pass
    def query(self, model):
        class Q:
            def filter(self, *a, **k): return self
            def all(self): return []
        return Q()
    def commit(self): pass
    def expire_all(self): pass


def test_independent_subtasks_actually_run_concurrently():
    """
    Each fake subtask 'processing' sleeps 0.2s. 3 independent subtasks run
    sequentially would take >=0.6s; run concurrently (SUBTASK_PARALLELISM>=3)
    should take well under that — this is a real wall-clock timing check,
    not just an assertion that the scheduling code looks right.
    """
    settings.SUBTASK_PARALLELISM = 3

    class FakeRun:
        id = "run-1"
        repo_id = None
        feature_request = "test"
        status = "planning"

    fake_run = FakeRun()
    fake_subtasks = [FakeSubtask("a"), FakeSubtask("b"), FakeSubtask("c")]

    def fake_run_subtask_in_new_session(run_id, subtask_id):
        time.sleep(0.2)  # simulates real work (LLM calls, sandbox execution)

    with patch("devsquad.orchestrator.graph.run_routing", return_value=(FakeTask(), fake_subtasks)), \
         patch("devsquad.orchestrator.graph.git_ops") as _mock_git, \
         patch("devsquad.orchestrator.graph._run_subtask_in_new_session", side_effect=fake_run_subtask_in_new_session):
        _mock_git.begin_run_branch.return_value = "devsquad/run-1"
        _mock_git.commit_all.return_value = None
        start = time.monotonic()
        run_full_pipeline(FakeDBBase(), fake_run)
        elapsed = time.monotonic() - start

    assert elapsed < 0.5, f"expected concurrent execution (<0.5s for 3x0.2s work), took {elapsed:.2f}s"


def test_single_subtask_level_still_completes_correctly():
    """
    A level with exactly one subtask now ALSO goes through the thread pool
    (changed from an earlier version that special-cased it as a direct call)
    — this is intentional: it's the most common case (a simple prompt with
    one subtask) and needs the same SUBTASK_TIMEOUT_SECONDS protection as
    everything else, not an exemption from it.
    """
    class FakeRun:
        id = "run-1"
        repo_id = None
        feature_request = "test"
        status = "planning"

    fake_run = FakeRun()
    only_subtask = FakeSubtask("solo")
    calls = []

    with patch("devsquad.orchestrator.graph.run_routing", return_value=(FakeTask(), [only_subtask])), \
         patch("devsquad.orchestrator.graph.git_ops") as _mock_git, \
         patch("devsquad.orchestrator.graph._run_subtask_in_new_session",
               side_effect=lambda run_id, subtask_id: calls.append(subtask_id)):
        _mock_git.begin_run_branch.return_value = "devsquad/run-1"
        _mock_git.commit_all.return_value = None
        run_full_pipeline(FakeDBBase(), fake_run)

    assert calls == ["solo"]


def test_subtask_exceeding_timeout_is_marked_needs_human_review_not_hung_forever():
    """
    Real proof the defense-in-depth timeout actually works: a worker that
    never returns doesn't hang run_full_pipeline forever — it's marked
    needs_human_review after SUBTASK_TIMEOUT_SECONDS and the pipeline moves
    on. Uses a short timeout (0.3s) so this test itself stays fast.
    """
    settings.SUBTASK_TIMEOUT_SECONDS = 0.3

    class FakeRun:
        id = "run-1"
        repo_id = None
        feature_request = "test"
        status = "planning"

    class FakeSubtaskRow:
        def __init__(self, id):
            self.id = id
            self.status = "coding"  # simulates a subtask genuinely stuck mid-processing

    stuck_subtask_row = FakeSubtaskRow("stuck-1")

    class FakeDB(FakeDBBase):
        def query(self, model):
            class Q:
                def filter(self, *a, **k): return self
                def all(self): return [stuck_subtask_row]
            return Q()

    class FakeSessionLocal:
        def query(self, model):
            class Q:
                def filter(self, *a, **k): return self
                def first(self): return stuck_subtask_row
            return Q()
        def commit(self): pass
        def close(self): pass

    def never_returns(run_id, subtask_id):
        time.sleep(5)  # far longer than the 0.3s timeout — simulates a genuine hang

    with patch("devsquad.orchestrator.graph.run_routing", return_value=(FakeTask(), [FakeSubtask("stuck-1")])), \
         patch("devsquad.orchestrator.graph.git_ops") as _mock_git, \
         patch("devsquad.orchestrator.graph._run_subtask_in_new_session", side_effect=never_returns), \
         patch("devsquad.db.database.SessionLocal", return_value=FakeSessionLocal()):
        _mock_git.begin_run_branch.return_value = "devsquad/run-1"
        _mock_git.commit_all.return_value = None
        start = time.monotonic()
        run_full_pipeline(FakeDB(), FakeRun())
        elapsed = time.monotonic() - start

    assert elapsed < 2, f"expected the pipeline to give up around the 0.3s timeout, took {elapsed:.1f}s"
    assert stuck_subtask_row.status == "needs_human_review"
    settings.SUBTASK_TIMEOUT_SECONDS = 600  # restore default


if __name__ == "__main__":
    test_independent_subtasks_form_one_level()
    print("PASS: independent_subtasks_form_one_level")
    test_linear_chain_forms_one_level_each()
    print("PASS: linear_chain_forms_one_level_each")
    test_diamond_forms_three_levels_with_middle_pair_together()
    print("PASS: diamond_forms_three_levels_with_middle_pair_together")
    test_cycle_and_unresolvable_dependency_excluded_same_as_topological_order()
    print("PASS: cycle_and_unresolvable_dependency_excluded_same_as_topological_order")
    test_independent_subtasks_actually_run_concurrently()
    print("PASS: independent_subtasks_actually_run_concurrently (real wall-clock timing)")
    test_single_subtask_level_still_completes_correctly()
    print("PASS: single_subtask_level_still_completes_correctly")
    test_subtask_exceeding_timeout_is_marked_needs_human_review_not_hung_forever()
    print("PASS: subtask_exceeding_timeout_is_marked_needs_human_review_not_hung_forever (real wall-clock proof)")
