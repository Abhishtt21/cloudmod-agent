"""Model-agnostic LLM client.

Speaks the OpenAI-compatible `/chat/completions` protocol with tool
calling, which
Gemini, Groq, OpenRouter, Ollama, vLLM and OpenAI all expose. That lets
you build
against a free tier or a local model and swap in a stronger one later
without
touching the agent code.

Stdlib only (urllib), so there is nothing to install.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Protocol

# Base URLs for providers that offer free tiers or run locally.
PROVIDERS: dict[str, dict[str, str]] = {
    "gemini": {
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "key_env": "GEMINI_API_KEY",
        "default_model": "gemini-2.5-flash",
    },
    "groq": {
        "base_url": "https://api.groq.com/openai/v1",
        "key_env": "GROQ_API_KEY",
        "default_model": "llama-3.3-70b-versatile",
    },
    "openrouter": {
        "base_url": "https://openrouter.ai/api/v1",
        "key_env": "OPENROUTER_API_KEY",
        "default_model": "qwen/qwen-2.5-coder-32b-instruct:free",
    },
    "ollama": {
        "base_url": "http://localhost:11434/v1",
        "key_env": "",
        "default_model": "qwen2.5-coder:7b",
    },
    "openai": {
        "base_url": "https://api.openai.com/v1",
        "key_env": "OPENAI_API_KEY",
        "default_model": "gpt-4o-mini",
    },
}


class LLMError(RuntimeError):
    pass


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class LLMResponse:
    content: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0

    def as_message(self) -> dict[str, Any]:
        """Render this response as an assistant chat message."""
        msg: dict[str, Any] = {
            "role": "assistant",
            "content": self.content or "",
        }
        if self.tool_calls:
            msg["tool_calls"] = [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {
                        "name": tc.name,
                        "arguments": json.dumps(tc.arguments),
                    },
                }
                for tc in self.tool_calls
            ]
        return msg


class LLM(Protocol):
    model: str

    def chat(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> LLMResponse: ...


class OpenAICompatibleLLM:
    """Minimal client for any OpenAI-compatible chat endpoint."""

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str | None = None,
        temperature: float = 0.0,
        timeout: float = 120.0,
        max_retries: int = 4,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.temperature = temperature
        self.timeout = timeout
        self.max_retries = max_retries

    @classmethod
    def from_env(
        cls, provider: str | None = None, model: str | None = None
    ) -> OpenAICompatibleLLM:
        """Build a client from CLOUDMOD_* env vars or a provider preset.

        Precedence: explicit args >
        CLOUDMOD_BASE_URL/CLOUDMOD_MODEL/CLOUDMOD_API_KEY > preset.
        """
        provider = provider or os.environ.get("CLOUDMOD_PROVIDER", "gemini")
        preset = PROVIDERS.get(provider)
        base_url = os.environ.get("CLOUDMOD_BASE_URL") or (preset or {}).get(
            "base_url"
        )
        if not base_url:
            raise LLMError(
                f"Unknown provider '{provider}'. Use one of "
                f"{sorted(PROVIDERS)} or set CLOUDMOD_BASE_URL."
            )
        model = (
            model
            or os.environ.get("CLOUDMOD_MODEL")
            or (preset or {}).get("default_model")
        )
        if not model:
            raise LLMError("No model set. Pass --model or set CLOUDMOD_MODEL.")
        key_env = (preset or {}).get("key_env", "")
        api_key = os.environ.get("CLOUDMOD_API_KEY") or (
            os.environ.get(key_env) if key_env else None
        )
        if key_env and not api_key and provider != "ollama":
            raise LLMError(
                f"Missing API key: set {key_env} (or CLOUDMOD_API_KEY)."
            )
        return cls(base_url=base_url, model=model, api_key=api_key)

    def chat(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> LLMResponse:
        payload = {
            "model": self.model,
            "messages": messages,
            "tools": tools,
            "tool_choice": "auto",
            "temperature": self.temperature,
        }
        data = self._post("/chat/completions", payload)
        try:
            choice = data["choices"][0]["message"]
        except (KeyError, IndexError) as exc:
            raise LLMError(
                f"Unexpected response shape: {json.dumps(data)[:500]}"
            ) from exc

        tool_calls = []
        for i, tc in enumerate(choice.get("tool_calls") or []):
            fn = tc.get("function", {})
            raw_args = fn.get("arguments") or "{}"
            try:
                args = (
                    json.loads(raw_args)
                    if isinstance(raw_args, str)
                    else dict(raw_args)
                )
            except json.JSONDecodeError:
                # Keep going: the agent reports the bad call back to the
                # model.
                args = {"__invalid_json__": raw_args}
            tool_calls.append(
                ToolCall(
                    id=tc.get("id") or f"call_{i}",
                    name=fn.get("name", ""),
                    arguments=args,
                )
            )

        usage = data.get("usage") or {}
        return LLMResponse(
            content=choice.get("content") or "",
            tool_calls=tool_calls,
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
        )

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        body = json.dumps(payload).encode()
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        delay = 2.0
        last_err: Exception | None = None
        for attempt in range(self.max_retries + 1):
            req = urllib.request.Request(
                self.base_url + path, data=body, headers=headers, method="POST"
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    return json.loads(resp.read().decode())
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode(errors="replace")[:500]
                # Free tiers throttle often: back off on 429 and
                # transient 5xx.
                if (
                    exc.code in (429, 500, 502, 503, 504)
                    and attempt < self.max_retries
                ):
                    retry_after = (
                        exc.headers.get("Retry-After") if exc.headers else None
                    )
                    time.sleep(
                        float(retry_after)
                        if retry_after and retry_after.isdigit()
                        else delay
                    )
                    delay *= 2
                    last_err = LLMError(f"HTTP {exc.code}: {detail}")
                    continue
                raise LLMError(f"HTTP {exc.code}: {detail}") from exc
            except (urllib.error.URLError, TimeoutError) as exc:
                if attempt < self.max_retries:
                    time.sleep(delay)
                    delay *= 2
                    last_err = exc
                    continue
                raise LLMError(
                    f"Could not reach {self.base_url}: {exc}"
                ) from exc
        raise LLMError(f"Gave up after retries: {last_err}")


class ScriptedLLM:
    """Deterministic fake LLM that replays canned responses.

    Used by the test suite and `cloudmod demo` so the whole pipeline can
    be
    exercised without an API key or network access.
    """

    def __init__(
        self, responses: list[LLMResponse], model: str = "scripted"
    ) -> None:
        self.model = model
        self._responses = list(responses)
        self.calls: list[list[dict[str, Any]]] = []

    def chat(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> LLMResponse:
        self.calls.append([dict(m) for m in messages])
        if not self._responses:
            return LLMResponse(content="(script exhausted)")
        return self._responses.pop(0)
