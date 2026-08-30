# DevSquad

**An autonomous multi-agent system that turns a feature request into reviewed, tested, and committed code.**

DevSquad orchestrates a pipeline of specialised AI agents — Router, ReAct Coder, Reviewer — over a real Git workspace. It writes actual files to a candidate branch, runs them through a sandbox, shows you a diff, and waits for your approval before merging anything.

---

## How it works

```
POST /tasks  (feature request)
     │
     ▼
  Router Agent
  ├─ classifies complexity
  ├─ picks / creates project
  ├─ builds explicit file plan
  └─ splits into subtasks
     │
     ▼
  Git branch  devsquad/<run_id>  checked out in project workspace
     │
     ▼  (per subtask, in parallel up to SUBTASK_PARALLELISM)
  ReAct Coder  ──  write_file / read_file / run_tests / run_program tools
     │              validates output before finishing
     ▼
  Reviewer Agent  (skipped for simple tasks)
     │
     ▼
  Changes committed on run branch
     │
     ▼
  awaiting_approval
  ├─ GET /tasks/{id}/diff  →  real git diffs streamed to frontend
  └─ Monaco diff editor, per-file accept / reject checkboxes
     │
     ▼
  approve  →  rejected files reverted, branch merged to main
  reject   →  branch discarded, workspace restored
```

Live progress streams over **SSE** at `GET /tasks/{run_id}/events` — no polling needed.

---

## Tech stack

| Layer | Technology |
|---|---|
| Backend API | FastAPI + Uvicorn |
| Orchestration | LangGraph (`StateGraph` with Postgres checkpointing) |
| Agents | OpenAI-compatible LLMs (Groq / HuggingFace) |
| Database | PostgreSQL 16 + pgvector (SQLAlchemy 2) |
| RAG | AST-based chunker → pgvector embeddings → reranker |
| Task queue | FastAPI `BackgroundTasks` (default) or Celery + Redis |
| Code sandbox | Docker container (`devsquad-sandbox` image) |
| Observability | Langfuse tracing (opt-in) |
| Frontend | React 18 + Vite + Tailwind CSS |
| Diff viewer | Monaco Editor |

---

## Project structure

```
devsquad-v4/
├── backend/
│   ├── devsquad/
│   │   ├── api/          # FastAPI routes and schemas
│   │   ├── db/           # SQLAlchemy models + migrations
│   │   ├── orchestrator/ # LangGraph pipeline + task manager
│   │   ├── libs/
│   │   │   ├── agents/       # Router, Coder, Reviewer, Tester, Planner
│   │   │   ├── llm_gateway/  # OpenAI-compatible client + Langfuse wiring
│   │   │   ├── rag/          # Chunker, embedder, retriever
│   │   │   ├── sandbox/      # Docker executor + linter
│   │   │   └── git_integration/  # Branch, commit, diff, rollback
│   │   ├── eval/         # Evaluation harness
│   │   └── scripts/      # init_db, index_repo, run_pipeline CLI
│   ├── tests/            # 20+ pytest test files
│   ├── Dockerfile
│   ├── Dockerfile.sandbox
│   ├── docker-compose.yml
│   └── requirements.txt
└── frontend/
    └── src/
        ├── pages/        # Dashboard, NewTask, RunDetail, Workspace, EvalResults
        └── components/   # DiffViewer, LogPanel, Stepper, StatusBadge
```

---

## Quick start

### Prerequisites

- Docker + Docker Compose
- Python 3.11+
- Node.js 18+
- A Groq API key (free tier works) **or** a HuggingFace token

### 1. Backend

```bash
cd backend

# Configure environment
cp .env.example .env
# Edit .env — set LLM_API_KEY at minimum

# Install dependencies
pip install -r requirements.txt

# Start Postgres + Redis
docker compose up -d postgres redis

# Initialise the database schema
python -m devsquad.scripts.init_db

# Build the sandbox image (needed for code execution)
docker build -t devsquad-sandbox -f Dockerfile.sandbox .

# Run tests
python -m pytest tests/ -v

# Start the API
uvicorn devsquad.api.main:app --reload --reload-exclude "output/*"
```

> **Note:** use `--reload-exclude "output/*"` — agents write real `.py` files into `./output` and without this flag every file write restarts the server mid-pipeline.

### 2. Frontend

```bash
cd frontend
npm install
npm run dev
```

Open the app in your browser, then set the API connection once via the browser console:

```js
localStorage.setItem("devsquad_api_base", "http://localhost:8000");
localStorage.setItem("devsquad_token", "dev-only-change-me"); // match API_KEY in your .env
```

### 3. Try it

```bash
# Index a codebase for RAG (optional)
python -m devsquad.scripts.index_repo my-repo /path/to/your/repo

# Run a task from the CLI
python -m devsquad.scripts.run_pipeline "Write a function that reverses a linked list"

# Or submit via the API
curl -X POST http://localhost:8000/tasks \
  -H "Authorization: Bearer dev-only-change-me" \
  -H "Content-Type: application/json" \
  -d '{"prompt": "Add input validation to the user registration endpoint"}'
```

---

## Configuration

Key environment variables (full list in `backend/.env.example`):

| Variable | Default | Description |
|---|---|---|
| `LLM_API_KEY` | — | Groq or HuggingFace API key |
| `LLM_BASE_URL` | Groq endpoint | OpenAI-compatible base URL |
| `CODER_MODEL` | `openai/gpt-oss-120b` | Model for code generation |
| `REASONING_MODEL` | `openai/gpt-oss-120b` | Model for planning/review |
| `DATABASE_URL` | localhost:5432 | PostgreSQL connection string |
| `SUBTASK_PARALLELISM` | `3` | Concurrent subtasks |
| `MAX_FIX_ATTEMPTS` | `3` | Coder→Reviewer retry budget |
| `SANDBOX_USE_DOCKER` | `true` | Use Docker sandbox for code execution |
| `TASK_QUEUE` | `background` | `background` or `celery` |
| `LANGFUSE_PUBLIC_KEY` | — | Enable Langfuse tracing (optional) |

---

## API endpoints

| Method | Path | Description |
|---|---|---|
| `POST` | `/tasks` | Submit a new task |
| `GET` | `/tasks` | List all runs |
| `GET` | `/tasks/{id}` | Get run status |
| `GET` | `/tasks/{id}/diff` | Get git diffs for approval |
| `GET` | `/tasks/{id}/events` | SSE stream of live agent events |
| `POST` | `/tasks/{id}/approve` | Approve / reject per-file |
| `POST` | `/tasks/{id}/resume` | Resume with human guidance |
| `GET` | `/eval` | Latest evaluation report |

---

## Enabling Celery (optional)

For out-of-process task execution set `TASK_QUEUE=celery` in `.env`, then run a worker:

```bash
celery -A devsquad.celery_app worker --loglevel=info
```

---

## Enabling Langfuse tracing (optional)

Set `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` in `.env`. Every run will get a trace with router / coder / reviewer spans and per-call LLM generations. Leave both empty (the default) to run without tracing.

---

## License

Copyright © 2026 rambahal371. All rights reserved.

This code is proprietary and confidential. Unauthorized copying, distribution, or use of this project, via any medium, is strictly prohibited.
