from abc import ABC, abstractmethod
from collections.abc import Sequence
from typing import Literal, TypedDict


class ChatMessage(TypedDict):
    role: Literal["system", "user", "assistant"]
    content: str


class ProviderError(RuntimeError):
    """A model is misconfigured, unavailable or returned an invalid response."""


class BaseLLMProvider(ABC):
    @abstractmethod
    def chat_completion(self, messages: Sequence[ChatMessage], *, local_only: bool = False) -> str:
        """Return completion text. Set local_only for samples and any derived content."""

    @abstractmethod
    def embed_texts(self, texts: Sequence[str], *, local_only: bool = False) -> list[list[float]]:
        """Return vectors in input order. Set local_only for samples and any derived content."""
