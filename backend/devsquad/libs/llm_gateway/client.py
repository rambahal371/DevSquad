"""
Thin wrapper around an OpenAI-compatible chat completions endpoint.

Points at settings.LLM_BASE_URL, which should be either:
  - your LiteLLM proxy (recommended for production — gives you retries,
    fallbacks, budgets, and caching for free), or
  - https://router.huggingface.co/v1 directly (fine for local testing)

Both paths use the OpenAI SDK's client shape, so nothing else in the
codebase needs to know which one is in use.
"""
import json
import os
import re
import time
import logging
from dataclasses import dataclass
from typing import Any

from openai import OpenAI, APIError, APITimeoutError, RateLimitError
from pydantic import BaseModel, TypeAdapter
from tenacity import (
    retry, stop_after_attempt, wait_exponential, wait_fixed, retry_if_exception_type,
    before_sleep_log,
)

from devsquad.config import settings

logger = logging.getLogger("devsquad.llm_gateway")


# A rate-limit wait longer than this means the provider quota is exhausted on
# a scale no in-run retry can survive (e.g. Groq tokens-per-DAY: "try again in
# 14m59s"). Retrying would just stall the subtask into its timeout, so we fail
# fast with a clear error instead.
MAX_RATE_LIMIT_WAIT_SECONDS = 120.0


def _parse_retry_after(exc: RateLimitError) -> float | None:
    """Extract the suggested wait from Groq's rate-limit message.
    Handles both 'try again in 11.475s' and the quota-exhausted
    'try again in 14m59.424s' / '1h2m3s' forms."""
    try:
        msg = str(exc)
        m = re.search(r"try again in\s+(?:(\d+)h)?(?:(\d+)m)?([\d.]+)s", msg, re.IGNORECASE)
        if m:
            hours = int(m.group(1) or 0)
            minutes = int(m.group(2) or 0)
            return hours * 3600 + minutes * 60 + float(m.group(3)) + 1.0  # +1s buffer
    except Exception:
        pass
    return None


def _wait_for_rate_limit(exc: RateLimitError) -> None:
    """Sleep for the duration suggested by the rate-limit error, or a default
    backoff. Raises LLMCallFailed (not retried by tenacity) when the suggested
    wait is hopelessly long — i.e. a daily/hourly quota is exhausted."""
    wait = _parse_retry_after(exc)
    if wait and wait > MAX_RATE_LIMIT_WAIT_SECONDS:
        raise LLMCallFailed(
            f"Provider quota exhausted — rate-limit response asks to wait {wait:.0f}s "
            f"(> {MAX_RATE_LIMIT_WAIT_SECONDS:.0f}s cap), giving up instead of stalling: {exc}"
        ) from exc
    if wait:
        logger.warning("Rate limited — waiting %.1fs as suggested by API...", wait)
        time.sleep(wait)
    else:
        logger.warning("Rate limited — waiting 15s (default backoff)...")
        time.sleep(15)


def build_llm_client(api_key: str) -> OpenAI:
    """
    Builds an OpenAI-compatible client. If both LANGFUSE_PUBLIC_KEY and
    LANGFUSE_SECRET_KEY are set, every call made through the returned client
    is automatically traced to Langfuse (prompt, response, tokens, latency,
    cost) via Langfuse's drop-in OpenAI wrapper — same call surface as the
    plain OpenAI client, so nothing else in this codebase changes.

    Both keys are empty by default, so by default this returns a plain
    `openai.OpenAI` client — identical behavior to before this function
    existed. Verified: the fallback path (no keys set, or `langfuse` not
    installed) behaves identically to the old direct `OpenAI(...)` call.
    NOT verified against a live Langfuse project (no credentials/network
    access to one from the environment this was written in).
    """
    if settings.LANGFUSE_PUBLIC_KEY and settings.LANGFUSE_SECRET_KEY:
        try:
            # The langfuse.openai wrapper configures its Langfuse client from
            # process env vars. settings may have been loaded from a .env file
            # whose values never reached os.environ (or from another cwd), so
            # push them explicitly before the import — this was a real gap:
            # LANGFUSE_HOST was logged but never actually passed anywhere.
            os.environ.setdefault("LANGFUSE_PUBLIC_KEY", settings.LANGFUSE_PUBLIC_KEY)
            os.environ.setdefault("LANGFUSE_SECRET_KEY", settings.LANGFUSE_SECRET_KEY)
            if settings.LANGFUSE_HOST:
                os.environ.setdefault("LANGFUSE_HOST", settings.LANGFUSE_HOST)
            from langfuse.openai import OpenAI as LangfuseOpenAI  # noqa: WPS433 - intentional lazy/optional import
            logger.info("Langfuse tracing enabled for LLM calls (host=%s).", settings.LANGFUSE_HOST)
            return LangfuseOpenAI(
                base_url=settings.LLM_BASE_URL, api_key=api_key,
                timeout=settings.LLM_REQUEST_TIMEOUT_SECONDS, max_retries=0,
            )
        except ImportError:
            logger.warning(
                "LANGFUSE_PUBLIC_KEY/LANGFUSE_SECRET_KEY are set but the `langfuse` "
                "package isn't installed; falling back to untraced calls. "
                "Run: pip install langfuse"
            )
    # timeout=settings.LLM_REQUEST_TIMEOUT_SECONDS (default 60s): the SDK's own
    # default is 600s per attempt with NO explicit override otherwise — this
    # is the fix for calls appearing to hang for a very long time.
    # max_retries=0: the SDK has its OWN internal retry layer separate from
    # our tenacity-based one below; leaving both on multiplies worst-case
    # wait time (SDK retries x our retries x up to 600s each) for no benefit,
    # since our layer already has fallback-model logic the SDK's doesn't.
    return OpenAI(
        base_url=settings.LLM_BASE_URL, api_key=api_key,
        timeout=settings.LLM_REQUEST_TIMEOUT_SECONDS, max_retries=0,
    )


_client = build_llm_client(settings.LLM_API_KEY or settings.HF_TOKEN)


class LLMCallFailed(Exception):
    """Raised when a model call fails after all retries (and fallback, if configured)."""


def _ensure_token() -> None:
    """
    Checked inside call_coder/call_reasoner (not at import time) so that tests
    which mock those two functions — see tests/test_agents.py — never hit this
    and don't need a real token. Anything that actually reaches the network
    gets a clear error immediately instead of a confusing 401 later.
    """
    api_key = settings.LLM_API_KEY or settings.HF_TOKEN
    if not api_key:
        raise LLMCallFailed(
            "LLM_API_KEY or HF_TOKEN is not set. Copy .env.example to .env and add:\n"
            "- For Groq: LLM_API_KEY from console.groq.com (fast, generous free tier)\n"
            "- For HuggingFace: HF_TOKEN from huggingface.co/settings/tokens\n"
            "Set LLM_BASE_URL accordingly (Groq: https://api.groq.com/openai/v1, HF: https://router.huggingface.co/v1)"
        )


@dataclass
class LLMResult:
    text: str
    tokens_used: int | None
    duration_ms: int


def _retryable():
    return retry(
        reraise=True,
        stop=stop_after_attempt(settings.LLM_MAX_RETRIES),
        wait=wait_exponential(multiplier=1, min=2, max=30),
        retry=retry_if_exception_type((APIError, APITimeoutError, RateLimitError)),
        before_sleep=before_sleep_log(logger, logging.WARNING),
    )


@_retryable()
def _call(model: str, messages: list[dict], temperature: float = 0.2) -> LLMResult:
    start = time.monotonic()
    try:
        response = _client.chat.completions.create(
            model=model, messages=messages, temperature=temperature,
        )
    except RateLimitError as exc:
        _wait_for_rate_limit(exc)
        raise  # tenacity will retry after the sleep
    duration_ms = int((time.monotonic() - start) * 1000)
    text = response.choices[0].message.content or ""
    tokens_used = getattr(response.usage, "total_tokens", None) if response.usage else None
    return LLMResult(text=text, tokens_used=tokens_used, duration_ms=duration_ms)


def _call_with_fallback(primary_model: str, fallback_model: str | None, messages, temperature=0.2) -> LLMResult:
    try:
        return _call(primary_model, messages, temperature)
    except (APIError, APITimeoutError, RateLimitError) as exc:
        if fallback_model:
            logger.warning("Primary model %s failed after retries (%s); trying fallback %s",
                            primary_model, exc, fallback_model)
            try:
                return _call(fallback_model, messages, temperature)
            except (APIError, APITimeoutError, RateLimitError) as fallback_exc:
                raise LLMCallFailed(
                    f"Both primary ({primary_model}) and fallback ({fallback_model}) failed: {fallback_exc}"
                ) from fallback_exc
        raise LLMCallFailed(f"{primary_model} failed after retries: {exc}") from exc


def call_coder(messages: list[dict], temperature: float = 0.2) -> LLMResult:
    _ensure_token()
    return _call_with_fallback(settings.CODER_MODEL, None, messages, temperature)


def call_reasoner(messages: list[dict], temperature: float = 0.2) -> LLMResult:
    _ensure_token()
    return _call_with_fallback(settings.REASONING_MODEL, None, messages, temperature)


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str  # raw JSON string, same as the wire format — caller parses it


@dataclass
class LLMToolResult:
    """
    Result of a native tool-calling turn. Unlike LLMResult (plain text), this
    carries either tool_calls (the model wants to invoke one or more tools)
    or content (the model replied with plain text instead) — never both, per
    the OpenAI tool-calling contract. `assistant_message` is the exact dict
    to append back into the conversation for the next turn (required so the
    model sees its own prior tool-call request when you send the tool
    results back).
    """
    tool_calls: list[ToolCall]
    content: str | None
    assistant_message: dict
    tokens_used: int | None
    duration_ms: int


@_retryable()
def _call_with_tools(model: str, messages: list[dict], tools: list[dict], temperature: float = 0.2) -> LLMToolResult:
    start = time.monotonic()
    try:
        response = _client.chat.completions.create(
            model=model, messages=messages, tools=tools, tool_choice="auto", temperature=temperature,
        )
    except RateLimitError as exc:
        _wait_for_rate_limit(exc)
        raise  # tenacity will retry after the sleep
    duration_ms = int((time.monotonic() - start) * 1000)
    message = response.choices[0].message
    tokens_used = getattr(response.usage, "total_tokens", None) if response.usage else None

    raw_tool_calls = getattr(message, "tool_calls", None) or []
    tool_calls = [
        ToolCall(id=tc.id, name=tc.function.name, arguments=tc.function.arguments)
        for tc in raw_tool_calls
    ]
    assistant_message = {
        "role": "assistant",
        "content": message.content,
        **({"tool_calls": [
            {"id": tc.id, "type": "function",
             "function": {"name": tc.function.name, "arguments": tc.function.arguments}}
            for tc in raw_tool_calls
        ]} if raw_tool_calls else {}),
    }
    return LLMToolResult(
        tool_calls=tool_calls, content=message.content, assistant_message=assistant_message,
        tokens_used=tokens_used, duration_ms=duration_ms,
    )


def call_coder_with_tools(messages: list[dict], tools: list[dict], temperature: float = 0.2) -> LLMToolResult:
    """
    Native tool-calling with automatic rate-limit retry built in.
    Rate-limit waits are transparent to the ReAct loop — they don't consume iterations.
    """
    _ensure_token()
    max_rl_retries = 8
    for attempt in range(max_rl_retries):
        try:
            return _call_with_tools(settings.CODER_MODEL, messages, tools, temperature)
        except RateLimitError as exc:
            if attempt == max_rl_retries - 1:
                raise LLMCallFailed(f"{settings.CODER_MODEL} rate-limited after {max_rl_retries} retries: {exc}") from exc
            wait = _parse_retry_after(exc) or 15.0
            if wait > MAX_RATE_LIMIT_WAIT_SECONDS:
                raise LLMCallFailed(
                    f"{settings.CODER_MODEL} quota exhausted — provider asks to wait {wait:.0f}s, "
                    f"giving up instead of stalling the run: {exc}"
                ) from exc
            logger.warning("Rate limited (attempt %d/%d) — waiting %.1fs...", attempt + 1, max_rl_retries, wait)
            time.sleep(wait)
        except (APIError, APITimeoutError) as exc:
            raise LLMCallFailed(f"{settings.CODER_MODEL} tool-call request failed: {exc}") from exc


def parse_json_response(text: str) -> Any:
    """
    Models sometimes wrap JSON in markdown fences or <think>...</think> reasoning
    blocks. Strip those before parsing, and raise a clear error if it still isn't
    valid JSON so the caller can decide whether to retry.
    
    Also handles cases where models return multiple JSON objects or extra text.
    """
    cleaned = text.strip()

    # Strip <think>...</think> reasoning blocks (qwen3 and similar models)
    import re as _re
    cleaned = _re.sub(r"<think>.*?</think>", "", cleaned, flags=_re.DOTALL).strip()

    # Remove markdown code fences
    if cleaned.startswith("```"):
        parts = cleaned.split("```")
        if len(parts) >= 2:
            cleaned = parts[1]
            if cleaned.startswith("json"):
                cleaned = cleaned[4:]
            cleaned = cleaned.strip()
    
    # Try to find the first complete JSON object or array
    # Handle cases where there's extra text after the JSON
    try:
        # First attempt: parse as-is
        return json.loads(cleaned)
    except json.JSONDecodeError as e:
        # Second attempt: try to extract just the first JSON object/array
        logger.warning(f"Initial JSON parse failed: {e}. Attempting to extract first valid JSON...")
        
        # Find the boundaries of the first JSON structure
        for start_char in ['{', '[']:
            start_idx = cleaned.find(start_char)
            if start_idx == -1:
                continue
            
            # Count braces/brackets to find the matching closing character
            end_char = '}' if start_char == '{' else ']'
            depth = 0
            in_string = False
            escape_next = False
            
            for i in range(start_idx, len(cleaned)):
                char = cleaned[i]
                
                if escape_next:
                    escape_next = False
                    continue
                
                if char == '\\':
                    escape_next = True
                    continue
                
                if char == '"' and not escape_next:
                    in_string = not in_string
                    continue
                
                if not in_string:
                    if char == start_char:
                        depth += 1
                    elif char == end_char:
                        depth -= 1
                        if depth == 0:
                            # Found complete JSON structure
                            json_str = cleaned[start_idx:i+1]
                            try:
                                return json.loads(json_str)
                            except json.JSONDecodeError:
                                continue
        
        # If nothing worked, raise the original error
        raise


def parse_structured(text: str, schema: type[BaseModel] | TypeAdapter) -> Any:
    """
    parse_json_response() + Pydantic schema validation in one step.

    `schema` is either a BaseModel subclass (validates a JSON object, returns
    a model instance) or a TypeAdapter (validates a bare JSON array/other
    plain type — e.g. TypeAdapter(list[SubtaskItem]) for the Planner, which
    returns a raw array, not an object).

    If the schema expects a list but the model returned a single object, it is
    automatically wrapped in a list — some models return a single item instead
    of a one-element array.

    Raises pydantic.ValidationError on a shape/type mismatch — a ValueError
    subclass, so it's caught by the exact same `except ValueError:` retry
    blocks every agent already had for JSON parse failures.
    """
    parsed = parse_json_response(text)
    if isinstance(schema, TypeAdapter):
        # If schema expects a list but model returned a single dict, wrap it
        if isinstance(parsed, dict):
            # Handle {"subtasks": [...]} wrapper pattern some models use
            for key in ("subtasks", "tasks", "items", "result", "data"):
                if key in parsed and isinstance(parsed[key], list):
                    try:
                        return schema.validate_python(parsed[key])
                    except Exception:
                        pass
            # Try wrapping the whole dict as a single-element list
            try:
                return schema.validate_python([parsed])
            except Exception:
                pass
        return schema.validate_python(parsed)
    return schema.model_validate(parsed)
