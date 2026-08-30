"""
Tools available to the ReAct Coder's tool-calling loop, and the executor that
runs whichever one the model chooses.

The Coder now works INSIDE a real candidate workspace (the run's checked-out
git branch of the task repo — see orchestrator/graph.py): write_file /
read_file / list_files / delete_file operate on actual files there, and
run_tests / run_program validate against a sandboxed COPY of that workspace,
so multi-file projects and imports between files just work.

`finish` no longer carries code — the files the model wrote ARE the result.
The executor tracks which files were written/deleted so the orchestrator can
log them, hand them to the Reviewer, and diff them against main.
"""
import logging
import os
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from devsquad.libs.rag.retriever import retrieve_context
from devsquad.libs.sandbox.executor import run_in_workspace
from devsquad.libs.sandbox.linter import lint_code
from devsquad.config import settings

logger = logging.getLogger("devsquad.agent_tools")

TOOLS_SCHEMA = [
    {
        "type": "function",
        "function": {
            "name": "list_files",
            "description": (
                "List files that already exist in the project's working directory. "
                "ALWAYS call this first if you're not sure whether the file you need to "
                "work on already exists — most tasks are changes to an existing project, "
                "not a fresh start."
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": (
                "Read the current content of a file in the project (see list_files for "
                "what's available). Use this before modifying, fixing, or extending an "
                "existing file — never guess at its current content."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "filename": {"type": "string", "description": "Path relative to the project root, e.g. 'app/calculator.py'"},
                },
                "required": ["filename"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": (
                "Write the COMPLETE content of a file in the project (creates it if new, "
                "replaces it entirely if it exists). Only write files you were asked to "
                "work on. To change an existing file, read it first, then write its full "
                "new content here — never create a renamed variant (foo_1.py, foo_v2.py, "
                "foo_final.py) of a file that already exists."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "filename": {"type": "string", "description": "Path relative to the project root"},
                    "code": {"type": "string", "description": "The complete file content"},
                },
                "required": ["filename", "code"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "delete_file",
            "description": (
                "Delete a file from the project. Only use this when the task EXPLICITLY "
                "asks to remove something — never delete a file as a side effect of an "
                "unrelated change."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "filename": {"type": "string", "description": "Path relative to the project root"},
                },
                "required": ["filename"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_codebase",
            "description": (
                "Search the existing codebase for relevant functions, classes, or patterns "
                "before writing new code, so your code matches existing conventions and reuses "
                "what already exists instead of duplicating it."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "What to search for, e.g. 'user authentication logic'"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "lint_code",
            "description": "Check Python code for syntax errors and lint warnings before writing it to a file.",
            "parameters": {
                "type": "object",
                "properties": {
                    "code": {"type": "string", "description": "The complete Python code to lint"},
                },
                "required": ["code"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_tests",
            "description": (
                "Run pytest test code against the CURRENT project files (everything you've "
                "written with write_file is visible — import from the real filenames, e.g. "
                "`from palindrome import is_palindrome`). Write focused tests that verify "
                "the task's behavior. You must see a successful validation (run_tests or "
                "run_program) after your last write_file before you may call finish."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "test_code": {"type": "string", "description": "pytest test code importing from the project's real module names"},
                },
                "required": ["test_code"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_program",
            "description": (
                "Execute a project file (e.g. `python palindrome.py`) in a sandbox, optionally "
                "piping sample input to stdin for interactive programs that use input(). Use "
                "this to verify a complete program actually runs end-to-end and prints the "
                "expected output — for user-facing programs this is REQUIRED, not optional. "
                "Try at least one representative input (e.g. '121' for a palindrome checker) "
                "and check the output is correct."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "filename": {"type": "string", "description": "The project file to run, relative to the project root"},
                    "stdin": {"type": "string", "description": "Optional text piped to the program's standard input (one line per input() call)"},
                },
                "required": ["filename"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "finish",
            "description": (
                "Call this once the files you've written are complete, correct, and validated "
                "(a successful run_tests or run_program AFTER your last write_file). This ends "
                "the loop — the files you wrote are the result."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "summary": {"type": "string", "description": "One or two sentences describing what you built/changed and how you verified it"},
                },
                "required": ["summary"],
            },
        },
    },
]


@dataclass
class ToolCallRecord:
    """One tool call + its result, for observability (logged as an AgentEvent by the caller)."""
    name: str
    arguments: dict
    result_summary: str


@dataclass
class WorkspaceChanges:
    """What the Coder actually changed in the candidate workspace this loop."""
    written: list[str] = field(default_factory=list)   # relative paths, in first-write order
    deleted: list[str] = field(default_factory=list)


class ToolExecutor:
    """
    Executes whichever tool the ReAct Coder's LLM chooses. Bound to a specific
    run — repo_id for search_codebase (RAG over an indexed reference repo),
    repo_path for the file tools (the run's CANDIDATE WORKSPACE on disk: the
    task repo with the run's branch checked out — see orchestrator/graph.py).
    Build one per subtask.

    on_event, when provided, is called with (event_type: str, payload: dict)
    after file mutations so the orchestrator can persist live progress events
    (which the SSE stream then pushes to the frontend).
    """

    def __init__(self, db: Session, repo_id: str | None, repo_path: str | None = None,
                 on_event=None):
        self.db = db
        self.repo_id = repo_id
        self.repo_path = repo_path
        self.on_event = on_event
        self.changes = WorkspaceChanges()
        self.last_test_code: str | None = None

    def _emit(self, event_type: str, payload: dict) -> None:
        if self.on_event is None:
            return
        try:
            self.on_event(event_type, payload)
        except Exception:  # noqa: BLE001 - progress events must never break the loop
            logger.exception("on_event callback failed for %s", event_type)

    def execute(self, name: str, arguments: dict) -> tuple[str, ToolCallRecord]:
        """Returns (tool_result_content_for_the_model, record_for_logging)."""
        handlers = {
            "list_files": self._list_files,
            "read_file": self._read_file,
            "write_file": self._write_file,
            "delete_file": self._delete_file,
            "search_codebase": self._search_codebase,
            "lint_code": self._lint_code,
            "run_tests": self._run_tests,
            "run_program": self._run_program,
        }
        handler = handlers.get(name)
        if handler is None:
            # unknown tool name — hand the model a clear error it can react to, rather than crashing
            content = f"Error: unknown tool '{name}'"
            return content, ToolCallRecord(name=name, arguments=arguments, result_summary="unknown tool")
        return handler(arguments)

    # ---- path handling -------------------------------------------------

    def _resolve(self, filename: str) -> str | None:
        """Resolve filename inside the workspace, or None if it escapes it.
        Same path-traversal guard as git_ops.write_subtask_files — filename is
        untrusted (model-generated) input."""
        if not self.repo_path:
            return None
        repo_path_norm = os.path.normpath(self.repo_path)
        target = os.path.normpath(os.path.join(self.repo_path, filename))
        if target != repo_path_norm and not target.startswith(repo_path_norm + os.sep):
            return None
        return target

    # ---- file tools ----------------------------------------------------

    def _list_files(self, arguments: dict) -> tuple[str, ToolCallRecord]:
        if not self.repo_path or not os.path.isdir(self.repo_path):
            content = "The project working directory doesn't exist yet — this is a fresh start, no existing files."
            return content, ToolCallRecord(name="list_files", arguments={}, result_summary="empty/no project yet")
        files = []
        for root, dirs, filenames in os.walk(self.repo_path):
            dirs[:] = [d for d in dirs if d != ".git"]  # never surface git internals to the model
            for fn in filenames:
                rel = os.path.relpath(os.path.join(root, fn), self.repo_path)
                files.append(rel.replace(os.sep, "/"))
        content = "\n".join(sorted(files)) if files else "The project directory exists but is empty — no files yet."
        return content, ToolCallRecord(name="list_files", arguments={}, result_summary=f"{len(files)} file(s)")

    def _read_file(self, arguments: dict) -> tuple[str, ToolCallRecord]:
        filename = arguments.get("filename", "")
        record_args = {"filename": filename}
        if not self.repo_path:
            content = "No project working directory is configured."
            return content, ToolCallRecord(name="read_file", arguments=record_args, result_summary="no repo_path")
        target = self._resolve(filename)
        if target is None:
            content = f"Refused: '{filename}' resolves outside the project directory."
            return content, ToolCallRecord(name="read_file", arguments=record_args, result_summary="refused — path traversal")
        if not os.path.isfile(target):
            content = f"'{filename}' does not exist. Use list_files to see what's actually there."
            return content, ToolCallRecord(name="read_file", arguments=record_args, result_summary="not found")
        try:
            with open(target, encoding="utf-8", errors="replace") as f:
                content = f.read()
        except Exception as exc:  # noqa: BLE001 - a read failure should inform the model, not crash the loop
            content = f"Failed to read '{filename}': {exc}"
            return content, ToolCallRecord(name="read_file", arguments=record_args, result_summary="read error")
        return content, ToolCallRecord(name="read_file", arguments=record_args, result_summary=f"{len(content)} chars")

    def _write_file(self, arguments: dict) -> tuple[str, ToolCallRecord]:
        filename = arguments.get("filename", "")
        code = arguments.get("code", "")
        record_args = {"filename": filename}
        if not self.repo_path:
            content = "No project working directory is configured."
            return content, ToolCallRecord(name="write_file", arguments=record_args, result_summary="no repo_path")
        target = self._resolve(filename)
        if target is None:
            content = f"Refused: '{filename}' resolves outside the project directory."
            return content, ToolCallRecord(name="write_file", arguments=record_args, result_summary="refused — path traversal")
        existed = os.path.isfile(target)
        try:
            os.makedirs(os.path.dirname(target) or self.repo_path, exist_ok=True)
            with open(target, "w", encoding="utf-8") as f:
                f.write(code)
        except Exception as exc:  # noqa: BLE001 - a write failure should inform the model, not crash the loop
            content = f"Failed to write '{filename}': {exc}"
            return content, ToolCallRecord(name="write_file", arguments=record_args, result_summary="write error")

        rel = filename.replace(os.sep, "/")
        if rel not in self.changes.written:
            self.changes.written.append(rel)
        if rel in self.changes.deleted:
            self.changes.deleted.remove(rel)
        self._emit("file_written", {"filename": rel, "action": "modified" if existed else "created",
                                    "size": len(code)})
        verb = "Updated" if existed else "Created"
        content = f"{verb} '{filename}' ({len(code)} chars). Validate it with run_tests or run_program before finishing."
        return content, ToolCallRecord(name="write_file", arguments=record_args,
                                       result_summary=f"{verb.lower()} {len(code)} chars")

    def _delete_file(self, arguments: dict) -> tuple[str, ToolCallRecord]:
        filename = arguments.get("filename", "")
        record_args = {"filename": filename}
        if not self.repo_path:
            content = "No project working directory is configured."
            return content, ToolCallRecord(name="delete_file", arguments=record_args, result_summary="no repo_path")
        target = self._resolve(filename)
        if target is None:
            content = f"Refused: '{filename}' resolves outside the project directory."
            return content, ToolCallRecord(name="delete_file", arguments=record_args, result_summary="refused — path traversal")
        if not os.path.isfile(target):
            content = f"'{filename}' does not exist — nothing to delete."
            return content, ToolCallRecord(name="delete_file", arguments=record_args, result_summary="not found")
        try:
            os.remove(target)
        except Exception as exc:  # noqa: BLE001 - a delete failure should inform the model, not crash the loop
            content = f"Failed to delete '{filename}': {exc}"
            return content, ToolCallRecord(name="delete_file", arguments=record_args, result_summary="delete error")

        rel = filename.replace(os.sep, "/")
        if rel not in self.changes.deleted:
            self.changes.deleted.append(rel)
        if rel in self.changes.written:
            self.changes.written.remove(rel)
        self._emit("file_deleted", {"filename": rel})
        return f"Deleted '{filename}'.", ToolCallRecord(name="delete_file", arguments=record_args, result_summary="deleted")

    # ---- knowledge / validation tools -----------------------------------

    def _search_codebase(self, arguments: dict) -> tuple[str, ToolCallRecord]:
        query = arguments.get("query", "")
        if not self.repo_id:
            content = "No repository is linked to this run, so there's no existing codebase to search."
        else:
            try:
                chunks = retrieve_context(self.db, self.repo_id, query, top_n=5)
                content = "\n\n---\n\n".join(chunks) if chunks else "No relevant existing code found."
            except Exception as exc:  # noqa: BLE001 - a tool failure should inform the model, not crash the loop
                logger.warning("search_codebase tool failed: %s", exc)
                content = f"Search failed: {exc}"
        return content, ToolCallRecord(name="search_codebase", arguments=arguments, result_summary=content[:200])

    def _lint_code(self, arguments: dict) -> tuple[str, ToolCallRecord]:
        code = arguments.get("code", "")
        result = lint_code(code)
        if not result.ok:
            content = f"Syntax error: {result.syntax_error}"
        elif result.warnings:
            content = "Lint warnings:\n" + "\n".join(result.warnings)
        else:
            content = "No syntax errors or lint warnings."
        return content, ToolCallRecord(name="lint_code", arguments={"code": "<omitted>"}, result_summary=content[:200])

    def _run_tests(self, arguments: dict) -> tuple[str, ToolCallRecord]:
        test_code = arguments.get("test_code", "")
        if not test_code.strip():
            content = "run_tests needs non-empty pytest test_code."
            return content, ToolCallRecord(name="run_tests", arguments={"test_code": "<omitted>"},
                                           result_summary="rejected-empty")
        self.last_test_code = test_code
        result = run_in_workspace(
            self.repo_path or "",
            "python -m pytest test_devsquad_generated.py -v -p no:cacheprovider",
            extra_files={"test_devsquad_generated.py": test_code},
            timeout_seconds=settings.SANDBOX_TIMEOUT_SECONDS,
        )
        output = (result.stdout or "") + "\n" + (result.stderr or "")
        content = ("Tests PASSED.\n" if result.success else "Tests FAILED.\n") + output[:2000]
        summary = "passed" if result.success else "failed"
        self._emit("tests_run", {"passed": result.success, "output": output[:1000]})
        return content, ToolCallRecord(name="run_tests", arguments={"test_code": "<omitted>"}, result_summary=summary)

    def _run_program(self, arguments: dict) -> tuple[str, ToolCallRecord]:
        filename = arguments.get("filename", "")
        stdin = arguments.get("stdin")
        target = self._resolve(filename)
        if target is None or not os.path.isfile(target):
            content = f"'{filename}' does not exist in the project — write it first (or check list_files)."
            return content, ToolCallRecord(name="run_program", arguments={"filename": filename},
                                           result_summary="not found")
        rel = filename.replace(os.sep, "/")
        result = run_in_workspace(
            self.repo_path or "",
            f'python "{rel}"',
            stdin=stdin,
            timeout_seconds=settings.SANDBOX_TIMEOUT_SECONDS,
        )
        output = (result.stdout or "") + ("\n[stderr]\n" + result.stderr if result.stderr else "")
        if result.timed_out:
            content = (f"Program TIMED OUT after {settings.SANDBOX_TIMEOUT_SECONDS}s. If it waits for "
                       f"input(), pass the sample input via the stdin parameter.\n" + output[:1500])
            summary = "timed out"
        elif result.success:
            content = "Program ran successfully (exit 0). Output:\n" + output[:2000]
            summary = "exit 0"
        else:
            content = f"Program FAILED (exit {result.exit_code}). Output:\n" + output[:2000]
            summary = f"exit {result.exit_code}"
        self._emit("program_run", {"filename": rel, "success": result.success,
                                   "output": output[:1000]})
        return content, ToolCallRecord(name="run_program", arguments={"filename": rel, "stdin": stdin},
                                       result_summary=summary)
