"""
Central configuration for DevSquad, loaded from environment variables.
Copy .env.example to .env and fill in real values before running anything.
"""
import os
from dotenv import load_dotenv

load_dotenv()


def _require(name: str, default: str | None = None) -> str:
    value = os.getenv(name, default)
    if value is None:
        raise RuntimeError(
            f"Missing required environment variable: {name}. "
            f"Copy .env.example to .env and fill it in."
        )
    return value


class Settings:
    # --- Database ---
    DATABASE_URL: str = _require(
        "DATABASE_URL",
        "postgresql+psycopg://devsquad:devsquad@localhost:5432/devsquad",
    )

    @property
    def DATABASE_URL_LIBPQ(self) -> str:
        """
        DATABASE_URL in the plain libpq format psycopg (and therefore
        LangGraph's PostgresSaver, which uses psycopg directly, not through
        SQLAlchemy) expects — e.g. "postgresql://user:pass@host/db".

        DATABASE_URL itself uses SQLAlchemy's "dialect+driver://" syntax
        (postgresql+psycopg://...) so create_engine() picks the psycopg3
        driver — but psycopg.connect() does NOT understand that "+psycopg"
        suffix on its own and raises a connection-string parse error on it.
        Verified in this environment: psycopg.connect() fails on the
        "+psycopg" form with exactly that parse error, and succeeds (reaches
        an actual connection attempt) once it's stripped.
        """
        scheme, _, rest = self.DATABASE_URL.partition("://")
        base_scheme = scheme.split("+", 1)[0]
        return f"{base_scheme}://{rest}"

    # --- LLM access ---
    # Point this at the LiteLLM proxy once you've set it up (infra/litellm_config.yaml),
    # or directly at https://router.huggingface.co/v1 for quick local testing,
    # or use Groq (https://api.groq.com/openai/v1) for faster testing.
    LLM_BASE_URL: str = os.getenv("LLM_BASE_URL", "https://api.groq.com/openai/v1")
    LLM_API_KEY: str = os.getenv("LLM_API_KEY", "")  # Groq API key or HuggingFace token
    HF_TOKEN: str = os.getenv("HF_TOKEN", "")  # Kept for backward compatibility
    CODER_MODEL: str = os.getenv("CODER_MODEL", "openai/gpt-oss-120b")
    REASONING_MODEL: str = os.getenv("REASONING_MODEL", "openai/gpt-oss-120b")
    EMBEDDING_MODEL: str = os.getenv("EMBEDDING_MODEL", "BAAI/bge-m3")
    RERANKER_MODEL: str = os.getenv("RERANKER_MODEL", "BAAI/bge-reranker-v2-m3")

    # --- Retry / fix-loop behavior ---
    MAX_FIX_ATTEMPTS: int = int(os.getenv("MAX_FIX_ATTEMPTS", "3"))
    # cap on the ReAct Coder's OWN internal tool-calling loop (search/lint/test/finish),
    # separate from MAX_FIX_ATTEMPTS above, which caps Coder<->Reviewer retries
    CODER_MAX_TOOL_ITERATIONS: int = int(os.getenv("CODER_MAX_TOOL_ITERATIONS", "6"))
    # how many INDEPENDENT subtasks (no dependency relationship) run concurrently.
    # 1 = fully sequential (the old behavior). Higher values cut wall-clock time on
    # multi-subtask runs but multiply concurrent LLM/sandbox load — tune against
    # your LLM provider's rate limits and how many Docker containers you're
    # comfortable running at once.
    SUBTASK_PARALLELISM: int = int(os.getenv("SUBTASK_PARALLELISM", "3"))
    # Defense-in-depth: a hard ceiling on how long a single subtask can run
    # before the pipeline gives up on it and moves on rather than hanging the
    # whole run indefinitely. Should rarely be hit now that LLM calls have a
    # bounded per-request timeout (LLM_REQUEST_TIMEOUT_SECONDS) — this guards
    # against anything else unexpected blocking.
    SUBTASK_TIMEOUT_SECONDS: int = int(os.getenv("SUBTASK_TIMEOUT_SECONDS", "600"))
    LLM_MAX_RETRIES: int = int(os.getenv("LLM_MAX_RETRIES", "3"))
    # Per-attempt network timeout for LLM calls. The OpenAI SDK's own default
    # is 600s (10 minutes) with its own internal retries on top of ours —
    # compounding into a call that can silently hang for a very long time on
    # a slow/stalled connection. This bounds it to something that fails fast
    # and visibly instead.
    LLM_REQUEST_TIMEOUT_SECONDS: float = float(os.getenv("LLM_REQUEST_TIMEOUT_SECONDS", "60"))

    # --- Sandbox ---
    SANDBOX_TIMEOUT_SECONDS: int = int(os.getenv("SANDBOX_TIMEOUT_SECONDS", "15"))
    SANDBOX_USE_DOCKER: bool = os.getenv("SANDBOX_USE_DOCKER", "true").lower() == "true"

    # --- API auth (simple bearer token; swap for Keycloak JWT validation later) ---
    API_KEY: str = os.getenv("API_KEY", "dev-only-change-me")

    # --- Task queue ---
    # "background" (default) = FastAPI BackgroundTasks, today's behavior, no extra
    # process needed. "celery" = real out-of-process execution via Celery + Redis,
    # but requires a worker running: celery -A devsquad.celery_app worker
    TASK_QUEUE: str = os.getenv("TASK_QUEUE", "background")
    REDIS_URL: str = os.getenv("REDIS_URL", "redis://localhost:6379/0")

    # --- Observability (optional) ---
    # Both empty by default -> LLM calls are untraced, identical to before these
    # settings existed. Set both to enable Langfuse tracing (see libs/llm_gateway/client.py).
    LANGFUSE_PUBLIC_KEY: str = os.getenv("LANGFUSE_PUBLIC_KEY", "")
    LANGFUSE_SECRET_KEY: str = os.getenv("LANGFUSE_SECRET_KEY", "")
    LANGFUSE_HOST: str = os.getenv("LANGFUSE_HOST", "https://cloud.langfuse.com")

    # --- Output ---
    OUTPUT_DIR: str = os.getenv("OUTPUT_DIR", "./output")


settings = Settings()
