"""Embeddings from any server with an OpenAI-compatible /v1/embeddings: oMLX, Ollama, llama.cpp,
vLLM, or a hosted one."""

from __future__ import annotations

import hashlib
import math
from collections.abc import Sequence
from typing import Any, Protocol

import openai

from ..config.env import references
from ..config.llm import Embeddings

BATCH = 32


class EmbedError(Exception):
    """The server cannot be used now. The message never holds the key or a text."""


class Refused(Exception):
    """The server works, and does not take one of these texts."""


class Embedder(Protocol):
    #: What a vector was made with. Vectors of two models cannot be compared.
    label: str

    def documents(self, texts: Sequence[str]) -> list[str]: ...
    def question(self, text: str) -> str: ...


class Server:
    """Vectors are given as text, as pgvector reads them, and have the length 1."""

    def __init__(self, settings: Embeddings) -> None:
        self._settings = settings
        key = settings.api_key.get_secret_value() if settings.api_key else ""
        self._unset = references(key)
        self._client = openai.OpenAI(base_url=settings.base_url, api_key=key or "none",
                                     timeout=120, max_retries=2)
        prefix = hashlib.sha256(settings.document_prefix.encode()).hexdigest()[:8]
        self.label = f"{settings.model}/{settings.dim}" + (
            f"/{prefix}" if settings.document_prefix else "")

    def documents(self, texts: Sequence[str]) -> list[str]:
        return self._ask([self._settings.document_prefix + text for text in texts], self._client)

    def question(self, text: str) -> str:
        # Somebody is waiting, and there is also the search by words.
        client = self._client.with_options(timeout=15, max_retries=0)
        return self._ask([self._settings.query_prefix + text], client)[0]

    def missing(self) -> str | None:
        """Why it cannot be used, or None. For `config check`."""
        try:
            self.question("test")
        except (EmbedError, Refused) as e:
            return str(e)
        return None

    def _ask(self, texts: Sequence[str], client: openai.OpenAI) -> list[str]:
        model, dim = self._settings.model, self._settings.dim
        where = f"the embedding model {model} ({self._settings.base_url})"
        if self._unset:
            raise EmbedError(f"{self._unset[0]} is not set, which {where} needs")
        try:
            answer: Any = client.embeddings.create(
                model=model, input=list(texts), encoding_format="float")
            vectors = [item.embedding for item in sorted(answer.data, key=lambda d: d.index)]
        except (openai.AuthenticationError, openai.PermissionDeniedError):
            raise EmbedError(f"{where} refused the key") from None
        except (openai.BadRequestError, openai.UnprocessableEntityError):
            raise Refused(f"{where} refused the request") from None
        except openai.APITimeoutError:
            raise EmbedError(f"{where} did not answer in time") from None
        except openai.APIConnectionError:
            raise EmbedError(f"{where} cannot be reached") from None
        except openai.APIStatusError as e:
            raise EmbedError(f"{where} failed with status {e.status_code}") from None
        except (openai.OpenAIError, AttributeError, TypeError, ValueError):
            raise EmbedError(f"{where} gave no usable answer") from None
        if len(vectors) != len(texts):
            raise EmbedError(f"{where} gave {len(vectors)} embeddings for {len(texts)} texts")
        if wrong := next((len(v) for v in vectors if len(v) != dim), None):
            raise EmbedError(f"{where} has {wrong} dimensions; set `embeddings.dim` in llm.yaml "
                             "to that")
        return [as_vector(vector) for vector in vectors]


def as_vector(values: Sequence[float]) -> str:
    length = math.sqrt(sum(value * value for value in values)) or 1.0
    return "[" + ",".join(f"{value / length:.6g}" for value in values) + "]"
