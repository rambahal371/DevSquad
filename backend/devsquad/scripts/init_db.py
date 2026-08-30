"""
Sets up the DevSquad database schema directly from the SQLAlchemy models in
devsquad/db/models.py — no .sql file needs to be run for this.

(devsquad/db/schema_reference.sql still exists in this repo as a plain-text
reference you can read to see the schema at a glance, and it's cross-checked
to match these models, but it is NOT executed anywhere — this script is the
actual setup path.)

What this does, in order:
  1. Creates the `vector` and `pgcrypto` Postgres extensions (needed before
     any table can use a Vector column or gen_random_uuid())
  2. Creates every table declared on Base.metadata (all models in models.py)
  3. Creates the two indexes that aren't expressible as plain Column(...)
     definitions: the HNSW vector index and the full-text search index

Safe to re-run — every step uses IF NOT EXISTS / SQLAlchemy's own
already-exists checks, so running this twice does not error or duplicate
anything.

Usage: python -m devsquad.scripts.init_db
"""
from sqlalchemy import text

from devsquad.db.database import engine
from devsquad.db.models import Base


def init_db():
    print("Creating extensions (vector, pgcrypto)...")
    with engine.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS pgcrypto"))

    print("Creating tables from devsquad.db.models...")
    Base.metadata.create_all(engine)

    # create_all() only creates tables that don't exist yet — it never alters
    # an EXISTING table's columns. runs.task_id is new (added for task-based
    # persistent workspaces); on a database from before this existed, the
    # `tasks` table above gets created fine, but `runs` already exists and
    # create_all() silently skips it. This adds the missing column safely —
    # IF NOT EXISTS makes it a no-op on a fresh DB or one that already has it.
    print("Adding runs.task_id if missing (safe on both fresh and existing databases)...")
    with engine.begin() as conn:
        conn.execute(text(
            "ALTER TABLE runs ADD COLUMN IF NOT EXISTS task_id UUID REFERENCES tasks(id)"
        ))

    # Same create_all() caveat as runs.task_id above: these columns are newer
    # than the tables, so add them explicitly for pre-existing databases.
    print("Adding runs.complexity and subtasks.target_files if missing...")
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE runs ADD COLUMN IF NOT EXISTS complexity VARCHAR"))
        conn.execute(text(
            "ALTER TABLE subtasks ADD COLUMN IF NOT EXISTS target_files JSONB NOT NULL DEFAULT '[]'::jsonb"
        ))

    print("Creating indexes (hnsw on code_chunks.embedding, GIN full-text on content)...")
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS code_chunks_embedding_idx "
            "ON code_chunks USING hnsw (embedding vector_cosine_ops)"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS code_chunks_content_fts_idx "
            "ON code_chunks USING GIN (to_tsvector('english', content))"
        ))

    print("Done. All tables:", list(Base.metadata.tables.keys()))


if __name__ == "__main__":
    init_db()
