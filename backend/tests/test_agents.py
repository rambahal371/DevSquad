"""
Agent tests using mocked LLM calls, so these run without a real HF API key
or network access — exactly the tests your CI pipeline (Prompt 20) should
run on every push.
"""
from unittest.mock import patch

from devsquad.libs.agents.planner_agent import PlannerAgent
from devsquad.libs.agents.coder_agent import CoderAgent
from devsquad.libs.llm_gateway.client import LLMResult


def _fake_result(text: str) -> LLMResult:
    return LLMResult(text=text, tokens_used=42, duration_ms=100)


@patch("devsquad.libs.agents.planner_agent.call_reasoner")
def test_planner_parses_valid_json(mock_call):
    mock_call.return_value = _fake_result(
        '[{"id": "t1", "description": "do the thing", "depends_on": []}]'
    )
    result = PlannerAgent().plan("build a thing")
    assert len(result.subtasks) == 1
    assert result.subtasks[0]["id"] == "t1"


@patch("devsquad.libs.agents.planner_agent.call_reasoner")
def test_planner_retries_on_bad_json_then_succeeds(mock_call):
    mock_call.side_effect = [
        _fake_result("not json at all"),
        _fake_result('[{"id": "t1", "description": "retry worked", "depends_on": []}]'),
    ]
    result = PlannerAgent().plan("build a thing")
    assert mock_call.call_count == 2
    assert result.subtasks[0]["description"] == "retry worked"


@patch("devsquad.libs.agents.coder_agent.call_coder")
def test_coder_parses_filename_and_code(mock_call):
    mock_call.return_value = _fake_result(
        '{"filename": "solution.py", "code": "def f():\\n    return 1\\n"}'
    )
    result = CoderAgent().write_code("write a function returning 1")
    assert result.filename == "solution.py"
    assert "return 1" in result.code
