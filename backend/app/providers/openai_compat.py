from collections.abc import Sequence
from dataclasses import dataclass, field
from ipaddress import ip_address, ip_network
from math import isfinite

import httpx

from app.core.config import EMBEDDING_DIM, LLMSettings
from app.providers.base import BaseLLMProvider, ChatMessage, ProviderError


INTERNAL_NETWORKS = tuple(map(ip_network, (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "fc00::/7", "::1/128",
)))


@dataclass(frozen=True)
class Endpoint:
    url: httpx.URL
    internal: bool
    model: str
    api_key: str | None = field(repr=False)


def model_endpoint(base_url: str, model: str | None, api_key: str | None, approved: bool) -> Endpoint:
    try:
        url = httpx.URL(base_url)
        if url.scheme not in {"http", "https"} or not url.host or url.userinfo or url.query or url.fragment:
            raise ValueError
    except (ValueError, httpx.InvalidURL):
        raise ProviderError("模型地址必须是有效的 HTTP(S) API 基础地址") from None
    if url.host == "localhost":
        # Use a literal address so even loopback setup cannot depend on DNS.
        url = url.copy_with(host="127.0.0.1")
    try:
        address = ip_address(url.host)
        internal = any(address in network for network in INTERNAL_NETWORKS)
    except ValueError:
        internal = False
    if not internal and not approved:
        raise ProviderError("外部模型地址需要 EXTERNAL_LLM_APPROVED=true，内网请使用私网 IP")
    if not internal and url.scheme != "https":
        raise ProviderError("外部模型地址必须使用 HTTPS")
    return Endpoint(url, internal, model or "", api_key)


class OpenAICompatibleProvider(BaseLLMProvider):
    def __init__(self, settings: LLMSettings):
        self._chat = (
            model_endpoint(settings.base_url, settings.chat_model, settings.api_key, settings.external_approved)
            if settings.base_url else None
        )
        self._embedding = (
            model_endpoint(settings.embedding_base_url, settings.embedding_model,
                           settings.embedding_api_key, settings.external_approved)
            if settings.embedding_base_url else None
        )
        if self._chat is None and self._embedding is None:
            raise ProviderError("请配置 LLM_BASE_URL 或 EMBEDDING_BASE_URL")

    @staticmethod
    def _post(endpoint: Endpoint | None, path: str, body: dict, local_only: bool) -> dict:
        if endpoint is None or not endpoint.model:
            raise ProviderError("请配置此模型的 API 地址与模型名称")
        if local_only and not endpoint.internal:
            raise ProviderError("此输入仅允许使用内网模型")
        url = endpoint.url.copy_with(raw_path=endpoint.url.raw_path.rstrip(b"/") + path.encode("ascii"))
        headers = {"Authorization": f"Bearer {endpoint.api_key}"} if endpoint.api_key else {}
        try:
            with httpx.Client(trust_env=False, follow_redirects=False, timeout=120.0) as client:
                response = client.post(url, json={"model": endpoint.model, **body}, headers=headers)
                response.raise_for_status()
                return response.json()
        except (httpx.HTTPError, ValueError):
            raise ProviderError("模型 API 请求失败") from None

    def chat_completion(self, messages: Sequence[ChatMessage], *, local_only: bool = False) -> str:
        response = self._post(self._chat, "/chat/completions", {"messages": list(messages)}, local_only)
        try:
            content = response["choices"][0]["message"]["content"]
            if not isinstance(content, str) or not content.strip():
                raise ValueError
            return content
        except (KeyError, IndexError, TypeError, ValueError):
            raise ProviderError("聊天模型响应格式无效") from None

    def embed_texts(self, texts: Sequence[str], *, local_only: bool = False) -> list[list[float]]:
        if not texts:
            return []
        response = self._post(self._embedding, "/embeddings", {"input": list(texts)}, local_only)
        try:
            records = response["data"]
            vectors = {}
            for record in records:
                index, vector = record["index"], record["embedding"]
                if type(index) is not int or index in vectors or not isinstance(vector, list):
                    raise ValueError
                if len(vector) != EMBEDDING_DIM or any(
                    type(value) not in {int, float} or not isfinite(value) for value in vector
                ):
                    raise ValueError
                vectors[index] = [float(value) for value in vector]
            if vectors.keys() != set(range(len(texts))):
                raise ValueError
            return [vectors[index] for index in range(len(texts))]
        except (KeyError, TypeError, ValueError, OverflowError):
            raise ProviderError("Embedding 模型响应格式或维度无效") from None
