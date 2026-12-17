"""Poll for RAG work with short database transactions and a per-claim write fence."""

import asyncio
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from sqlalchemy import Text, cast, func, select, text, update
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import file_storage_dir
from app.db.models import AsyncJob, File, RagDocument
from app.db.session import session_factory
from app.modules.rag.extractor import DocumentError
from app.modules.rag.indexer import PreparedIndex, get_source, prepare_index, store_index
from app.providers.base import BaseLLMProvider
from app.providers.factory import create_llm_provider


logger = logging.getLogger(__name__)
TIMEOUT_MESSAGE = "索引任务执行超时"
TEMPORARY_FAILURE_MESSAGE = "索引处理暂不可用"
MISSING_VERSION_MESSAGE = "索引任务的文件版本不存在"
SCHEMA_READY = text("""
    SELECT to_regclass('public.async_jobs') IS NOT NULL
       AND to_regclass('public.rag_documents') IS NOT NULL
       AND to_regclass('public.rag_chunks') IS NOT NULL
""")


@dataclass(frozen=True)
class RagTarget:
    file_id: UUID
    version_id: UUID


@dataclass(frozen=True)
class Claim:
    job_id: UUID
    token: UUID
    target: RagTarget | None
    retry_count: int
    max_retries: int


@dataclass(frozen=True)
class IndexFailure:
    message: str
    retryable: bool = False


class ClaimLost(Exception):
    """The job was recovered, completed or removed by another transaction."""


def rag_target(job: AsyncJob) -> RagTarget | None:
    try:
        target = RagTarget(UUID(job.payload["file_id"]), UUID(job.payload["version_id"]))
    except (AttributeError, KeyError, TypeError, ValueError):
        return None
    return target if job.idempotency_key == f"RAG_INDEX:{target.version_id}" else None


def get_document(session: Session, target: RagTarget | None) -> RagDocument | None:
    if target is None:
        return None
    return session.scalar(select(RagDocument).where(
        RagDocument.file_id == target.file_id, RagDocument.version_id == target.version_id,
    ))


def recover_timed_out(session: Session) -> int:
    jobs = session.scalars(select(AsyncJob).where(
        AsyncJob.job_type == "RAG_INDEX",
        AsyncJob.status == "PROCESSING",
        AsyncJob.started_at <= func.now() - text("INTERVAL '10 minutes'"),
    ).order_by(AsyncJob.started_at, AsyncJob.id).limit(100).with_for_update(skip_locked=True)).all()
    for job in jobs:
        retry = job.retry_count < job.max_retries
        job.status = "PENDING" if retry else "FAILED"
        job.claim_token = None
        job.finished_at = None if retry else func.now()
        job.error_log = TIMEOUT_MESSAGE
        if retry:
            job.retry_count += 1
        document = get_document(session, rag_target(job))
        if document is not None and document.index_status == "PROCESSING":
            document.index_status = job.status
            document.error_message = TIMEOUT_MESSAGE if not retry else None
    return len(jobs)


def claim_next(session: Session) -> Claim | None:
    deleted_file = select(File.id).where(
        File.is_deleted.is_(True), cast(File.id, Text) == AsyncJob.payload["file_id"].astext,
    ).exists()
    job = session.scalar(select(AsyncJob).where(
        AsyncJob.job_type == "RAG_INDEX", AsyncJob.status == "PENDING", ~deleted_file,
    ).order_by(AsyncJob.created_at, AsyncJob.id).limit(1).with_for_update(skip_locked=True))
    if job is None:
        return None
    target = rag_target(job)
    job.status = "PROCESSING"
    job.claim_token = func.gen_random_uuid()
    job.started_at = func.now()
    job.finished_at = None
    job.error_log = None
    document = get_document(session, target)
    if document is not None:
        document.index_status = "PROCESSING"
        document.error_message = None
    session.flush()
    return Claim(job.id, job.claim_token, target, job.retry_count, job.max_retries)


def finish_claim(
    sessions: sessionmaker[Session], claim: Claim, result: PreparedIndex | IndexFailure,
) -> bool:
    try:
        with sessions.begin() as session:
            # Permanent purge takes the same file -> job lock order.
            target = claim.target
            file = session.get(File, target.file_id, with_for_update=True) if target else None
            if file is None and isinstance(result, PreparedIndex):
                result = IndexFailure(MISSING_VERSION_MESSAGE)
            defer = file is not None and file.is_deleted and file.current_version_id == target.version_id
            error = result.message if isinstance(result, IndexFailure) else None
            retry = (
                isinstance(result, IndexFailure) and result.retryable
                and claim.retry_count < claim.max_retries and not defer
            )
            status = "PENDING" if retry or defer else "FAILED" if error is not None else "DONE"
            won_fence = session.scalar(
                update(AsyncJob).where(
                    AsyncJob.id == claim.job_id, AsyncJob.claim_token == claim.token, AsyncJob.status == "PROCESSING",
                ).values(
                    status=status, claim_token=None,
                    retry_count=claim.retry_count + int(retry),
                    error_log=None if defer else error,
                    finished_at=None if status == "PENDING" else func.now(),
                ).returning(AsyncJob.id)
            )
            if won_fence is None:
                raise ClaimLost
            if document := get_document(session, claim.target):
                if isinstance(result, PreparedIndex) and file is not None and not defer:
                    store_index(session, file, document, result)
                else:
                    document.index_status = status
                    document.error_message = error if status == "FAILED" else None
    except ClaimLost:
        return False
    return True


def poll_once(
    sessions: sessionmaker[Session], root: Path, *, provider: BaseLLMProvider | None = None,
) -> bool:
    with sessions.begin() as session:
        if not session.scalar(SCHEMA_READY):
            return False
        recover_timed_out(session)
    with sessions.begin() as session:
        claim = claim_next(session)
    if claim is None:
        return False

    with sessions() as session:
        source = get_source(session, claim.target.file_id, claim.target.version_id) if claim.target else None
    if source is None:
        finish_claim(sessions, claim, IndexFailure(MISSING_VERSION_MESSAGE))
        return True

    result: PreparedIndex | IndexFailure
    try:
        result = prepare_index(source, root, provider if provider is not None else create_llm_provider())
    except DocumentError as exc:
        result = IndexFailure(str(exc))
    except Exception as exc:
        logger.warning("RAG preparation failed for job %s (%s)", claim.job_id, type(exc).__name__)
        result = IndexFailure(TEMPORARY_FAILURE_MESSAGE, retryable=True)
    finish_claim(sessions, claim, result)
    return True


def poll_configured_worker() -> bool:
    if "POSTGRES_PASSWORD" not in os.environ:
        return False
    return poll_once(session_factory(), file_storage_dir())


async def worker_loop(stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            if await asyncio.to_thread(poll_configured_worker):
                continue
        except Exception as exc:
            logger.warning("RAG worker poll failed (%s)", type(exc).__name__)
        try:
            await asyncio.wait_for(stop.wait(), timeout=2)
        except TimeoutError:
            pass
