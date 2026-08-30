"""
Lightweight code linting for the ReAct Coder's `lint_code` tool.

Two layers, both safe by construction:
  1. `ast.parse()` — real syntax-error detection, stdlib only, always available.
  2. `pyflakes`, if installed — real semantic lint warnings (unused imports,
     undefined names, etc). Soft dependency: if it's not installed, this layer
     is skipped and only the AST check runs, same pattern as every other
     optional integration in this codebase (Langfuse, Postgres checkpointing).
"""
import ast
import io
from dataclasses import dataclass, field


@dataclass
class LintResult:
    ok: bool
    syntax_error: str | None = None
    warnings: list[str] = field(default_factory=list)


def lint_code(code: str) -> LintResult:
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return LintResult(ok=False, syntax_error=f"Line {exc.lineno}: {exc.msg}")

    warnings: list[str] = []
    try:
        from pyflakes.api import check
        from pyflakes.reporter import Reporter

        out, err = io.StringIO(), io.StringIO()
        check(code, "solution.py", reporter=Reporter(out, err))
        warnings = [line for line in out.getvalue().splitlines() if line.strip()]
    except ImportError:
        pass  # pyflakes not installed — AST syntax check above still ran and is the real safety net

    return LintResult(ok=True, warnings=warnings)
