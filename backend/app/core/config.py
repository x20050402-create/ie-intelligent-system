import os
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import URL


def _postgres_url(username: str, password: str) -> URL:
    return URL.create(
        "postgresql+psycopg",
        username=username,
        password=password,
        host=os.getenv("POSTGRES_HOST", "localhost"),
        port=int(os.getenv("POSTGRES_PORT", "5432")),
        database=os.getenv("POSTGRES_DB", "ie_system"),
    )


def database_url() -> URL:
    return _postgres_url(os.getenv("POSTGRES_USER", "ie_app"), os.environ["POSTGRES_PASSWORD"])


def jwt_secret() -> str:
    secret = os.getenv("JWT_SECRET", "")
    if len(secret.encode("utf-8")) < 32:
        raise RuntimeError("JWT_SECRET must contain at least 32 UTF-8 bytes")
    return secret


def file_storage_dir() -> Path:
    return Path(os.getenv("FILE_STORAGE_DIR", "/data/ie-files")).resolve()


def backup_storage_dir() -> Path:
    return Path(os.getenv("BACKUP_STORAGE_DIR", "/data/ie-backups")).resolve()


class ReadonlyDatabaseConfigurationError(RuntimeError):
    pass


def readonly_database_url() -> URL:
    password = os.getenv("POSTGRES_READONLY_PASSWORD")
    if not password:
        raise ReadonlyDatabaseConfigurationError("POSTGRES_READONLY_PASSWORD must be configured for SQL queries")
    return _postgres_url("ie_readonly", password)


EMBEDDING_DIM = 1024


def rag_auto_index() -> bool:
    return os.getenv("RAG_AUTO_INDEX", "true").strip().lower() not in {"false", "0", "no", "off"}


@dataclass(frozen=True)
class LLMSettings:
    provider: str
    base_url: str | None
    chat_model: str | None
    api_key: str | None = field(repr=False)
    embedding_base_url: str | None
    embedding_model: str | None
    embedding_api_key: str | None = field(repr=False)
    external_approved: bool = False


def llm_settings() -> LLMSettings:
    base_url = os.getenv("LLM_BASE_URL")
    embedding_base_url = os.getenv("EMBEDDING_BASE_URL", base_url)
    embedding_api_key = os.getenv("EMBEDDING_API_KEY")
    if embedding_api_key is None and embedding_base_url == base_url:
        embedding_api_key = os.getenv("LLM_API_KEY")
    return LLMSettings(
        provider=os.getenv("LLM_PROVIDER", "stub"),
        base_url=base_url,
        chat_model=os.getenv("LLM_CHAT_MODEL"),
        api_key=os.getenv("LLM_API_KEY"),
        embedding_base_url=embedding_base_url,
        embedding_model=os.getenv("EMBEDDING_MODEL"),
        embedding_api_key=embedding_api_key,
        external_approved=os.getenv("EXTERNAL_LLM_APPROVED") == "true",
    )
