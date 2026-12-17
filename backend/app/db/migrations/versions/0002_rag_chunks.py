"""Create the 1024-dimensional RAG chunk store."""

from alembic import op

revision = "0002_rag_chunks"
down_revision = "0001_m0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE public.rag_chunks (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            rag_doc_id UUID NOT NULL REFERENCES public.rag_documents(id) ON DELETE CASCADE,
            file_id UUID NOT NULL,
            version_id UUID NOT NULL,
            version_num INTEGER NOT NULL,
            filename VARCHAR(255) NOT NULL,
            page_number INTEGER,
            section_title VARCHAR(255),
            chunk_index INTEGER NOT NULL,
            content TEXT NOT NULL,
            embedding vector(1024) NOT NULL,
            is_active BOOLEAN NOT NULL DEFAULT FALSE,
            department_id VARCHAR(32) NOT NULL DEFAULT 'ie',
            CONSTRAINT uq_rag_chunks_doc_index UNIQUE (rag_doc_id, chunk_index)
        )
    """)
    op.execute("""
        CREATE INDEX idx_rag_chunks_active_vec ON public.rag_chunks
        USING hnsw (embedding vector_cosine_ops) WHERE is_active = TRUE
    """)
    op.execute("""
        CREATE INDEX idx_rag_chunks_active_trgm ON public.rag_chunks
        USING gin (content gin_trgm_ops) WHERE is_active = TRUE
    """)
    op.execute("REVOKE ALL ON public.rag_chunks FROM PUBLIC, ie_readonly")


def downgrade() -> None:
    op.drop_table("rag_chunks", schema="public")
