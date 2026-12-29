"""``llm.yaml``: models and limits. Without the file there is no model, and only `ask` needs one."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BeforeValidator, Discriminator, Field, Tag, WithJsonSchema

from .base import Model, Name, Secret, Text, Url, one_of, tag_by


def _on_off(value: Any) -> Any:
    # YAML reads a plain `on` and `off` as true and false.
    return {True: "on", False: "off"}[value] if isinstance(value, bool) else value


Thinking = Annotated[
    Literal["default", "off", "on", "auto"],
    BeforeValidator(_on_off),
    WithJsonSchema({"enum": ["default", "off", "on", "auto", True, False]}),
]


class OpenAICompatProvider(Model):
    kind: Literal["openai_compat"]
    base_url: Url
    api_key: Secret | None = None
    model: Text
    #: default: the server decides. auto: off while the model picks tools, on once it has
    #: searched the documents and has passages to read.
    thinking: Thinking = "default"
    #: How the switch is sent: a chat template argument, or low/medium reasoning effort.
    thinking_param: Literal["template", "reasoning_effort"] = "template"
    #: Seconds for one model step, not for the whole question.
    timeout: float = Field(180, gt=0)
    max_retries: int = Field(2, ge=0, le=10)


class AnthropicProvider(Model):
    kind: Literal["anthropic"]
    api_key: Secret
    model: Text
    effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    max_tokens: int = Field(16000, ge=1)
    timeout: float = Field(180, gt=0)


type Provider = Annotated[
    Annotated[OpenAICompatProvider, Tag("<openai_compat>")]
    | Annotated[AnthropicProvider, Tag("<anthropic>")],
    Discriminator(tag_by("kind")),
    one_of("kind", ("openai_compat", "anthropic")),
]


class Embeddings(Model):
    base_url: Url
    api_key: Secret | None = None
    model: Text
    dim: int = Field(ge=1)
    #: Some models want these, e.g. "query: " and "passage: ".
    query_prefix: str = ""
    document_prefix: str = ""


class Limits(Model):
    max_agent_steps: int = Field(8, ge=1, le=50)
    max_tool_rows: int = Field(200, ge=1, le=1000)
    #: Questions that the API lets a model work on at once. The next one is refused.
    max_concurrent_chats: int = Field(2, ge=1, le=10)


class Llm(Model):
    default: Name
    providers: Annotated[dict[Name, Provider], Field(min_length=1)]
    embeddings: Embeddings | None = None
    limits: Limits = Field(default_factory=Limits)
