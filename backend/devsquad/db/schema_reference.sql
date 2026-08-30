-- DevSquad database schema — REFERENCE ONLY.
--
-- This file is NOT executed anywhere. The actual setup path is:
--   python -m devsquad.scripts.init_db
-- which builds this same schema directly from devsquad/db/models.py using
-- SQLAlchemy, so there's one source of truth (the models) instead of two
-- files that could drift apart. This .sql file exists purely so you can read
-- the schema at a glance without opening models.py.
--
-- If you ever want real versioned migrations instead of init_db.py's
-- create-if-not-exists approach, this is a reasonable starting point for
-- `alembic revision --autogenerate` once Alembic is set up — but that's not
-- how this project is currently wired.

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pgcrypto; -- for gen_random_uuid()

CREATE TABLE IF NOT EXISTS teams (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name TEXT NOT NULL UNIQUE,
    monthly_budget_cents BIGINT NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS users (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    email TEXT NOT NULL UNIQUE,
    keycloak_sub TEXT UNIQUE,
    role TEXT NOT NULL DEFAULT 'developer',
    team_id UUID REFERENCES teams(id)
);

CREATE TABLE IF NOT EXISTS runs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    team_id UUID REFERENCES teams(id),
    submitted_by UUID REFERENCES users(id),
    feature_request TEXT NOT NULL,
    repo_id TEXT,
    status TEXT NOT NULL DEFAULT 'planning',
    pr_url TEXT,
    created_at TIMESTAMP NOT NULL DEFAULT now(),
    updated_at TIMESTAMP NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS subtasks (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    run_id UUID NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    description TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    attempt_count INTEGER NOT NULL DEFAULT 0,
    depends_on JSONB NOT NULL DEFAULT '[]',
    generated_filename TEXT,
    generated_code TEXT
);

CREATE TABLE IF NOT EXISTS agent_events (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    run_id UUID NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    subtask_id UUID REFERENCES subtasks(id),
    agent TEXT NOT NULL,
    event_type TEXT NOT NULL,
    payload JSONB NOT NULL DEFAULT '{}',
    created_at TIMESTAMP NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS run_metrics (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    run_id UUID NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    agent TEXT NOT NULL,
    step TEXT NOT NULL,
    duration_ms INTEGER NOT NULL,
    tokens_used INTEGER,
    estimated_cost_cents INTEGER,
    created_at TIMESTAMP NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS code_chunks (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    repo_id TEXT NOT NULL,
    file_path TEXT NOT NULL,
    symbol_name TEXT,
    chunk_type TEXT NOT NULL,
    content TEXT NOT NULL,
    embedding VECTOR(1024)
);

CREATE INDEX IF NOT EXISTS code_chunks_embedding_idx
    ON code_chunks USING hnsw (embedding vector_cosine_ops);

CREATE INDEX IF NOT EXISTS code_chunks_content_fts_idx
    ON code_chunks USING GIN (to_tsvector('english', content));

CREATE TABLE IF NOT EXISTS policy_decisions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    run_id UUID REFERENCES runs(id),
    policy_name TEXT NOT NULL,
    decision TEXT NOT NULL,
    reason TEXT,
    created_at TIMESTAMP NOT NULL DEFAULT now()
);
