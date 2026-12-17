#!/usr/bin/env python3
"""Enqueue missing or failed RAG indexing jobs for all active PDF/Word files.

Usage inside backend container:
    python3 /deploy/scripts/reindex_rag.py [--dry-run] [--include-failed]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from sqlalchemy import text

BACKEND_ROOT = Path("/app")
if BACKEND_ROOT.is_dir() and str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.db.session import session_factory  # noqa: E402


FIND_CANDIDATES = text("""
    SELECT f.id AS file_id, f.current_version_id AS version_id, f.filename, f.current_version_num AS version_num,
           rd.id AS rag_doc_id, rd.index_status, rd.is_active
    FROM public.files f
    LEFT JOIN public.rag_documents rd
      ON rd.file_id = f.id AND rd.version_id = f.current_version_id
    WHERE f.is_deleted = FALSE
      AND f.current_version_id IS NOT NULL
      AND f.extension IN ('pdf', 'docx', 'doc')
    ORDER BY f.filename, f.id
""")


def main() -> int:
    parser = argparse.ArgumentParser(description="批量补建未索引的 PDF/Word 文档 RAG 知识库")
    parser.add_argument("--dry-run", action="store_true", help="仅统计待补建文档，不写入数据库")
    parser.add_argument(
        "--include-failed",
        action="store_true",
        help="同时重跑此前索引状态为 FAILED 的文档",
    )
    args = parser.parse_args()

    with session_factory()() as session:
        rows = session.execute(FIND_CANDIDATES).mappings().all()
        targets = []
        for row in rows:
            status = row["index_status"]
            if status == "READY" and row["is_active"]:
                continue
            if status in ("PENDING", "PROCESSING"):
                continue
            if status == "FAILED" and not args.include_failed:
                continue
            targets.append(row)

        if not targets:
            print("所有有效 PDF/Word 文档的最新版本均已就绪或正在索引，无需补建。")
            return 0

        print(f"扫描到 {len(targets)} 份待补建索引文档：")
        for row in targets:
            state = row["index_status"] or "未建索引"
            print(f"  - {row['filename']} (V{row['version_num']}) [当前状态: {state}]")

        if args.dry_run:
            print("[dry-run] 未写入任何任务。")
            return 0

        for row in targets:
            params = {
                "file_id": row["file_id"],
                "version_id": row["version_id"],
                "job_key": f"RAG_INDEX:{row['version_id']}",
            }
            if row["rag_doc_id"] is None:
                session.execute(text("""
                    INSERT INTO public.rag_documents (file_id, version_id, index_status)
                    VALUES (:file_id, :version_id, 'PENDING')
                """), params)
            else:
                session.execute(text("""
                    UPDATE public.rag_documents
                    SET index_status = 'PENDING', error_message = NULL
                    WHERE id = :rag_doc_id
                """), {"rag_doc_id": row["rag_doc_id"]})

            updated = session.execute(text("""
                UPDATE public.async_jobs
                SET status = 'PENDING', retry_count = 0, claim_token = NULL, started_at = NULL, finished_at = NULL
                WHERE job_type = 'RAG_INDEX' AND idempotency_key = :job_key
            """), params).rowcount
            if not updated:
                session.execute(text("""
                    INSERT INTO public.async_jobs (job_type, idempotency_key, payload)
                    VALUES ('RAG_INDEX', :job_key,
                        jsonb_build_object('file_id', CAST(:file_id AS text), 'version_id', CAST(:version_id AS text)))
                """), params)

        session.commit()
        print(f"已成功入队 {len(targets)} 个 RAG_INDEX 后台任务，Worker 将自动执行 OCR/切片/向量化。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
