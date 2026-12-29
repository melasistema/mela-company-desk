"""Claude, through the official SDK and the Messages API."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import anthropic

from ..config.llm import AnthropicProvider
from ..tools.registry import Tool
from .base import Conversation, Exchange, ProviderError, ToolCall, ToolResult, Turn, shown

#: If Claude declines a request for safety, another Claude model answers it in the same call.
_FALLBACK = "server-side-fallback-2026-07-01"


class Claude:
    def __init__(self, name: str, settings: AnthropicProvider) -> None:
        self.name, self.model, self.settings = name, settings.model, settings
        self._key = settings.api_key.get_secret_value()
        self._client = anthropic.Anthropic(api_key=self._key, timeout=settings.timeout)

    def start(self, system: str, question: str, tools: Sequence[Tool[Any]],
              previous: Sequence[Exchange] = ()) -> Conversation:
        return _Conversation(self, system, question, tools, previous)

    def missing(self) -> str | None:
        try:
            self._client.with_options(timeout=5, max_retries=0).models.retrieve(self.model)
        except anthropic.AnthropicError as e:
            return str(self.error(e))
        return None

    def create(self, request: dict[str, Any]) -> Any:
        try:
            return self._client.beta.messages.create(**request)
        except anthropic.BadRequestError:
            raise
        except anthropic.AnthropicError as e:
            raise self.error(e) from None

    def error(self, error: anthropic.AnthropicError) -> ProviderError:
        said = shown(getattr(error, "message", error), self._key)
        match error:
            case anthropic.APITimeoutError():
                return ProviderError("slow", f"{self.name} did not answer in time; `timeout` in "
                                             "llm.yaml is the limit for one step")
            case anthropic.AuthenticationError() | anthropic.PermissionDeniedError():
                return ProviderError("key", f"{self.name} refused the key")
            case anthropic.NotFoundError():
                return ProviderError("model", f'{self.name} has no model "{self.model}": {said}')
            case anthropic.APIConnectionError():
                return ProviderError("unreachable", f"{self.name} cannot be reached")
            case anthropic.BadRequestError():
                return ProviderError("failed", f"{self.name} refused the request: {said}")
        return ProviderError("failed", f"{self.name} failed: {said}")


class _Conversation:
    """Claude's thinking is only valid in the conversation it came from: messages are added,
    never changed, and what Claude sent goes back exactly as it was."""

    def __init__(self, claude: Claude, system: str, question: str,
                 tools: Sequence[Tool[Any]], previous: Sequence[Exchange]) -> None:
        self._claude = claude
        self._messages: list[dict[str, Any]] = [
            *(message for one in previous for message in (
                {"role": "user", "content": one.question},
                {"role": "assistant", "content": one.answer})),
            {"role": "user", "content": question}]
        self._request: dict[str, Any] = {
            "model": claude.model, "max_tokens": claude.settings.max_tokens, "system": system,
            "cache_control": {"type": "ephemeral"},
            "output_config": {"effort": claude.settings.effort},
            "betas": [_FALLBACK], "fallbacks": "default"}
        if tools:
            self._request["tools"] = [
                {"name": t.name, "description": t.description, "input_schema": t.schema}
                for t in tools]

    def step(self) -> Turn:
        response = self._send()
        self._messages.append({"role": "assistant", "content": response.content})
        text = "".join(block.text for block in response.content if block.type == "text").strip()
        calls = tuple(ToolCall(block.id, block.name, block.input)
                      for block in response.content if block.type == "tool_use")
        usage = response.usage
        read = (usage.input_tokens + (usage.cache_read_input_tokens or 0)
                + (usage.cache_creation_input_tokens or 0))
        stop = {"refusal": "refused", "max_tokens": "cut", "pause_turn": "paused",
                "model_context_window_exceeded": "cut"}.get(response.stop_reason or "")
        if stop:  # a call that was cut off must not run
            calls = ()
        return Turn(text, calls, stop or ("calls" if calls else "end"),  # type: ignore[arg-type]
                    read, usage.output_tokens, response.model)

    def _send(self) -> Any:
        while True:
            try:
                return self._claude.create({**self._request, "messages": self._messages})
            except anthropic.BadRequestError as e:
                # Not every model has both.
                said = str(e).lower()
                if "fallbacks" in self._request and "fallback" in said:
                    del self._request["fallbacks"], self._request["betas"]
                elif "output_config" in self._request and "effort" in said:
                    del self._request["output_config"]
                else:
                    raise self._claude.error(e) from None

    def results(self, results: Sequence[ToolResult]) -> None:
        # All in one message: apart, they would teach Claude to ask for one at a time.
        self._messages.append({"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": r.call_id, "content": r.content,
             "is_error": not r.ok} for r in results]})

    def say(self, text: str) -> None:
        self._messages.append({"role": "user", "content": text})
