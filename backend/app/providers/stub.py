from collections.abc import Sequence

from app.core.config import EMBEDDING_DIM
from app.providers.base import BaseLLMProvider, ChatMessage


class StubLLMProvider(BaseLLMProvider):
    def __init__(self, chat_response: str = "无法查询"):
        self.chat_response = chat_response

    def chat_completion(self, messages: Sequence[ChatMessage], *, local_only: bool = False) -> str:
        return self.chat_response

    def embed_texts(self, texts: Sequence[str], *, local_only: bool = False) -> list[list[float]]:
        return [[1.0] + [0.0] * (EMBEDDING_DIM - 1) for _ in texts]
