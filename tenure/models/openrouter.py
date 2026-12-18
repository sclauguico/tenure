"""OpenRouter chat completions. One API, any provider's model."""

import json

import httpx

from ..config import settings
from .base import Permanent, RateLimited, Reply, ToolCall, Transient

URL = "https://openrouter.ai/api/v1/chat/completions"
_client = httpx.Client(timeout=httpx.Timeout(60.0, connect=5.0))


def complete(model: str, messages: list[dict], tools: list[dict] | None = None) -> Reply:
    body = {"model": model, "messages": messages, "usage": {"include": True}}
    if tools:
        body["tools"] = tools
    try:
        r = _client.post(
            URL, json=body, headers={"Authorization": f"Bearer {settings.openrouter_key}"}
        )
    except httpx.TimeoutException as e:
        raise Transient(f"{model} timeout") from e
    except httpx.TransportError as e:
        raise Transient(f"{model} {type(e).__name__}") from e

    if r.status_code == 429:
        raise RateLimited(float(r.headers.get("retry-after", "10") or 10), f"{model} 429")
    if r.status_code >= 500 or r.status_code in (408, 409):
        raise Transient(f"{model} {r.status_code}")
    if r.status_code >= 400:
        raise Permanent(f"{model} {r.status_code}: {r.text[:200]}")

    data = r.json()
    if "error" in data:  # OpenRouter sometimes returns 200 with an upstream error
        raise Transient(f"{model} upstream: {str(data['error'])[:200]}")
    msg = data["choices"][0]["message"]
    usage = data.get("usage") or {}
    calls = [
        ToolCall(c["id"], c["function"]["name"], json.loads(c["function"]["arguments"] or "{}"))
        for c in msg.get("tool_calls") or []
    ]
    return Reply(
        model=data.get("model", model),
        text=msg.get("content") or "",
        tool_calls=calls,
        tokens_in=usage.get("prompt_tokens", 0),
        tokens_out=usage.get("completion_tokens", 0),
        cost_usd=float(usage.get("cost") or 0),
    )
