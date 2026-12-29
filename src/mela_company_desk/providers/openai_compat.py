"""Any server with the OpenAI Chat Completions API: oMLX, llama.cpp, Ollama, vLLM, hosted ones."""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Sequence
from typing import Any

import openai

from ..config.llm import OpenAICompatProvider
from ..tools.registry import Tool
from .base import Conversation, Exchange, ProviderError, ToolCall, ToolResult, Turn, shown

_THOUGHTS = re.compile(r"<think>.*?</think>", re.S)
_SWITCHES = ("chat_template_kwargs", "enable_thinking", "reasoning_effort")
_NO_SYSTEM = ("system role", "roles must alternate")


class OpenAICompat:
    def __init__(self, name: str, settings: OpenAICompatProvider) -> None:
        self.name, self.model, self.settings = name, settings.model, settings
        self._key = settings.api_key.get_secret_value() if settings.api_key else ""
        # The SDK would send a request again after a timeout too, while the server is still busy
        # with the first one. The retries are therefore in ask().
        self._client = openai.OpenAI(
            base_url=settings.base_url, api_key=self._key or "none",
            timeout=settings.timeout, max_retries=0)

    def start(self, system: str, question: str, tools: Sequence[Tool[Any]],
              previous: Sequence[Exchange] = ()) -> Conversation:
        return _Conversation(self, system, question, tools, previous)

    def missing(self) -> str | None:
        try:
            found = self.ask(
                lambda: self._client.with_options(timeout=5).models.list().data, retries=0)
        except ProviderError as e:
            return str(e)
        names = [model.id for model in found or ()]
        return None if self.model in names else (
            f'the server has no model "{self.model}" (it has: {", ".join(names) or "none"})')

    def create(self, request: dict[str, Any]) -> Any:
        return self.ask(lambda: self._client.chat.completions.create(**request),
                        retries=self.settings.max_retries)

    def ask(self, send: Callable[[], Any], retries: int) -> Any:
        """One request, sent again if the server was not there or could not take it."""
        where = f"{self.name} ({self.settings.base_url})"
        for attempt in range(retries + 1):
            try:
                return send()
            except openai.APITimeoutError:
                raise ProviderError("slow", f"{where} did not answer in time; `timeout` in "
                                            "llm.yaml is the limit for one step") from None
            except openai.BadRequestError:
                raise
            except (openai.AuthenticationError, openai.PermissionDeniedError):
                # Some servers repeat part of the key.
                raise ProviderError("key", f"{where} refused the key") from None
            except openai.NotFoundError as e:
                raise ProviderError("model", f'{where} has no model "{self.model}", or the '
                                             f"address is wrong: {self._said(e)}") from None
            except (openai.APIConnectionError, openai.RateLimitError,
                    openai.InternalServerError) as e:
                if attempt == retries:
                    if isinstance(e, openai.APIStatusError):
                        raise ProviderError("failed", f"{where} failed: {self._said(e)}") from None
                    raise ProviderError("unreachable", f"{where} cannot be reached") from None
                time.sleep(min(0.5 * 2 ** attempt, 4))
            except openai.OpenAIError as e:
                raise ProviderError("failed", f"{where} failed: {self._said(e)}") from None
        raise AssertionError("unreachable")

    def refused(self, error: openai.BadRequestError) -> ProviderError:
        return ProviderError("failed", f"{self.name} refused the request: {self._said(error)}")

    def _said(self, error: Exception) -> str:
        return shown(getattr(error, "message", error), self._key)


class _Conversation:
    def __init__(self, server: OpenAICompat, system: str, question: str,
                 tools: Sequence[Tool[Any]], previous: Sequence[Exchange]) -> None:
        self._server = server
        self._thinking = server.settings.thinking
        self._has_passages = False
        self._tools = [{"type": "function", "function": {
            "name": t.name, "description": t.description, "parameters": t.schema}} for t in tools]
        self._messages: list[dict[str, Any]] = [
            {"role": "system", "content": system},
            *(message for one in previous for message in (
                {"role": "user", "content": one.question},
                {"role": "assistant", "content": one.answer})),
            {"role": "user", "content": question}]

    def _switch(self) -> dict[str, Any]:
        if self._thinking == "default":
            return {}
        # auto: off while the model picks tools, and on once it has passages to read.
        think = self._thinking == "on" or (self._thinking == "auto" and self._has_passages)
        if self._server.settings.thinking_param == "reasoning_effort":
            return {"reasoning_effort": "medium" if think else "low"}
        return {"extra_body": {"chat_template_kwargs": {"enable_thinking": think}}}

    def step(self) -> Turn:
        response = self._send()
        if not getattr(response, "choices", None):
            raise ProviderError("failed", f"{self._server.name} sent no answer")
        choice = response.choices[0]
        message = choice.message
        # As the server sent it, so that the ids of the calls fit. Without its thoughts, which
        # some servers refuse to get back.
        self._messages.append({"role": "assistant", **message.model_dump(
            include={"content", "tool_calls"}, exclude_none=True)} | (
                {} if message.tool_calls else {"content": message.content or ""}))
        usage = response.usage
        calls = tuple(
            ToolCall(call.id, call.function.name, call.function.arguments or "{}")
            for call in message.tool_calls or () if call.type == "function")
        return Turn(
            _without_thoughts(message.content or ""), calls,
            "calls" if calls else "cut" if choice.finish_reason == "length" else "end",
            (usage.prompt_tokens or 0) if usage else 0,
            (usage.completion_tokens or 0) if usage else 0, response.model or None)

    def _send(self) -> Any:
        while True:
            request = {"model": self._server.model, "messages": self._messages, **self._switch()}
            if self._tools:
                request["tools"] = self._tools
            try:
                return self._server.create(request)
            except openai.BadRequestError as e:
                said = str(e).lower()
                if self._thinking != "default" and any(word in said for word in _SWITCHES):
                    self._thinking = "default"
                elif self._messages[0]["role"] == "system" and any(
                        words in said for words in _NO_SYSTEM):
                    first = self._messages.pop(0)["content"]
                    self._messages[0] = {
                        "role": "user", "content": f"{first}\n\n{self._messages[0]['content']}"}
                else:
                    raise self._server.refused(e) from None

    def results(self, results: Sequence[ToolResult]) -> None:
        self._has_passages |= any(result.passages for result in results)
        self._messages += [{"role": "tool", "tool_call_id": r.call_id, "content": r.content}
                           for r in results]

    def say(self, text: str) -> None:
        self._messages.append({"role": "user", "content": text})


def _without_thoughts(text: str) -> str:
    """Some servers leave the reasoning in the text, now and then without its first tag."""
    text = _THOUGHTS.sub("", text)
    if "</think>" in text:
        text = text.split("</think>")[-1]
    return "" if text.lstrip().startswith("<think>") else text.strip()
