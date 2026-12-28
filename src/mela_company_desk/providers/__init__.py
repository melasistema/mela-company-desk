"""The models: Claude, and any server with an OpenAI-compatible API."""

from __future__ import annotations

from ..config.base import Model
from ..config.env import references
from ..config.llm import AnthropicProvider, Llm
from .base import Provider, ProviderError


def provider(llm: Llm, name: str | None = None, model: str | None = None,
             thinking: str | None = None) -> Provider:
    """The provider called ``name`` in llm.yaml, or the default one. ``model`` and ``thinking``
    replace its settings for one question. Raises :class:`ProviderError`."""
    name = name or llm.default
    settings = llm.providers[name]
    if unset := _unset(settings):
        raise ProviderError("unset", f"llm.yaml: {name} needs {' and '.join(unset)}, which "
                                     "is not set")
    changes = {key: value for key, value in (("model", model), ("thinking", thinking)) if value}
    if isinstance(settings, AnthropicProvider):
        changes.pop("thinking", None)  # Claude decides for itself
        from .anthropic import Claude  # an SDK is only loaded where it is used

        return Claude(name, settings.model_copy(update=changes))
    from .openai_compat import OpenAICompat

    return OpenAICompat(name, settings.model_copy(update=changes))


def _unset(settings: Model) -> list[str]:
    texts = [value.get_secret_value() if hasattr(value, "get_secret_value") else value
             for _, value in settings]
    return [name for text in texts if isinstance(text, str) for name in references(text)]


__all__ = ["Provider", "ProviderError", "provider"]
