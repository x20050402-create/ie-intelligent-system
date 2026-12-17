from collections.abc import Sequence
from dataclasses import dataclass
from math import hypot, isfinite
from pathlib import Path
from uuid import UUID

from sqlalchemy import func, insert, select, update
from sqlalchemy.orm import Session

from app.core.config import EMBEDDING_DIM
from app.db.models import File, FileVersion, RagChunk, RagDocument
from app.modules.files.blobs import blob_path
from app.modules.rag.chunker import split_passages
from app.modules.rag.extractor import DocumentError, Passage, extract_passages
from app.providers.base import BaseLLMProvider, ProviderError


EMBED_BATCH_SIZE = 32


@dataclass(frozen=True)
class IndexSource:
    file_id: UUID
    version_num: int
    storage_path: str
    extension: str


@dataclass(frozen=True)
class EmbeddedPassage:
    passage: Passage
    embedding: list[float]


@dataclass(frozen=True)
class PreparedIndex:
    version_num: int
    chunks: list[EmbeddedPassage]


def get_source(session: Session, file_id: UUID, version_id: UUID) -> IndexSource | None:
    row = session.execute(
        select(File.id, FileVersion.version_num, FileVersion.storage_path, File.extension)
        .join(FileVersion, FileVersion.file_id == File.id)
        .join(RagDocument, RagDocument.version_id == FileVersion.id)
        .where(File.id == file_id, FileVersion.id == version_id, RagDocument.file_id == file_id)
    ).one_or_none()
    return IndexSource(*row) if row is not None else None


def embed(provider: BaseLLMProvider, texts: Sequence[str], *, local_only: bool) -> list[list[float]]:
    vectors = provider.embed_texts(texts, local_only=local_only)
    if len(vectors) != len(texts):
        raise ProviderError("模型返回的向量数量不匹配")
    normalized = []
    for vector in vectors:
        if len(vector) != EMBEDDING_DIM or not all(isfinite(value) for value in vector):
            raise ProviderError("模型返回的向量无法用于 1024 维余弦检索")
        scale = max(map(abs, vector))
        if not scale:
            raise ProviderError("零向量无法用于余弦检索")
        # Normalize before float32 storage to avoid overflow or a zero norm after rounding.
        scaled = [value / scale for value in vector]
        norm = hypot(*scaled)
        normalized.append([value / norm for value in scaled])
    return normalized


def prepare_index(source: IndexSource, root: Path, provider: BaseLLMProvider) -> PreparedIndex:
    passages = list(split_passages(extract_passages(
        blob_path(root, source.file_id, source.storage_path), source.extension,
    )))
    if not passages:
        raise DocumentError("文档没有可提取的文本")
    prepared = []
    for offset in range(0, len(passages), EMBED_BATCH_SIZE):
        batch = passages[offset:offset + EMBED_BATCH_SIZE]
        vectors = embed(provider, [passage.text for passage in batch], local_only=True)
        prepared.extend(EmbeddedPassage(passage, vector) for passage, vector in zip(batch, vectors, strict=True))
    return PreparedIndex(source.version_num, prepared)


def store_index(session: Session, file: File, document: RagDocument, index: PreparedIndex) -> None:
    """Write only after the worker holds both the file lock and the job fence."""
    activate = document.version_id == file.current_version_id and not file.is_deleted
    if activate:
        session.execute(update(RagChunk).where(RagChunk.file_id == file.id, RagChunk.is_active.is_(True))
                        .values(is_active=False))
        session.execute(update(RagDocument).where(RagDocument.file_id == file.id, RagDocument.is_active.is_(True))
                        .values(is_active=False))
    session.execute(insert(RagChunk), [
        {
            "rag_doc_id": document.id,
            "file_id": file.id,
            "version_id": document.version_id,
            "version_num": index.version_num,
            "filename": file.filename,
            "page_number": chunk.passage.page_number,
            "section_title": chunk.passage.section_title,
            "chunk_index": number,
            "content": chunk.passage.text,
            "embedding": chunk.embedding,
            "is_active": activate,
            "department_id": file.department_id,
        }
        for number, chunk in enumerate(index.chunks)
    ])
    document.index_status = "READY"
    document.is_active = activate
    document.chunk_count = len(index.chunks)
    document.error_message = None
    document.indexed_at = func.now()
