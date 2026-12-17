from typing import Annotated

from fastapi import APIRouter, Depends, Request

from app.core.auth import require_permissions
from app.db.models import User
from app.db.session import Database
from app.modules.ai_orchestrator.schemas import AIQuery, AIResponse
from app.modules.ai_orchestrator.service import query_evidence


router = APIRouter(prefix="/ai", tags=["ai"])
AIUser = Annotated[User, Depends(require_permissions("can_query_ai", "can_view_file"))]


@router.post("/query")
def query_ai(query: AIQuery, request: Request, session: Database, user: AIUser) -> AIResponse:
    result = query_evidence(session, user, query, ip_address=request.client.host if request.client else None)
    session.commit()
    return result
