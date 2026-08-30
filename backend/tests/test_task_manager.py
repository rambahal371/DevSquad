"""
Tests task_manager.py against a REAL SQLite-backed session (the Task table
uses only plain String/Text/DateTime columns — no pgvector/JSONB — so unlike
most of this codebase's models, genuine ORM query behavior can be tested
here, not just a hand-rolled fake) and a real temp filesystem for numbering.
LLM calls (the continue-vs-new decision) are mocked, same as every other
agent in this codebase.
"""
import json
import os
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://x:x@localhost/x")
os.environ.setdefault("HF_TOKEN", "test-dummy-token")

from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from devsquad.db.models import Base, Task  # noqa: E402
from devsquad.libs.llm_gateway.client import LLMResult  # noqa: E402
from devsquad.orchestrator import task_manager as tm  # noqa: E402
from devsquad.config import settings  # noqa: E402


def _real_session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine, tables=[Task.__table__])
    return sessionmaker(bind=engine)()


def test_slugify():
    assert tm._slugify("Create a FastAPI Login System") == "create_a_fastapi_login"
    assert tm._slugify("  messy---input!!  ") == "messy_input"
    assert tm._slugify("") == "task"


def test_first_task_created_without_any_llm_call():
    """Zero existing tasks -> always new, no LLM call needed (nothing to possibly continue)."""
    with tempfile.TemporaryDirectory() as tmp:
        db = _real_session()
        with patch.object(settings, "OUTPUT_DIR", tmp), \
             patch("devsquad.orchestrator.task_manager.call_reasoner") as mock_llm:
            task = tm.resolve_task(db, "Create a FastAPI login system")
            mock_llm.assert_not_called()
            assert task.slug == "task_001_create_a_fastapi_login"
            assert os.path.isdir(tm.task_dir(task))


def test_numbering_increments_across_tasks():
    with tempfile.TemporaryDirectory() as tmp:
        db = _real_session()
        with patch.object(settings, "OUTPUT_DIR", tmp):
            task1 = tm._create_task(db, "first project", "first_project")
            task2 = tm._create_task(db, "second project", "second_project")
        assert task1.slug == "task_001_first_project"
        assert task2.slug == "task_002_second_project"


def test_numbering_respects_existing_disk_folders_even_without_db_rows():
    """The filesystem is the source of truth for numbering, not the DB."""
    with tempfile.TemporaryDirectory() as tmp:
        os.makedirs(os.path.join(tmp, "task_005_something"))  # exists on disk, no matching DB row
        db = _real_session()
        with patch.object(settings, "OUTPUT_DIR", tmp):
            task = tm._create_task(db, "new one", "new_one")
        assert task.slug == "task_006_new_one"


def test_explicit_task_id_skips_llm_and_wins():
    with tempfile.TemporaryDirectory() as tmp:
        db = _real_session()
        with patch.object(settings, "OUTPUT_DIR", tmp):
            existing = tm._create_task(db, "some project", "some_project")
            db.commit()
            with patch("devsquad.orchestrator.task_manager.call_reasoner") as mock_llm:
                resolved = tm.resolve_task(db, "unrelated-sounding request", explicit_task_id=existing.id)
                mock_llm.assert_not_called()
        assert resolved.id == existing.id


def test_llm_decides_continue_matches_existing_task():
    with tempfile.TemporaryDirectory() as tmp:
        db = _real_session()
        with patch.object(settings, "OUTPUT_DIR", tmp):
            existing = tm._create_task(db, "Create a FastAPI login system", "fastapi_login")
            db.commit()

            def fake_call_reasoner(messages, *a, **k):
                assert existing.slug in messages[1]["content"]  # the listing actually reached the prompt
                return LLMResult(
                    text=json.dumps({"action": "continue", "task_slug": existing.slug}),
                    tokens_used=10, duration_ms=5,
                )

            with patch("devsquad.orchestrator.task_manager.call_reasoner", side_effect=fake_call_reasoner):
                resolved = tm.resolve_task(db, "Fix the syntax error in auth.py")
        assert resolved.id == existing.id


def test_llm_decides_new_creates_a_second_task():
    with tempfile.TemporaryDirectory() as tmp:
        db = _real_session()
        with patch.object(settings, "OUTPUT_DIR", tmp):
            existing = tm._create_task(db, "Create a FastAPI login system", "fastapi_login")
            db.commit()

            def fake_call_reasoner(messages, *a, **k):
                return LLMResult(
                    text=json.dumps({"action": "new", "slug_hint": "todo_app"}),
                    tokens_used=10, duration_ms=5,
                )

            with patch("devsquad.orchestrator.task_manager.call_reasoner", side_effect=fake_call_reasoner):
                resolved = tm.resolve_task(db, "Build a completely separate todo app")
        assert resolved.id != existing.id
        assert resolved.slug == "task_002_todo_app"


def test_llm_referencing_unknown_slug_falls_back_to_new_task():
    """Defensive: if the model hallucinates a slug that doesn't actually exist, don't crash — create a new task."""
    with tempfile.TemporaryDirectory() as tmp:
        db = _real_session()
        with patch.object(settings, "OUTPUT_DIR", tmp):
            tm._create_task(db, "Create a FastAPI login system", "fastapi_login")
            db.commit()

            def fake_call_reasoner(messages, *a, **k):
                return LLMResult(
                    text=json.dumps({"action": "continue", "task_slug": "task_999_nonexistent"}),
                    tokens_used=10, duration_ms=5,
                )

            with patch("devsquad.orchestrator.task_manager.call_reasoner", side_effect=fake_call_reasoner):
                resolved = tm.resolve_task(db, "some request")
        assert resolved.slug.startswith("task_002_")  # fell back to creating a new one, didn't crash


if __name__ == "__main__":
    test_slugify()
    print("PASS: slugify")
    test_first_task_created_without_any_llm_call()
    print("PASS: first_task_created_without_any_llm_call")
    test_numbering_increments_across_tasks()
    print("PASS: numbering_increments_across_tasks")
    test_numbering_respects_existing_disk_folders_even_without_db_rows()
    print("PASS: numbering_respects_existing_disk_folders_even_without_db_rows")
    test_explicit_task_id_skips_llm_and_wins()
    print("PASS: explicit_task_id_skips_llm_and_wins")
    test_llm_decides_continue_matches_existing_task()
    print("PASS: llm_decides_continue_matches_existing_task")
    test_llm_decides_new_creates_a_second_task()
    print("PASS: llm_decides_new_creates_a_second_task")
    test_llm_referencing_unknown_slug_falls_back_to_new_task()
    print("PASS: llm_referencing_unknown_slug_falls_back_to_new_task")
