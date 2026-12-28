"""AgentScope integration: its Agent loop over our LiteLLM-only chat model."""

from __future__ import annotations

import json
from typing import Any, cast

from agentscope.agent import Agent, ModelConfig, ReActConfig
from agentscope.credential import CredentialBase
from agentscope.formatter import FormatterBase
from agentscope.message import Msg, TextBlock, UserMsg
from agentscope.model import ChatModelBase, ChatResponse, ChatUsage
from agentscope.tool import Toolkit

from app.query.llm import LlmClient, LlmMessage, ModelRole


class _LiteLlmCredential(CredentialBase):
    """Credential marker only: the LiteLLM client owns gateway auth."""


class _LiteLlmParameters(ChatModelBase.Parameters):
    temperature: float = 0.0
    max_tokens: int | None = None


class _TextFormatter(FormatterBase):
    """AgentScope formatter for plain text messages (no media blocks)."""

    async def format(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        del kwargs
        msgs = args[0] if args else []
        return [
            {"role": msg.role, "content": msg.get_text_content()} for msg in cast(list[Msg], msgs)
        ]


class LiteLlmChatModel(ChatModelBase):
    """AgentScope chat model whose only backend is our role-based LiteLLM client."""

    Parameters = _LiteLlmParameters

    def __init__(
        self,
        role: ModelRole,
        client: LlmClient,
        *,
        temperature: float = 0.0,
        max_tokens: int | None = None,
    ) -> None:
        super().__init__(
            _LiteLlmCredential(),
            role,
            _LiteLlmParameters(temperature=temperature, max_tokens=max_tokens),
            stream=False,
            max_retries=0,
            context_size=32768,
        )
        self.role = role
        self.client = client
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.formatter = _TextFormatter()

    async def _call_api(
        self,
        model_name: str,
        messages: list[Msg],
        tools: list[dict[str, Any]] | None = None,
        tool_choice: Any = None,
        **kwargs: Any,
    ) -> ChatResponse:
        del tools, tool_choice, kwargs
        converted: list[LlmMessage] = []
        for msg in messages:
            text = msg.get_text_content() or ""
            if msg.role == "assistant" and not text.strip():
                continue
            converted.append(LlmMessage(role=msg.role, content=text))
        result = await self.client.complete(
            self.role,
            converted,
            temperature=self.temperature,
            max_tokens=self.max_tokens,
        )
        return ChatResponse(
            content=[TextBlock(text=result.text)],
            is_last=True,
            usage=ChatUsage(
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
                time=result.time_seconds,
            ),
        )


class AgentScopeRoleRunner:
    """Runs exactly one AgentScope reasoning iteration for a role."""

    def __init__(self, client: LlmClient) -> None:
        self.client = client

    async def ask(
        self,
        role: ModelRole,
        *,
        system_prompt: str,
        payload: dict[str, Any],
        toolkit: Toolkit | None = None,
    ) -> str:
        agent = Agent(
            name=f"smq-{role}",
            system_prompt=system_prompt,
            model=LiteLlmChatModel(role, self.client),
            toolkit=toolkit,
            react_config=ReActConfig(max_iters=1),
            model_config=ModelConfig(max_retries=0),
        )
        reply = await agent.reply(
            UserMsg(
                name="smq-orchestrator",
                content=json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
            )
        )
        return reply.get_text_content() or ""


__all__ = ["AgentScopeRoleRunner", "LiteLlmChatModel"]
