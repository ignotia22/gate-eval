"""One tool calling chat completion against OpenRouter, with the real cost.

OpenRouter reports what each call actually cost in its usage block, so the
spend cap is enforced on measured cost rather than on a rate table that drifts.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any

URL = "https://openrouter.ai/api/v1/chat/completions"
USD_TO_GBP = 0.79


class LLMError(RuntimeError):
    pass


@dataclass
class Reply:
    text: str
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_gbp: float = 0.0
    finish_reason: str = ""
    latency_ms: int = 0


def api_key() -> str:
    key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if not key:
        raise LLMError("OPENROUTER_API_KEY is not set. Put it in .env in this folder.")
    return key


def chat(model: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]],
         temperature: float = 0.0, max_tokens: int = 1024,
         disable_reasoning: bool = False, attempts: int = 3) -> Reply:
    body: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "tools": tools,
        "tool_choice": "auto",
        "temperature": temperature,
        "max_tokens": max_tokens,
        "usage": {"include": True},
    }
    if disable_reasoning:
        body["reasoning"] = {"enabled": False}

    last_error: Exception | None = None
    for attempt in range(attempts):
        started = time.time()
        request = urllib.request.Request(
            URL,
            data=json.dumps(body).encode(),
            headers={
                "Authorization": f"Bearer {api_key()}",
                "Content-Type": "application/json",
                "HTTP-Referer": "https://github.com/ignotia22/gate-eval",
                "X-Title": "gate-eval",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=180) as response:
                payload = json.load(response)
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode()[:300]
            last_error = LLMError(f"OpenRouter {exc.code}: {detail}")
            if exc.code in (408, 429, 500, 502, 503, 504) and attempt < attempts - 1:
                time.sleep(2 ** attempt)
                continue
            raise last_error from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            last_error = LLMError(f"network error: {exc}")
            if attempt < attempts - 1:
                time.sleep(2 ** attempt)
                continue
            raise last_error from exc

        if "error" in payload:
            raise LLMError(f"OpenRouter: {payload['error']}")

        choice = payload["choices"][0]
        message = choice.get("message") or {}
        usage = payload.get("usage") or {}
        return Reply(
            text=(message.get("content") or "").strip(),
            tool_calls=list(message.get("tool_calls") or []),
            prompt_tokens=usage.get("prompt_tokens", 0),
            completion_tokens=usage.get("completion_tokens", 0),
            cost_gbp=(usage.get("cost") or 0.0) * USD_TO_GBP,
            finish_reason=choice.get("finish_reason", ""),
            latency_ms=int((time.time() - started) * 1000),
        )

    raise last_error or LLMError("call failed with no error recorded")
