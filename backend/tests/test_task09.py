"""Run with IE_TEST_POSTGRES=1 against a disposable PostgreSQL 16 + pgvector instance."""

import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from time import monotonic, sleep
from unittest.mock import patch
from uuid import UUID

from alembic import command
from alembic.config import Config
from sqlalchemy import func, select, text, update

from app.core.security import token_identity
from app.db.models import AsyncJob, File, RagChunk, RagDocument, UserPermissions
from app.modules.jobs.worker import IndexFailure, claim_next, finish_claim, poll_once, recover_timed_out
from app.modules.rag.indexer import get_source, prepare_index, store_index
from app.providers.stub import StubLLMProvider
from test_rag_extractor import pdf_bytes, word_bytes
from test_task03 import BACKEND, FilePostgresTestCase


@unittest.skipUnless(os.getenv("IE_TEST_POSTGRES") == "1", "requires disposable PG16 + pgvector")
class Task09PostgresTest(FilePostgresTestCase):
    def setUp(self):
        self.background = self.enterContext(patch(
            "app.modules.jobs.worker.poll_configured_worker", return_value=False,
        ))
        self.enterContext(patch.dict(os.environ, {"LLM_PROVIDER": "stub"}))
        for name in ("LLM_BASE_URL", "EMBEDDING_BASE_URL"):
            os.environ.pop(name, None)
        super().setUp()
        with self.sessions() as session:
            self.assertEqual(session.connection().dialect.server_version_info[0], 16)
        self.provider = StubLLMProvider()

    def upload_document(self, filename, data):
        return self.check_status(self.upload(filename, data), 201)

    def publish_document(self, file, content):
        path = "/files/" + file["id"]
        self.check_status(self.api("POST", path + "/checkout"), 200)
        return self.check_status(self.publish(path, content), 201)

    def query(self, question, actor=None):
        return self.api("POST", "/ai/query", actor, json={"question": question, "mode": "RAG"})

    def result(self, question):
        return self.check_status(self.query(question), 200)

    def poll(self):
        return poll_once(self.sessions, self.root, provider=self.provider)

    def claim(self):
        with self.sessions.begin() as session:
            return claim_next(session)

    def prepare(self, claim):
        with self.sessions() as session:
            source = get_source(session, claim.target.file_id, claim.target.version_id)
        return prepare_index(source, self.root, self.provider)

    def job(self, version_id):
        with self.sessions() as session:
            return session.scalar(select(AsyncJob).where(AsyncJob.idempotency_key == f"RAG_INDEX:{version_id}"))

    def expire(self, *claims):
        with self.sessions.begin() as session:
            session.execute(update(AsyncJob).where(AsyncJob.id.in_([claim.job_id for claim in claims]))
                            .values(started_at=func.now() - text("INTERVAL '11 minutes'")))

    def test_migrate_m0_with_pending_version_then_index(self):
        config = Config(str(BACKEND / "alembic.ini"))
        config.set_main_option("script_location", str(BACKEND / "app" / "db" / "migrations"))
        command.downgrade(config, "0001_m0")
        file = self.upload_document("guide.pdf", pdf_bytes("Lockstitch"))
        self.assertFalse(self.poll())
        self.assertEqual(self.job(file["current_version_id"]).status, "PENDING")
        command.upgrade(config, "head")
        with self.sessions() as session:
            self.assertEqual(session.scalar(text("""
                SELECT format_type(atttypid, atttypmod)
                FROM pg_attribute WHERE attrelid = 'public.rag_chunks'::regclass AND attname = 'embedding'
            """)), "vector(1024)")
            definitions = dict(session.execute(text("""
                SELECT indexname, indexdef FROM pg_indexes
                WHERE schemaname = 'public' AND tablename = 'rag_chunks'
            """)).tuples().all())
            for name, operator in (
                ("idx_rag_chunks_active_vec", "USING hnsw (embedding vector_cosine_ops)"),
                ("idx_rag_chunks_active_trgm", "USING gin (content gin_trgm_ops)"),
            ):
                self.assertIn(operator, definitions[name])
                self.assertIn("WHERE (is_active = true)", definitions[name])
            self.assertFalse(session.scalar(text(
                "SELECT has_table_privilege('ie_readonly', 'public.rag_chunks', 'SELECT')",
            )))
        self.assertTrue(self.poll())
        self.assertEqual(self.result("Lockstitch")["rag_citations"][0]["page_number"], 1)

    def test_pdf_word_lexical_rank_and_citations_with_offline_vectors(self):
        pdf = self.upload_document("guide.pdf", pdf_bytes("Blank setup", "Rotaryfeed alignment"))
        word = self.upload_document("procedure.docx", word_bytes("质检", "Threadtension adjustment"))
        while self.poll():
            pass

        expected = (
            ("Rotaryfeed", pdf, 2, None),
            ("Threadtension", word, None, "质检 / Procedure"),
        )
        for question, file, page, section in expected:
            with self.subTest(question=question):
                response = self.result(question)
                citation = response["rag_citations"][0]
                self.assertEqual(
                    (citation["file_id"], citation["version_id"], citation["filename"], citation["version_num"],
                     citation["page_number"], citation["section_title"]),
                    (file["id"], file["current_version_id"], file["filename"], 1, page, section),
                )
                self.assertIn(question, citation["snippet"])
                self.assertEqual(response["index_warnings"], [])

        with self.sessions() as session:
            self.assertEqual(session.scalars(select(RagChunk.embedding)).first(), [1.0] + [0.0] * 1023)

    def test_vector_rank_contributes_without_a_keyword_match(self):
        class DirectionalStub(StubLLMProvider):
            def embed_texts(self, texts, *, local_only=False):
                vectors = [[0.0] * 1024 for _ in texts]
                for content, vector in zip(texts, vectors, strict=True):
                    match = content == "opaque query" or "assembly" in content
                    vector[0 if match else 1] = 1.0
                return vectors

        self.provider = DirectionalStub()
        self.upload_document("decoy.pdf", pdf_bytes("Ruler calibration"))
        expected = self.upload_document("target.pdf", pdf_bytes("Frame assembly"))
        self.assertTrue(self.poll())
        self.assertTrue(self.poll())
        with patch("app.modules.rag.retriever.create_llm_provider", return_value=self.provider):
            result = self.result("opaque query")
        self.assertEqual(result["rag_citations"][0]["version_id"], expected["current_version_id"])

    def test_both_permissions_and_department_gate(self):
        self.upload_document("guide.pdf", pdf_bytes("Rotaryfeed alignment"))
        self.assertTrue(self.poll())
        self.check_status(self.client.post("/api/v1/ai/query", json={"mode": "RAG", "question": "Rotaryfeed"}), 401)
        member = self.account()
        self.check_status(self.query("Rotaryfeed", member), 200)
        member_id, _ = token_identity(member["Authorization"].split()[1], "access")
        for key in ("can_query_ai", "can_view_file"):
            with self.subTest(key=key):
                with self.sessions.begin() as session:
                    setattr(session.get(UserPermissions, member_id), key, False)
                with patch("app.modules.rag.retriever.create_llm_provider") as provider:
                    self.check_status(self.query("Rotaryfeed", member), 403)
                    provider.assert_not_called()
                with self.sessions.begin() as session:
                    setattr(session.get(UserPermissions, member_id), key, True)
        with self.sessions.begin() as session:
            session.execute(update(File).values(department_id="other"))
        self.assertEqual(self.result("Rotaryfeed")["rag_citations"], [])

    def test_switch_rollback_failed_new_version_delete_and_restore(self):
        file = self.upload_document("guide.pdf", pdf_bytes("Revision alpha"))
        old_id = file["current_version_id"]
        self.assertTrue(self.poll())
        bad = self.publish_document(file, b"broken synthetic data")
        self.assertTrue(self.poll())
        response = self.result("Revision")
        self.assertEqual(response["rag_citations"][0]["version_id"], old_id)
        self.assertEqual(response["index_warnings"][0]["index_status"], "FAILED")
        self.assertEqual(response["index_warnings"][0]["version_id"], bad["id"])

        new = self.publish_document(file, pdf_bytes("Revision bravo"))
        pending = self.result("Revision")
        self.assertEqual(pending["rag_citations"][0]["version_id"], old_id)
        self.assertEqual(pending["index_warnings"][0]["index_status"], "PENDING")
        claim = self.claim()
        prepared = self.prepare(claim)

        def fail_during_switch(*args):
            store_index(*args)
            concurrent_read = self.result("Revision")
            self.assertEqual(concurrent_read["rag_citations"][0]["version_id"], old_id)
            self.assertEqual(concurrent_read["index_warnings"][0]["index_status"], "PROCESSING")
            raise RuntimeError("simulated write error before commit")

        with patch("app.modules.jobs.worker.store_index", side_effect=fail_during_switch):
            with self.assertRaisesRegex(RuntimeError, "simulated write error"):
                finish_claim(self.sessions, claim, prepared)
        self.assertEqual(self.job(new["id"]).status, "PROCESSING")
        self.assertEqual(self.result("Revision")["rag_citations"][0]["version_id"], old_id)
        self.assertTrue(finish_claim(self.sessions, claim, prepared))
        response = self.result("Revision")
        self.assertEqual([citation["version_id"] for citation in response["rag_citations"]], [new["id"]])
        self.assertEqual(response["index_warnings"], [])

        next_version = self.publish_document(file, pdf_bytes("Revision charlie"))
        claim = self.claim()
        prepared = self.prepare(claim)
        self.check_status(self.api("DELETE", "/files/" + file["id"]), 204)
        self.assertTrue(finish_claim(self.sessions, claim, prepared))
        self.assertEqual(self.job(next_version["id"]).status, "PENDING")
        self.assertFalse(self.poll())
        hidden = self.result("Revision")
        self.assertEqual((hidden["rag_citations"], hidden["index_warnings"]), ([], []))
        self.check_status(self.api("POST", f"/recycle-bin/{file['id']}/restore"), 200)
        self.assertTrue(self.poll())
        self.assertEqual(self.result("Revision")["rag_citations"][0]["version_id"], next_version["id"])

        restored = self.check_status(self.api("POST", f"/files/{file['id']}/versions/{old_id}/restore"), 201)
        self.assertTrue(self.poll())
        citation = self.result("Revision")["rag_citations"][0]
        self.assertEqual((citation["version_id"], citation["snippet"]), (restored["id"], "Revision alpha"))

    def test_concurrent_claim_and_timeout_reclaim_fences_stale_writer(self):
        file = self.upload_document("guide.pdf", pdf_bytes("Rotaryfeed alignment"))
        version_id = file["current_version_id"]
        barrier = Barrier(2, timeout=10)

        def contender():
            with self.sessions.begin() as session:
                claim = claim_next(session)
                barrier.wait()
                return claim

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(contender) for _ in range(2)]
            claims = [future.result() for future in futures]
        self.assertEqual(sum(claim is not None for claim in claims), 1)
        first = next(claim for claim in claims if claim is not None)
        prepared = self.prepare(first)
        self.expire(first)
        with self.sessions.begin() as session:
            self.assertEqual(recover_timed_out(session), 1)
        second = self.claim()
        self.assertEqual(second.job_id, first.job_id)
        self.assertNotEqual(second.token, first.token)
        self.assertEqual(second.retry_count, 1)
        self.assertFalse(finish_claim(self.sessions, first, prepared))
        self.assertFalse(finish_claim(self.sessions, first, IndexFailure("stale failure")))
        self.assertTrue(finish_claim(self.sessions, second, prepared))
        self.assertFalse(finish_claim(self.sessions, first, prepared))
        self.assertEqual(self.job(version_id).status, "DONE")
        with self.sessions() as session:
            self.assertEqual(session.scalar(select(func.count()).select_from(RagChunk)), 1)

    def test_late_old_version_finishes_inactive_after_new_version(self):
        file = self.upload_document("guide.pdf", pdf_bytes("Revision alpha"))
        old_claim = self.claim()
        old_index = self.prepare(old_claim)
        new = self.publish_document(file, pdf_bytes("Revision bravo"))
        self.assertTrue(self.poll())
        self.assertTrue(finish_claim(self.sessions, old_claim, old_index))
        with self.sessions() as session:
            active = session.scalars(select(RagDocument.version_id).where(RagDocument.is_active)).all()
            self.assertEqual(active, [UUID(new["id"])])
        self.assertEqual(
            [citation["version_id"] for citation in self.result("Revision")["rag_citations"]],
            [new["id"]],
        )

    def test_timeout_retry_budget_and_other_job_types(self):
        file = self.upload_document("guide.pdf", pdf_bytes("Rotaryfeed alignment"))
        with self.sessions.begin() as session:
            session.add(AsyncJob(job_type="BACKUP", idempotency_key="BACKUP:synthetic", payload={}))
        for expected in range(4):
            claim = self.claim()
            self.assertEqual(claim.retry_count, expected)
            self.expire(claim)
            with self.sessions.begin() as session:
                self.assertEqual(recover_timed_out(session), 1)
        self.assertIsNone(self.claim())
        job = self.job(file["current_version_id"])
        self.assertEqual((job.status, job.retry_count, job.claim_token), ("FAILED", 3, None))
        self.assertEqual(self.result("Rotaryfeed")["index_warnings"][0]["index_status"], "FAILED")
        with self.sessions() as session:
            self.assertEqual(session.scalar(select(AsyncJob.status).where(AsyncJob.job_type == "BACKUP")), "PENDING")

    def test_lifespan_worker_consumes_published_job(self):
        self.background.side_effect = self.poll
        file = self.upload_document("guide.pdf", pdf_bytes("Rotaryfeed alignment"))
        deadline = monotonic() + 12
        while monotonic() < deadline and self.job(file["current_version_id"]).status != "DONE":
            sleep(0.1)
        self.assertEqual(self.job(file["current_version_id"]).status, "DONE")
