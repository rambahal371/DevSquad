"""
Verifies _topological_order() (orchestrator/graph.py) preserves the exact
semantics of the naive "loop until nothing progresses" scan it replaced.
"""
import os
import sys
from dataclasses import dataclass, field

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://x:x@localhost/x")
os.environ.setdefault("HF_TOKEN", "test-dummy-token")

from devsquad.orchestrator.graph import _topological_order  # noqa: E402


@dataclass
class FakeSubtask:
    id: str
    depends_on: list = field(default_factory=list)


def test_linear_chain():
    a, b, c = FakeSubtask("a"), FakeSubtask("b", ["a"]), FakeSubtask("c", ["b"])
    order = [st.id for st in _topological_order([c, b, a])]  # deliberately out of order input
    assert order == ["a", "b", "c"]


def test_diamond_dependency():
    #     a
    #    / \
    #   b   c
    #    \ /
    #     d
    a = FakeSubtask("a")
    b = FakeSubtask("b", ["a"])
    c = FakeSubtask("c", ["a"])
    d = FakeSubtask("d", ["b", "c"])
    order = [st.id for st in _topological_order([d, c, b, a])]
    assert order[0] == "a"
    assert order[-1] == "d"
    assert set(order[1:3]) == {"b", "c"}  # b/c in either order, both after a and before d


def test_independent_subtasks_all_included():
    a, b, c = FakeSubtask("a"), FakeSubtask("b"), FakeSubtask("c")
    order = [st.id for st in _topological_order([a, b, c])]
    assert set(order) == {"a", "b", "c"}


def test_cycle_leaves_involved_subtasks_out():
    a = FakeSubtask("a", ["b"])
    b = FakeSubtask("b", ["a"])
    c = FakeSubtask("c")  # not part of the cycle, should still be included
    order = [st.id for st in _topological_order([a, b, c])]
    assert order == ["c"]


def test_dependency_outside_run_blocks_forever():
    # depends_on references an id that isn't part of this run's subtasks at all
    a = FakeSubtask("a", ["nonexistent-id"])
    b = FakeSubtask("b")
    order = [st.id for st in _topological_order([a, b])]
    assert order == ["b"]  # a can never resolve, matches the old loop's "stuck forever" behavior


if __name__ == "__main__":
    test_linear_chain()
    print("PASS: linear_chain")
    test_diamond_dependency()
    print("PASS: diamond_dependency")
    test_independent_subtasks_all_included()
    print("PASS: independent_subtasks_all_included")
    test_cycle_leaves_involved_subtasks_out()
    print("PASS: cycle_leaves_involved_subtasks_out")
    test_dependency_outside_run_blocks_forever()
    print("PASS: dependency_outside_run_blocks_forever")
