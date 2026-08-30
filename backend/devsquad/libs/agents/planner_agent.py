"""Planner Agent — breaks a feature request into an ordered list of subtasks."""
from dataclasses import dataclass

from devsquad.libs.llm_gateway.client import call_reasoner, parse_structured, LLMResult
from devsquad.libs.llm_gateway.schemas import PlanSchema

SYSTEM_PROMPT = """You are a senior software planner. Given a feature request, break it into \
an ordered list of small, concrete implementation subtasks a developer could each finish in \
under an hour. If a list of existing project files is provided, this is a CHANGE to an ongoing \
project, not a fresh start — plan subtasks in terms of fixing, modifying, or extending those \
specific existing files where the request implies that, rather than assuming everything needs to \
be created from scratch. Return ONLY a JSON array (starting with [ and ending with ]), \
no explanations, no markdown fences, no wrapper object. Each item \
must be shaped exactly as: {"id": "t1", "description": "...", "depends_on": []}. The "depends_on" \
field lists the "id" values of subtasks that must be completed first, or an empty list if none. \
Example of correct output: [{"id":"t1","description":"Create foo.py","depends_on":[]},{"id":"t2","description":"Add tests","depends_on":["t1"]}]"""


@dataclass
class PlanResult:
    subtasks: list[dict]
    raw: LLMResult


class PlannerAgent:
    def plan(self, feature_request: str, existing_files: list[str] | None = None) -> PlanResult:
        user_content = feature_request
        if existing_files:
            file_list = "\n".join(f"- {f}" for f in existing_files)
            user_content += f"\n\nExisting project files (this is an ongoing project, not a fresh start):\n{file_list}"

        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
        ]
        result = call_reasoner(messages)
        try:
            validated = parse_structured(result.text, PlanSchema)
        except ValueError:
            # one retry with an explicit correction nudge
            messages.append({"role": "assistant", "content": result.text})
            messages.append({
                "role": "user",
                "content": "That was not valid JSON, or didn't match the required shape "
                           "(id, description, depends_on per item). Return ONLY the JSON array, nothing else.",
            })
            result = call_reasoner(messages)
            validated = parse_structured(result.text, PlanSchema)

        if not validated:
            raise ValueError("Planner did not return a non-empty subtask list")
        # keep PlanResult.subtasks as list[dict] — orchestrator/graph.py::run_planning
        # reads it with item["description"] / item.get(...), unchanged by this refactor
        return PlanResult(subtasks=[item.model_dump() for item in validated], raw=result)
