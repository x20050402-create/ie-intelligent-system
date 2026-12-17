from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.auth import effective_permissions
from app.core.errors import ApiError
from app.db.models import User
from app.modules.rag.indexer import embed
from app.modules.rag.schemas import RagResult
from app.providers.base import BaseLLMProvider, ProviderError
from app.providers.factory import create_llm_provider


TOP_K = 6
CANDIDATES = 30
RRF_K = 60

# Keep both candidate lists and current-version warnings in one statement snapshot.
SEARCH = text("""
    WITH visible AS NOT MATERIALIZED (
        SELECT c.id, c.file_id, c.version_id, f.filename, c.version_num,
               c.page_number, c.section_title, c.content, c.embedding
        FROM public.rag_chunks c
        JOIN public.rag_documents d ON d.id = c.rag_doc_id
          AND d.file_id = c.file_id AND d.version_id = c.version_id
        JOIN public.files f ON f.id = c.file_id
        WHERE c.is_active = TRUE AND d.is_active = TRUE AND d.index_status = 'READY'
          AND f.is_deleted = FALSE AND f.department_id = :department
          AND c.department_id = :department
          AND EXISTS (
              SELECT 1 FROM public.rag_documents current_doc
              WHERE current_doc.file_id = f.id AND current_doc.version_id = f.current_version_id
          )
    ),
    vector_candidates AS (
        SELECT id, embedding <=> CAST(:embedding AS vector(1024)) AS distance
        FROM visible
        ORDER BY distance
        LIMIT :candidates
    ),
    keyword_candidates AS (
        SELECT id, word_similarity(CAST(:question AS text), content) AS similarity
        FROM visible
        WHERE content %> CAST(:question AS text)
        ORDER BY similarity DESC, id
        LIMIT :candidates
    ),
    ranks AS (
        SELECT id, rank() OVER (ORDER BY distance) AS candidate_rank FROM vector_candidates
        UNION ALL
        SELECT id, rank() OVER (ORDER BY similarity DESC) AS candidate_rank FROM keyword_candidates
    ),
    fused AS (
        SELECT id, sum(1.0 / (:rrf_k + candidate_rank)) AS score
        FROM ranks
        GROUP BY id
        ORDER BY score DESC, id
        LIMIT :top_k
    ),
    citations AS (
        SELECT v.file_id, v.version_id, v.filename, v.version_num, v.page_number,
               v.section_title, v.content AS snippet, f.score, v.id
        FROM fused f JOIN visible v ON v.id = f.id
    ),
    warnings AS (
        SELECT f.id AS file_id, f.current_version_id AS version_id, f.filename,
               f.current_version_num AS version_num, d.index_status
        FROM public.files f
        JOIN public.rag_documents d ON d.file_id = f.id AND d.version_id = f.current_version_id
        WHERE f.is_deleted = FALSE AND f.department_id = :department
          AND d.index_status IN ('PENDING', 'PROCESSING', 'FAILED')
    )
    SELECT COALESCE((
        SELECT jsonb_agg(to_jsonb(c) - 'score' - 'id' ORDER BY score DESC, id) FROM citations c
    ), '[]'::jsonb) AS rag_citations,
    COALESCE((
        SELECT jsonb_agg(to_jsonb(w) ORDER BY filename, file_id) FROM warnings w
    ), '[]'::jsonb) AS index_warnings
""")


def retrieve(
    session: Session, user: User, question: str, *, provider: BaseLLMProvider | None = None,
) -> RagResult:
    permissions = effective_permissions(session, user)
    if not (permissions["can_query_ai"] and permissions["can_view_file"]):
        raise ApiError(403, "PERMISSION_DENIED", "未获得所需操作权限")

    try:
        adapter = provider if provider is not None else create_llm_provider()
        vector, = embed(adapter, [question], local_only=True)
    except ProviderError as exc:
        raise ApiError(503, "RAG_EMBEDDING_UNAVAILABLE", "检索模型暂不可用") from exc

    row = session.execute(SEARCH, {
        "department": user.department_id,
        "question": question,
        "embedding": str(vector),
        "top_k": TOP_K,
        "candidates": CANDIDATES,
        "rrf_k": RRF_K,
    }).mappings().one()
    return RagResult.model_validate(row)
