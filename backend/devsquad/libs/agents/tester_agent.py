"""Tester Agent — writes real pytest tests and runs code + tests together in the sandbox."""
import logging
from dataclasses import dataclass

from devsquad.libs.llm_gateway.client import call_coder, parse_structured, LLMResult
from devsquad.libs.llm_gateway.schemas import TestSchema
from devsquad.libs.sandbox.executor import run_in_sandbox
from devsquad.config import settings

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are a senior test engineer. Given a task description and the code written \
for it, write pytest test cases (assume the code under test is importable as `solution`, i.e. \
`from solution import ...`) that meaningfully verify correctness, including edge cases. Return \
ONLY a JSON object, no explanations, no markdown fences, shaped exactly as: {"test_code": "..."}."""


@dataclass
class TestResult:
    passed: bool
    output: str
    test_code: str
    raw: LLMResult


class TesterAgent:
    def test(self, task_description: str, code: str) -> TestResult:
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"Task: {task_description}\n\nCode:\n{code}"},
        ]
        result = call_coder(messages)
        try:
            parsed = parse_structured(result.text, TestSchema)
        except (ValueError, Exception) as e:
            logger.warning(f"Failed to parse/validate JSON on first attempt: {e}")
            logger.debug(f"Raw response: {result.text[:500]}")
            messages.append({"role": "assistant", "content": result.text})
            messages.append({
                "role": "user",
                "content": "That was not valid JSON, or didn't match the required shape. "
                           "Return ONLY the JSON object with 'test_code' (string) field, nothing else.",
            })
            result = call_coder(messages)
            try:
                parsed = parse_structured(result.text, TestSchema)
            except Exception as retry_error:
                logger.error(f"Failed to parse/validate JSON even after retry: {retry_error}")
                logger.error(f"Raw response on retry: {result.text[:500]}")
                raise ValueError(
                    f"Could not parse valid, schema-matching JSON from LLM response after retry. "
                    f"Last error: {retry_error}"
                ) from retry_error

        test_code = parsed.test_code
        # the generated tests import `solution` — the sandbox writes the code under test
        # to solution.py, so this import will resolve inside the container/subprocess.
        sandbox_result = run_in_sandbox(
            code=code, test_code=test_code, timeout_seconds=settings.SANDBOX_TIMEOUT_SECONDS,
        )
        return TestResult(
            passed=sandbox_result.success,
            output=(sandbox_result.stdout or "") + "\n" + (sandbox_result.stderr or ""),
            test_code=test_code,
            raw=result,
        )
