import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.core.config import file_storage_dir
from app.core.errors import register_error_handlers
from app.db.session import session_factory
from app.modules.ai_orchestrator.routes import router as ai_router
from app.modules.audit.routes import router as audit_router
from app.modules.auth.routes import router as auth_router
from app.modules.excel.routes import router as excel_router
from app.modules.files.routes import recycle_router, router as files_router
from app.modules.files.service import FileLocked
from app.modules.files.storage import gc_orphan_blobs
from app.modules.folders.routes import router as folders_router
from app.modules.jobs.worker import worker_loop
from app.modules.users.routes import router as users_router


logger = logging.getLogger(__name__)


def collect_orphan_blobs() -> None:
    root = file_storage_dir()
    if root.is_dir():
        with session_factory()() as session:
            schema_ready = session.scalar(text("""
                SELECT to_regclass('public.backup_records') IS NOT NULL
                   AND to_regclass('public.files') IS NOT NULL
                   AND to_regclass('public.file_versions') IS NOT NULL
            """))
            if not schema_ready:
                return
            gc_orphan_blobs(session, root=root)


async def orphan_gc_loop(stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            await asyncio.to_thread(collect_orphan_blobs)
        except Exception:
            logger.exception("Orphan file collection failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=24 * 60 * 60)
        except TimeoutError:
            pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    stop = asyncio.Event()
    gc_task = asyncio.create_task(orphan_gc_loop(stop))
    worker_task = asyncio.create_task(worker_loop(stop))
    try:
        yield
    finally:
        stop.set()
        await asyncio.gather(gc_task, worker_task)


app = FastAPI(title="IE 智能系统", lifespan=lifespan)
register_error_handlers(app)
app.include_router(auth_router, prefix="/api/v1")
app.include_router(users_router, prefix="/api/v1")
app.include_router(audit_router, prefix="/api/v1")
app.include_router(folders_router, prefix="/api/v1")
app.include_router(files_router, prefix="/api/v1")
app.include_router(recycle_router, prefix="/api/v1")
app.include_router(excel_router, prefix="/api/v1")
app.include_router(ai_router, prefix="/api/v1")


@app.exception_handler(FileLocked)
async def locked_error(request: Request, error: FileLocked) -> JSONResponse:
    return JSONResponse(
        status_code=423,
        content={"code": error.code, "message": error.detail, "detail": jsonable_encoder(error.lock_info)},
    )


@app.get("/api/v1/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
