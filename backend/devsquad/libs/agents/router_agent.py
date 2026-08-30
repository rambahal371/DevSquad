"""
Router Agent — ONE LLM call that decides everything the pipeline needs to
know before coding starts:

  1. task resolution   — does this request continue an existing project or
                         start a new one? (absorbed from task_manager's old
                         separate LLM call)
  2. complexity        — simple | medium | complex, which controls how much
                         pipeline runs (simple skips the Reviewer entirely
                         and gets exactly one subtask)
  3. deliverable       — what shape of result the user expects (complete
                         program vs bare function vs API ...), which drives
                         the Coder's completeness contract
  4. file plan         — exactly which files to create/modify/delete, so
                         subtasks never invent their own overlapping
                         filenames (the root cause of the old palindrome.py
                         / solution.py / main.py duplication)
  5. subtasks          — each bound to specific files from the file plan

Replacing two sequential LLM calls (resolve_task + PlannerAgent.plan) with
one cuts both latency and rate-limit exposure for every single run.
"""
import logging
from dataclasses import dataclass

from devsquad.libs.llm_gateway.client import call_reasoner, parse_structured, LLMResult
from devsquad.libs.llm_gateway.schemas import RouteSchema

logger = logging.getLogger("devsquad.router")

SYSTEM_PROMPT = """You are the routing brain of an AI coding assistant. Given a user's coding \
request (and a list of existing projects with their files), decide in ONE response:

1. task_action: "continue" if the request clearly refers to, fixes, or extends one of the existing \
projects (mentions one of its files, says "this project"/"the app", or is an obvious continuation \
of its purpose) — then set task_slug to that project's slug copied EXACTLY. Otherwise "new" — then \
set slug_hint to 2-4 lowercase underscore-separated words (e.g. "fastapi_login").

2. complexity:
   - "simple": one small self-contained piece of code (a single script, function, or small fix). \
Examples: "palindrome checker", "fibonacci program", "fix the off-by-one in utils.py".
   - "medium": a few related files or a non-trivial feature. Examples: "FastAPI API for X", \
"add a config system".
   - "complex": touches many files, needs architectural decisions, or modifies a larger existing \
codebase. Examples: "add authentication to my app", "refactor the data layer".

3. deliverable: what the user expects to receive — "program" (complete runnable script with \
input/output), "function", "module", "api", "web_app", "cli", "modification" (change to existing \
code), or "other". When in doubt for a standalone request, prefer "program": normal users expect \
code they can actually run.

4. file_plan: the EXACT files to create/modify/delete, with paths relative to the project root. \
Follow these rules strictly:
   - Create ONLY files genuinely required by the request. A simple program is ONE file with a \
descriptive name (e.g. "palindrome.py" — never "solution.py", "main_1.py", "palindrome_v2.py").
   - If an existing file already covers the topic, plan to MODIFY it — never create a sibling \
variant of an existing file.
   - Only plan multi-file structures when the request genuinely needs them (e.g. an API with \
routes), and keep the structure minimal.
   - Do not plan separate test files unless the user asked for tests or the project already has a \
tests directory.

5. subtasks: implementation steps. Rules:
   - "simple" complexity MUST have exactly ONE subtask covering the whole request.
   - "medium" at most 3 subtasks, "complex" at most 6.
   - Each subtask lists the file_plan paths it owns in "files". Two subtasks must NEVER share or \
duplicate a file.
   - Never add a "write tests" or "verify" subtask — every subtask self-tests as part of coding.
   - "depends_on" lists ids of subtasks that must finish first (empty list if none).

Return ONLY a JSON object, no explanations, no markdown fences, shaped exactly as:
{"task_action": "continue"|"new", "task_slug": "..."|null, "slug_hint": "..."|null,
 "complexity": "simple"|"medium"|"complex", "deliverable": "program"|"function"|"module"|"api"|"web_app"|"cli"|"modification"|"other",
 "file_plan": [{"path": "palindrome.py", "action": "create"|"modify"|"delete", "purpose": "..."}],
 "subtasks": [{"id": "t1", "description": "...", "files": ["palindrome.py"], "depends_on": []}]}"""


@dataclass
class RouteResult:
    route: RouteSchema
    raw: LLMResult


class RouterAgent:
    def route(
        self,
        feature_request: str,
        existing_projects: list[dict] | None = None,
        pinned_project: dict | None = None,
    ) -> RouteResult:
        """
        existing_projects: [{"slug": ..., "description": ..., "files": [...]}]
        pinned_project: same shape — set when the caller already knows which
        project this run targets (explicit project_id from the frontend), so
        the model must not re-decide continue-vs-new.
        """
        parts = [f"Request: {feature_request}"]

        if pinned_project is not None:
            files = pinned_project.get("files") or []
            file_block = "\n".join(f"  - {f}" for f in files[:200]) if files else "  (no files yet)"
            parts.append(
                "This request targets the EXISTING project below (already chosen by the user — "
                f"set task_action to \"continue\" and task_slug to \"{pinned_project['slug']}\"):\n"
                f"- slug: {pinned_project['slug']} — {pinned_project.get('description', '')[:150]}\n"
                f"  files:\n{file_block}"
            )
        elif existing_projects:
            listing = []
            for p in existing_projects[:15]:
                files = p.get("files") or []
                file_block = ", ".join(files[:40]) if files else "(no files yet)"
                listing.append(f"- slug: {p['slug']} — {p.get('description', '')[:150]}\n  files: {file_block}")
            parts.append("Existing projects:\n" + "\n".join(listing))
        else:
            parts.append("There are no existing projects — task_action must be \"new\".")

        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": "\n\n".join(parts)},
        ]
        result = call_reasoner(messages)
        try:
            route = parse_structured(result.text, RouteSchema)
        except ValueError:
            # one retry with an explicit correction nudge — same pattern as the other agents
            messages.append({"role": "assistant", "content": result.text})
            messages.append({
                "role": "user",
                "content": "That was not valid JSON, or didn't match the required shape. Return "
                           "ONLY the JSON object with task_action, task_slug, slug_hint, complexity, "
                           "deliverable, file_plan, and subtasks — nothing else.",
            })
            result = call_reasoner(messages)
            route = parse_structured(result.text, RouteSchema)

        route = self._sanity_check(route)
        return RouteResult(route=route, raw=result)

    @staticmethod
    def _sanity_check(route: RouteSchema) -> RouteSchema:
        """Enforce the invariants the prompt asks for, in code, so a sloppy
        model response can't reintroduce the duplicate-file problem."""
        # simple => exactly one subtask (merge extras into one description)
        if route.complexity == "simple" and len(route.subtasks) > 1:
            merged = "; ".join(s.description for s in route.subtasks)
            all_files = []
            for s in route.subtasks:
                for f in s.files:
                    if f not in all_files:
                        all_files.append(f)
            first = route.subtasks[0]
            first.description = merged
            first.files = all_files
            first.depends_on = []
            route.subtasks = [first]

        # no two subtasks may own the same file — first one wins
        seen: set[str] = set()
        for s in route.subtasks:
            s.files = [f for f in s.files if not (f in seen or seen.add(f))]

        # every subtask file must exist in the file plan (add missing ones as "create")
        planned = {fp.path for fp in route.file_plan}
        from devsquad.libs.llm_gateway.schemas import FilePlanItem
        for s in route.subtasks:
            for f in s.files:
                if f not in planned:
                    route.file_plan.append(FilePlanItem(path=f, action="create", purpose=""))
                    planned.add(f)
        return route
