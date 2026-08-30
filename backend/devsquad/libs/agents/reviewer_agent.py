"""Reviewer Agent — critiques generated code for bugs, security issues, and bad practices."""
from dataclasses import dataclass

from devsquad.libs.llm_gateway.client import call_reasoner, parse_structured, LLMResult
from devsquad.libs.llm_gateway.schemas import ReviewSchema

SYSTEM_PROMPT = """You are a senior code reviewer. Given a task description, the code written for \
it, and the test code that verified it, critique both for correctness bugs, security issues (e.g. \
insecure storage of secrets, missing input validation, injection risks), and bad practices. \
Critically assess the TESTS too, not just the code — reject weak or tautological tests (e.g. \
`assert True`, tests that don't actually exercise the described behavior, or tests covering only \
the happy path when edge cases clearly matter) the same way you'd reject a real code bug; passing \
weak tests is not the same as being correct. Return ONLY a JSON object, no explanations, no \
markdown fences, shaped exactly as: {"approved": true or false, "issues": ["issue 1", "issue 2"]}. \
If there are no real issues, return approved: true and an empty issues list. Be genuinely critical \
— do not approve code or tests with real problems just to be agreeable."""


@dataclass
class ReviewResult:
    approved: bool
    issues: list[str]
    raw: LLMResult


class ReviewerAgent:
    def review(self, task_description: str, code: str, test_code: str | None = None) -> ReviewResult:
        user_content = f"Task: {task_description}\n\nCode:\n{code}"
        user_content += f"\n\nTest code that verified it:\n{test_code}" if test_code else \
            "\n\nNo test code was provided — treat this as a review issue on its own."
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
        ]
        result = call_reasoner(messages)
        try:
            parsed = parse_structured(result.text, ReviewSchema)
        except ValueError:
            messages.append({"role": "assistant", "content": result.text})
            messages.append({
                "role": "user",
                "content": "That was not valid JSON, or didn't match the required shape "
                           "('approved': true/false, 'issues': [strings]). Return ONLY the JSON object, nothing else.",
            })
            result = call_reasoner(messages)
            parsed = parse_structured(result.text, ReviewSchema)

        return ReviewResult(approved=parsed.approved, issues=parsed.issues, raw=result)
