from app.core.config import LLMSettings, llm_settings
from app.providers.base import BaseLLMProvider, ProviderError
from app.providers.openai_compat import OpenAICompatibleProvider, model_endpoint
from app.providers.stub import StubLLMProvider


def create_llm_provider(settings: LLMSettings | None = None) -> BaseLLMProvider:
    settings = llm_settings() if settings is None else settings
    if settings.provider == "openai_compat":
        return OpenAICompatibleProvider(settings)
    if settings.provider == "stub":
        # Reject an unapproved external address even when the adapter is offline.
        for url in (settings.base_url, settings.embedding_base_url):
            if url:
                model_endpoint(url, None, None, settings.external_approved)
        return StubLLMProvider()
    raise ProviderError("LLM_PROVIDER 必须为 stub 或 openai_compat")
