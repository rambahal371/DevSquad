"""Coder Agent — writes code for a single subtask, optionally using retrieved RAG context."""
import json
import logging
import os
from dataclasses import dataclass, field

from devsquad.libs.llm_gateway.client import call_coder, call_coder_with_tools, parse_structured, LLMResult
from devsquad.libs.llm_gateway.schemas import CodeSchema
from devsquad.libs.agents.tools import TOOLS_SCHEMA, ToolExecutor, ToolCallRecord
from devsquad.config import settings

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are a senior software engineer. Given a task description (and optionally \
relevant existing code as context), write correct, idiomatic Python code that accomplishes the \
task. Return ONLY a JSON object, no explanations, no markdown fences, shaped exactly as: \
{"filename": "some_file.py", "code": "..."}. Follow the style and conventions of any provided \
context code where relevant."""


@dataclass
class CodeResult:
    filename: str
    code: str
    raw: LLMResult


class CoderAgent:
    def write_code(
        self,
        task_description: str,
        context_chunks: list[str] | None = None,
        feedback: str | None = None,
    ) -> CodeResult:
        user_content = task_description
        if context_chunks:
            context_block = "\n\n".join(context_chunks)
            user_content += f"\n\nRelevant existing code for context:\n{context_block}"
        if feedback:
            user_content += f"\n\nYour previous attempt had issues. Fix these: {feedback}"

        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
        ]
        result = call_coder(messages)
        try:
            parsed = parse_structured(result.text, CodeSchema)
        except (ValueError, Exception) as e:
            logger.warning(f"Failed to parse/validate JSON on first attempt: {e}")
            logger.debug(f"Raw response: {result.text[:500]}")
            messages.append({"role": "assistant", "content": result.text})
            messages.append({
                "role": "user",
                "content": "That was not valid JSON, or didn't match the required shape. "
                           "Return ONLY the JSON object with 'filename' (string) and 'code' (string) "
                           "fields, nothing else. No explanations, no extra text.",
            })
            result = call_coder(messages)
            try:
                parsed = parse_structured(result.text, CodeSchema)
            except Exception as retry_error:
                logger.error(f"Failed to parse/validate JSON even after retry: {retry_error}")
                logger.error(f"Raw response on retry: {result.text[:500]}")
                raise ValueError(
                    f"Could not parse valid, schema-matching JSON from LLM response after retry. "
                    f"Last error: {retry_error}"
                ) from retry_error

        return CodeResult(filename=parsed.filename, code=parsed.code, raw=result)


REACT_SYSTEM_PROMPT = """You are a senior software engineer working autonomously inside a REAL \
project workspace. Your file tools operate on actual project files (on an isolated git branch, so \
nothing is final until a human approves it).

Tools: list_files, read_file, write_file (create or fully replace a file), delete_file (only when \
explicitly asked to remove something), search_codebase (semantic search over a linked reference \
codebase, if any), lint_code, run_tests (pytest against the current project files — import from \
the real filenames), run_program (execute a project file, optionally piping sample stdin), and \
finish (end the loop once your work is validated).

WORKFLOW RULES:
- If you're told which file(s) to work on, work on EXACTLY those files. Do not create extra files.
- If the task modifies or extends existing behavior, you MUST read_file the relevant file(s) \
first, then write_file their COMPLETE new content. Never recreate from scratch what you could edit.
- NEVER create renamed variants of an existing file (foo_1.py, foo_v2.py, foo_final.py, \
foo_solution.py). One concept = one file. If foo.py exists and needs different content, write \
foo.py again with the new content.
- Create ONLY the files the task actually requires — nothing speculative.

COMPLETENESS CONTRACT:
- If the task calls for a runnable program (the common case for a standalone request), deliver a \
COMPLETE program: core logic, user input handling where it makes sense, printed output, and an \
`if __name__ == "__main__":` entry point. A bare function with no way to run it is NOT acceptable.
- Only deliver a bare function/class/snippet when the task explicitly asks for just that.
- Follow the style and conventions of existing project code.

VALIDATION RULES:
- After your LAST write_file, you must see at least one SUCCESSFUL validation before finish: \
run_tests passing, or run_program exiting 0 with correct output.
- For runnable programs, use run_program with representative stdin (e.g. '121' for a palindrome \
checker) and CHECK the printed output is actually right — then also try a negative case.
- For libraries/functions, use run_tests with 3-6 focused pytest cases (import from the real \
module names, e.g. `from palindrome import is_palindrome`).
- If validation fails, fix the file (write_file again) and re-validate.

Keep solutions simple and idiomatic — do not over-engineer. When your work is written and \
validated, call finish with a one-or-two sentence summary."""


@dataclass
class ReActCodeResult:
    filename: str                       # primary changed file (first one written) — kept for DB compat
    code: str                           # that file's final content — kept for DB compat
    files_changed: list[str] = field(default_factory=list)  # every file written this loop
    files_deleted: list[str] = field(default_factory=list)
    summary: str = ""                   # the model's own description of what it did
    test_code: str | None = None
    tool_trace: list[ToolCallRecord] = field(default_factory=list)
    total_tokens: int = 0
    total_duration_ms: int = 0
    iterations: int = 0


class ReActCoderAgent:
    """
    A real ReAct-style agent loop: the LLM decides which tool to call each
    turn (search the codebase, lint, run tests) and when it's actually done,
    rather than following a fixed sequence. This absorbs what the separate
    TesterAgent used to do (testing is now a tool the Coder calls on itself,
    as many times as it wants) while intentionally NOT absorbing review —
    an independent second opinion has real value a self-review tool call
    doesn't (see the design discussion this was built from).

    TesterAgent itself is untouched and still works standalone — this is an
    additive change, not a replacement, so nothing that depended on the old
    Coder -> Reviewer -> Tester three-stage split breaks.
    """

    def __init__(self, max_iterations: int | None = None):
        self.max_iterations = max_iterations or settings.CODER_MAX_TOOL_ITERATIONS

    def write_code(
        self,
        task_description: str,
        tool_executor: ToolExecutor,
        feedback: str | None = None,
    ) -> ReActCodeResult:
        user_content = task_description
        if feedback:
            user_content += f"\n\nYour previous attempt had issues. Fix these: {feedback}"

        messages = [
            {"role": "system", "content": REACT_SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
        ]
        trace: list[ToolCallRecord] = []
        total_tokens = 0
        total_duration_ms = 0
        # finish gate: at least one SUCCESSFUL validation strictly AFTER the last
        # file mutation. (The old exact-hash check had a fallback that accepted
        # "any test ever passed", which let untested edits through — this ordering
        # check closes that hole while staying robust to cosmetic tweaks.)
        last_mutation_seq = -1
        last_validation_ok_seq = -1
        seq = 0

        for iteration in range(1, self.max_iterations + 1):
            response = call_coder_with_tools(messages, TOOLS_SCHEMA)
            total_tokens += response.tokens_used or 0
            total_duration_ms += response.duration_ms
            messages.append(response.assistant_message)

            if not response.tool_calls:
                # model replied with plain text instead of calling a tool — nudge it back
                # toward the tool-calling contract rather than silently giving up
                messages.append({
                    "role": "user",
                    "content": "Please use one of the available tools (list_files, read_file, "
                               "write_file, run_tests, run_program, or finish) rather than "
                               "replying with plain text.",
                })
                continue

            for tool_call in response.tool_calls:
                try:
                    arguments = json.loads(tool_call.arguments) if tool_call.arguments else {}
                except json.JSONDecodeError:
                    arguments = {}

                if tool_call.name == "finish":
                    has_changes = bool(tool_executor.changes.written or tool_executor.changes.deleted)
                    validated = last_validation_ok_seq > last_mutation_seq
                    if not has_changes:
                        reason = ("finish was rejected: you haven't written any file yet. Use "
                                  "write_file to produce the actual code first.")
                    elif not validated:
                        reason = ("finish was rejected: no successful validation (run_tests passing "
                                  "or run_program exiting 0) has happened AFTER your last file "
                                  "change. Validate the current files first.")
                    else:
                        reason = None

                    if reason is not None:
                        trace.append(ToolCallRecord(name="finish_rejected", arguments={},
                                                    result_summary=reason[:120]))
                        messages.append({"role": "tool", "tool_call_id": tool_call.id, "content": reason})
                        continue

                    summary = arguments.get("summary", "")
                    written = list(tool_executor.changes.written)
                    primary = written[0] if written else (tool_executor.changes.deleted[0] if tool_executor.changes.deleted else "")
                    primary_code = ""
                    if written and tool_executor.repo_path:
                        primary_path = os.path.join(tool_executor.repo_path, written[0])
                        try:
                            with open(primary_path, encoding="utf-8", errors="replace") as f:
                                primary_code = f.read()
                        except OSError:
                            pass

                    trace.append(ToolCallRecord(name="finish", arguments={"summary": summary[:200]},
                                                 result_summary="loop ended"))
                    return ReActCodeResult(
                        filename=primary, code=primary_code,
                        files_changed=written, files_deleted=list(tool_executor.changes.deleted),
                        summary=summary, test_code=tool_executor.last_test_code,
                        tool_trace=trace, total_tokens=total_tokens,
                        total_duration_ms=total_duration_ms, iterations=iteration,
                    )

                tool_result_content, record = tool_executor.execute(tool_call.name, arguments)
                seq += 1
                if tool_call.name in ("write_file", "delete_file") and record.result_summary not in (
                    "no repo_path", "refused — path traversal", "write error", "delete error", "not found",
                ):
                    last_mutation_seq = seq
                elif tool_call.name == "run_tests" and record.result_summary == "passed":
                    last_validation_ok_seq = seq
                elif tool_call.name == "run_program" and record.result_summary == "exit 0":
                    last_validation_ok_seq = seq
                trace.append(record)
                messages.append({
                    "role": "tool", "tool_call_id": tool_call.id, "content": tool_result_content,
                })

        raise ValueError(
            f"ReAct Coder did not call finish() within {self.max_iterations} iterations "
            f"(made {len(trace)} tool calls). Consider raising CODER_MAX_TOOL_ITERATIONS."
        )
