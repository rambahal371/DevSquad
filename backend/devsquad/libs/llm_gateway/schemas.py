"""
Pydantic schemas for every agent's expected output shape.

Previously, `parse_json_response()` only checked that the model's response was
*valid JSON* — a response like {"filename": 123, "code": null} would pass
straight through and fail confusingly somewhere downstream. These schemas add
a second check: is it valid JSON *shaped the way we actually need*?

`pydantic.ValidationError` is a subclass of `ValueError` (confirmed against
the installed pydantic version below), so every agent's existing
`except ValueError:` retry logic catches schema mismatches the exact same way
it already catches JSON parse failures — no agent's retry/error-handling
structure needed to change.
"""
from pydantic import BaseModel, Field, TypeAdapter
from typing import Literal

# sanity check the ValidationError-is-a-ValueError assumption the rest of this
# file (and every agent's retry logic) depends on
from pydantic import ValidationError as _ValidationError
assert issubclass(_ValidationError, ValueError), (
    "pydantic.ValidationError is no longer a ValueError subclass in the installed "
    "pydantic version — every agent's `except ValueError:` retry logic needs updating."
)


class SubtaskItem(BaseModel):
    id: str = ""
    description: str
    depends_on: list[str] = Field(default_factory=list)


# The Planner returns a bare JSON array, not an object — TypeAdapter validates
# a plain type (here, list[SubtaskItem]) the same way BaseModel validates an object.
PlanSchema = TypeAdapter(list[SubtaskItem])


class CodeSchema(BaseModel):
    filename: str
    code: str


class ReviewSchema(BaseModel):
    approved: bool = False
    issues: list[str] = Field(default_factory=list)


class TestSchema(BaseModel):
    test_code: str


class TaskResolutionSchema(BaseModel):
    action: Literal["continue", "new"]
    task_slug: str | None = None  # required when action == "continue" — must match an existing slug exactly
    slug_hint: str | None = None  # required when action == "new" — 2-4 words describing the new project


class FilePlanItem(BaseModel):
    """One entry in the Router's file plan: a file the run will create/modify/delete."""
    path: str
    action: Literal["create", "modify", "delete"] = "create"
    purpose: str = ""


class RoutedSubtask(BaseModel):
    id: str = ""
    description: str
    files: list[str] = Field(default_factory=list)  # paths from file_plan this subtask owns
    depends_on: list[str] = Field(default_factory=list)


class RouteSchema(BaseModel):
    """
    Output of the Router agent — ONE LLM call that replaces what used to be
    two (task resolution + planning) and adds what neither did: a complexity
    rating and an explicit file plan. See libs/agents/router_agent.py.
    """
    task_action: Literal["continue", "new"] = "new"
    task_slug: str | None = None   # required when task_action == "continue"
    slug_hint: str | None = None   # required when task_action == "new"
    complexity: Literal["simple", "medium", "complex"] = "medium"
    # what the user expects to receive — guides the completeness contract
    deliverable: Literal["program", "function", "module", "api", "web_app", "cli", "modification", "other"] = "program"
    file_plan: list[FilePlanItem] = Field(default_factory=list)
    subtasks: list[RoutedSubtask] = Field(min_length=1)
