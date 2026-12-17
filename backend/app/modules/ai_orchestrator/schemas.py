from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, StringConstraints

from app.modules.ai_orchestrator.router import Mode, Route
from app.modules.rag.schemas import RagCitation
from app.modules.sql_qa.schemas import SQLSource


class AIQuery(BaseModel):
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    mode: Mode


class IndexWarning(BaseModel):
    file_id: UUID
    version_id: UUID
    filename: str
    version_num: int
    index_status: Literal["FAILED_MANUAL", "PENDING", "PROCESSING", "FAILED"]


class AIResponse(BaseModel):
    answer: str
    route_used: Route
    sql_executed: str | None
    sql_rows: list[dict[str, Any]]
    sql_sources: list[SQLSource]
    rag_citations: list[RagCitation]
    index_warnings: list[IndexWarning]
