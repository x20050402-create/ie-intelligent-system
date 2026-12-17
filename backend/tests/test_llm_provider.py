import unittest
from dataclasses import replace
from unittest.mock import patch

import httpx

from app.core.config import EMBEDDING_DIM, LLMSettings
from app.providers.base import ProviderError
from app.providers.factory import create_llm_provider
from app.providers.stub import StubLLMProvider


MESSAGES = [{"role": "user", "content": "合成查询问题"}]
LOCAL = LLMSettings("openai_compat", "http://127.0.0.1:11434/v1", "chat-test", None,
                    "http://192.168.1.10:8080/v1", "embed-test", None)


class LLMProviderTest(unittest.TestCase):
    def test_offline_provider(self):
        provider = create_llm_provider(LLMSettings("stub", None, None, None, None, None, None))
        self.assertIsInstance(provider, StubLLMProvider)
        self.assertEqual(provider.chat_completion(MESSAGES), "无法查询")
        self.assertEqual(len(provider.embed_texts(["合成向量"])[0]), EMBEDDING_DIM)

    def test_unapproved_endpoints_rejected_before_any_network_call(self):
        with patch("app.providers.openai_compat.httpx.Client") as client:
            for address in ("https://example.com/v1", "https://8.8.8.8/v1", "https://[2001:4860::1]/v1"):
                for setting in ("base_url", "embedding_base_url"):
                    with self.subTest(address=address, setting=setting), self.assertRaisesRegex(
                        ProviderError, "EXTERNAL_LLM_APPROVED",
                    ):
                        create_llm_provider(replace(LOCAL, **{setting: address}))
            with self.assertRaises(ProviderError):
                create_llm_provider(replace(LOCAL, base_url="https://example.com/v1", provider="stub"))
            client.assert_not_called()

    def test_local_protocol_and_embedding_order(self):
        requests = []

        def handle(request):
            requests.append(request)
            if request.url.path == "/v1/chat/completions":
                return httpx.Response(200, json={"choices": [{"message": {"content": "响应"}}]})
            self.assertEqual(request.url.path, "/v1/embeddings")
            return httpx.Response(200, json={"data": [
                {"index": 1, "embedding": [2] * EMBEDDING_DIM},
                {"index": 0, "embedding": [1] * EMBEDDING_DIM},
            ]})

        provider = create_llm_provider(LOCAL)
        client = httpx.Client(transport=httpx.MockTransport(handle))
        with patch("app.providers.openai_compat.httpx.Client", side_effect=[
            client, httpx.Client(transport=httpx.MockTransport(handle)),
        ]) as factory:
            self.assertEqual(provider.chat_completion(MESSAGES), "响应")
            self.assertEqual([v[0] for v in provider.embed_texts(["甲", "乙"])], [1.0, 2.0])
            for call in factory.call_args_list:
                self.assertFalse(call.kwargs["trust_env"])
                self.assertFalse(call.kwargs["follow_redirects"])
        self.assertEqual([request.url.host for request in requests], ["127.0.0.1", "192.168.1.10"])

    def test_approved_external_still_blocks_local_only_chat_and_embedding(self):
        provider = create_llm_provider(replace(
            LOCAL, base_url="https://example.com/v1", embedding_base_url="https://example.com/v1",
            external_approved=True, api_key="synthetic",
        ))
        with patch("app.providers.openai_compat.httpx.Client") as client:
            for method, payload in ((provider.chat_completion, MESSAGES), (provider.embed_texts, ["合成片段"])):
                with self.assertRaisesRegex(ProviderError, "仅允许使用内网"):
                    method(payload, local_only=True)
            client.assert_not_called()

        def handle(request):
            self.assertEqual(request.url.host, "example.com")
            self.assertEqual(request.headers["Authorization"], "Bearer synthetic")
            return httpx.Response(200, json={"choices": [{"message": {"content": "合成响应"}}]})

        client = httpx.Client(transport=httpx.MockTransport(handle))
        with patch("app.providers.openai_compat.httpx.Client", return_value=client):
            self.assertEqual(provider.chat_completion(MESSAGES, local_only=False), "合成响应")

    def test_redirect_and_wrong_embedding_dimension_fail(self):
        provider = create_llm_provider(LOCAL)
        count = []

        def handle(request):
            count.append(request.url)
            if request.url.path.endswith("/embeddings"):
                return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.1]}]})
            return httpx.Response(307, headers={"Location": "https://example.com/v1/chat/completions"})

        first = httpx.Client(transport=httpx.MockTransport(handle))
        second = httpx.Client(transport=httpx.MockTransport(handle))
        with patch("app.providers.openai_compat.httpx.Client", side_effect=[first, second]):
            with self.assertRaises(ProviderError):
                provider.chat_completion(MESSAGES)
            with self.assertRaisesRegex(ProviderError, "维度"):
                provider.embed_texts(["合成片段"])
        self.assertEqual(len(count), 2)
