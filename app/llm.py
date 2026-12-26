"""One small wrapper around the Nebius API (OpenAI-compatible)."""
import json
import re
from functools import lru_cache

from langfuse.openai import OpenAI  # same client as openai.OpenAI, plus a trace of every call

from app.config import MODEL, NEBIUS_API_KEY, NEBIUS_BASE_URL, REASONING_EFFORT


@lru_cache
def client() -> OpenAI:
    if not NEBIUS_API_KEY or not MODEL:
        raise RuntimeError("Set NEBIUS_API_KEY and MODEL in .env, then run: docker compose up -d")
    return OpenAI(api_key=NEBIUS_API_KEY, base_url=NEBIUS_BASE_URL, timeout=120, max_retries=4)


def chat(name: str, messages: list[dict], tools: list[dict] | None = None):
    """Returns the assistant message. `name` is how the call appears in Langfuse."""
    extra = {"tools": tools} if tools else {}
    if REASONING_EFFORT:
        extra["reasoning_effort"] = REASONING_EFFORT
    for _ in range(2):
        response = client().chat.completions.create(
            name=f"{name} model call", model=MODEL, messages=messages, temperature=0, max_tokens=6000, **extra)
        choice = response.choices[0]
        # A reasoning model sometimes spends the whole limit on thinking and returns nothing. Ask once more.
        if choice.finish_reason != "length":
            break
    return choice.message


def text_of(message) -> str:
    """Some open models print their reasoning inside <think> tags. Drop it."""
    return re.sub(r"<think>.*?</think>", "", message.content or "", flags=re.S).strip()


def parse_json(text: str) -> dict:
    found = re.search(r"\{.*\}", text, flags=re.S)
    return json.loads(found[0]) if found else {}
