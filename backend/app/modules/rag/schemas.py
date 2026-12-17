from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints


class RagQuery(BaseModel):
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    mode: Literal["RAG"]


class RagCitation(BaseModel):
    file_id: UUID
    version_id: UUID
    filename: str
    version_num: int
    page_number: int | None
    section_title: str | None
    snippet: str


class RagIndexWarning(BaseModel):
    file_id: UUID
    version_id: UUID
    filename: str
    version_num: int
    index_status: Literal["PENDING", "PROCESSING", "FAILED"]


class RagResult(BaseModel):
    rag_citations: list[RagCitation]
    index_warnings: list[RagIndexWarning]


class RagResponse(RagResult):
    answer: str
    route_used: Literal["RAG"] = "RAG"
    sql_executed: None = None
    sql_rows: list[dict] = Field(default_factory=list)
    sql_sources: list[dict] = Field(default_factory=list)
