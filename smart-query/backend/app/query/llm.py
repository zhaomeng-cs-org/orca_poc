"""Role-based LiteLLM client used by the question-answering orchestrator.

Business code refers to the four model *roles* only. The LiteLLM gateway maps
each role alias to a concrete deployment; no vendor SDK is imported here.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Literal, Protocol

import litellm

ModelRole = Literal["intent", "plan", "sql", "format"]
MODEL_ROLES: tuple[ModelRole, ...] = ("intent", "plan", "sql", "format")


@dataclass(frozen=True, slots=True)
class LlmMessage:
    role: str
    content: str


@dataclass(frozen=True, slots=True)
class LlmResult:
    text: str
    input_tokens: int
    output_tokens: int
    time_seconds: float


class LlmClient(Protocol):
    """The single seam tests replace: model text in, model text out."""

    async def complete(
        self,
        role: ModelRole,
        messages: list[LlmMessage],
        *,
        temperature: float = 0.0,
        max_tokens: int | None = None,
    ) -> LlmResult: ...


class LiteLlmClient:
    """Thin LiteLLM adapter. ``model`` is always a role alias/model group."""

    def __init__(
        self,
        *,
        api_base: str | None = None,
        api_key: str | None = None,
        timeout: float | None = None,
    ) -> None:
        self.api_base = api_base
        self._api_key = api_key
        self.timeout = timeout

    async def complete(
        self,
        role: ModelRole,
        messages: list[LlmMessage],
        *,
        temperature: float = 0.0,
        max_tokens: int | None = None,
    ) -> LlmResult:
        started = time.monotonic()
        kwargs: dict[str, Any] = {
            "model": role,
            "messages": [{"role": item.role, "content": item.content} for item in messages],
            "temperature": temperature,
            # Retry accounting belongs to the orchestrator's 3-call budget.
            "num_retries": 0,
        }
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens
        if self.api_base:
            kwargs["api_base"] = self.api_base
        if self._api_key:
            kwargs["api_key"] = self._api_key
        if self.timeout is not None:
            kwargs["timeout"] = self.timeout
        response = await litellm.acompletion(**kwargs)
        text = response.choices[0].message.content or ""
        usage = getattr(response, "usage", None)
        return LlmResult(
            text=str(text),
            input_tokens=int(getattr(usage, "prompt_tokens", 0) or 0),
            output_tokens=int(getattr(usage, "completion_tokens", 0) or 0),
            time_seconds=time.monotonic() - started,
        )


class LlmBudgetExceededError(RuntimeError):
    """The turn tried to make more model calls than its budget allows."""


class RecordingLlmClient:
    """Budget gate and per-role usage recorder around the real/fake client."""

    def __init__(self, inner: LlmClient, max_calls: int) -> None:
        self.inner = inner
        self.max_calls = max_calls
        self.calls: list[tuple[ModelRole, LlmResult]] = []

    async def complete(
        self,
        role: ModelRole,
        messages: list[LlmMessage],
        *,
        temperature: float = 0.0,
        max_tokens: int | None = None,
    ) -> LlmResult:
        if len(self.calls) >= self.max_calls:
            raise LlmBudgetExceededError(
                f"turn exceeded {self.max_calls} model calls before role {role!r}"
            )
        result = await self.inner.complete(
            role,
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        self.calls.append((role, result))
        return result

    def usage(self) -> dict[str, Any]:
        roles: dict[str, dict[str, Any]] = {
            role: {"calls": 0, "input_tokens": 0, "output_tokens": 0, "time_seconds": 0.0}
            for role in MODEL_ROLES
        }
        for role, result in self.calls:
            bucket = roles[role]
            bucket["calls"] += 1
            bucket["input_tokens"] += result.input_tokens
            bucket["output_tokens"] += result.output_tokens
            bucket["time_seconds"] = round(float(bucket["time_seconds"]) + result.time_seconds, 6)
        return {
            "roles": roles,
            "calls": len(self.calls),
            "input_tokens": sum(item.input_tokens for _, item in self.calls),
            "output_tokens": sum(item.output_tokens for _, item in self.calls),
            "time_seconds": round(sum(item.time_seconds for _, item in self.calls), 6),
        }


__all__ = [
    "MODEL_ROLES",
    "LiteLlmClient",
    "LlmBudgetExceededError",
    "LlmClient",
    "LlmMessage",
    "LlmResult",
    "ModelRole",
    "RecordingLlmClient",
]
