"""Run with IE_TEST_POSTGRES=1 and the test ie_readonly password for PG16 integration."""

import json
import os
import unittest
from unittest.mock import Mock, patch
from uuid import UUID, uuid4

from sqlalchemy import select

from app.core.security import token_identity
from app.db.models import AuditLog, File, UserPermissions
from app.db.session import readonly_engine
from app.modules.ai_orchestrator.router import choose_route
from app.modules.ai_orchestrator.service import _synthesize
from app.modules.jobs.worker import claim_next, poll_once
from app.modules.rag.schemas import RagCitation
from app.modules.sql_qa.schemas import SQLResult, SQLSource
from app.providers.base import ProviderError
from app.providers.stub import StubLLMProvider
from test_rag_extractor import pdf_bytes
from test_task03 import FilePostgresTestCase
from test_task08 import OPS, operations


class Task10RoutingTest(unittest.TestCase):
    def test_auto_understands_structured_document_and_combined_intents(self):
        for question, route in (
            ("查SS27_A-6车间工时", "SQL"),
            ("各工序按工时排序", "SQL"),
            ("总ＧＴＭ是多少", "SQL"),
            ("缝袖工序的ＳＯＰ怎么写", "RAG"),
            ("IE 标准资料里有哪些注意事项", "RAG"),
            ("参照技术标准分析 AW26_X12 的工时", "HYBRID"),
            ("统计各工序耗时，再结合SOP说明", "HYBRID"),
            ("资料里怎么做", "RAG"),
        ):
            with self.subTest(question=question):
                self.assertEqual(choose_route(question, "AUTO"), route)

    def test_explicit_modes_override_auto(self):
        for mode in ("SQL", "RAG", "HYBRID"):
            with self.subTest(mode=mode):
                self.assertEqual(choose_route("款号工时及 SOP", mode), mode)


class Task10SynthesisTest(unittest.TestCase):
    def setUp(self):
        self.source = SQLSource(
            file_id=uuid4(), version_id=uuid4(), style_folder_code="SS27_TEST",
            filename="工序.xlsx", version_num=1,
        )
        self.sql = SQLResult("SELECT ...", [{"op_name": "缝袖", "sec_time": 5}], [self.source])
        self.citations = [RagCitation(
            file_id=uuid4(), version_id=uuid4(), filename="guide.pdf", version_num=2,
            page_number=3, section_title=None, snippet="缝袖后复核线迹。",
        )]
        self.provider = Mock(spec=StubLLMProvider)
        self.enterContext(patch(
            "app.modules.ai_orchestrator.service.create_llm_provider", return_value=self.provider,
        ))

    def test_only_valid_evidence_labels_are_rendered(self):
        self.provider.chat_completion.return_value = json.dumps({"claims": [
            {"text": "工序记录为 5 秒。", "sources": ["SQL 1", "SQL 1"]},
            {"text": "指导书要求复核线迹。", "sources": ["RAG 1"]},
        ]})
        self.assertEqual(
            _synthesize("缝袖工时及 SOP", self.sql, self.citations),
            "工序记录为 5 秒。 [SQL 1]\n指导书要求复核线迹。 [RAG 1]",
        )
        args, kwargs = self.provider.chat_completion.call_args
        evidence = json.loads(args[0][1]["content"])
        self.assertEqual(evidence["sql_sources"]["SQL 1"]["version_id"], str(self.source.version_id))
        self.assertEqual(evidence["sql_rows"], self.sql.sql_rows)
        self.assertEqual(evidence["rag_citations"]["RAG 1"]["page_number"], 3)
        self.assertTrue(kwargs["local_only"])

    def test_invalid_missing_and_unavailable_synthesis(self):
        for content in (
            "invalid JSON",
            '{"claims":[]}',
            '{"claims":[{"text":"编造来源","sources":["SQL 1","RAG 9"]}]}',
            '{"claims":[{"text":"缺少来源","sources":[]}]}',
            '{"claims":[{"text":"只有一个数据源","sources":["SQL 1"]}]}',
            '{"claims":[{"text":"正文含引用 [RAG 9]","sources":["SQL 1","RAG 1"]}]}',
        ):
            with self.subTest(content=content):
                self.provider.chat_completion.return_value = content
                self.assertIsNone(_synthesize("合成问题", self.sql, self.citations))
        self.provider.chat_completion.side_effect = ProviderError("synthetic model failure")
        self.assertIsNone(_synthesize("合成问题", self.sql, self.citations))


@unittest.skipUnless(os.getenv("IE_TEST_POSTGRES") == "1", "requires disposable PG16 + pgvector")
class Task10PostgresTest(FilePostgresTestCase):
    def setUp(self):
        self.enterContext(patch("app.modules.jobs.worker.poll_configured_worker", return_value=False))
        super().setUp()
        with self.sessions() as session:
            self.assertEqual(session.connection().dialect.server_version_info[0], 16)
        readonly_engine.cache_clear()
        self.addCleanup(readonly_engine.cache_clear)
        self.addCleanup(readonly_engine().dispose)

        self.sql_provider = StubLLMProvider(f"SELECT op_name, std_time FROM {OPS} ORDER BY row_index")
        self.rag_provider = StubLLMProvider()
        self.synthesis = Mock(spec=StubLLMProvider)
        self.synthesis.chat_completion.return_value = json.dumps({"claims": [
            {"text": "工序表包含合成工序。", "sources": ["SQL 1"]},
            {"text": "文档说明了 Rotaryfeed 调整。", "sources": ["RAG 1"]},
        ]})
        self.enterContext(patch("app.modules.sql_qa.service.create_llm_provider", return_value=self.sql_provider))
        self.enterContext(patch("app.modules.rag.retriever.create_llm_provider", return_value=self.rag_provider))
        self.enterContext(patch("app.modules.ai_orchestrator.service.create_llm_provider", return_value=self.synthesis))

    def query(self, mode, question="Rotaryfeed", actor=None):
        return self.api("POST", "/ai/query", actor, json={"question": question, "mode": mode})

    def workshop(self):
        return self.check_status(self.api(
            "POST", "/files/upload", files={"file": ("工序.xlsx", operations("袖", 1))},
            data={"folder_id": self.general, "selected_sheet_name": "车间"},
        ), 201)

    def document(self, filename="guide.pdf", content=None):
        return self.check_status(self.upload(
            filename, pdf_bytes("Rotaryfeed adjustment") if content is None else content,
        ), 201)

    def publish_revision(self, file, data, *, workshop=False):
        path = f"/files/{file['id']}"
        self.check_status(self.api("POST", path + "/checkout"), 200)
        options = {"selected_sheet_name": "车间"} if workshop else {}
        return self.check_status(self.api(
            "POST", path + "/versions", files={"file": (file["filename"], data)},
            data={"change_summary": "合成版本", **options},
        ), 201)

    def poll(self):
        return poll_once(self.sessions, self.root, provider=self.rag_provider)

    def audits(self):
        with self.sessions() as session:
            return session.scalars(select(AuditLog).where(
                AuditLog.action.in_(("AI_QUERY", "NL2SQL_QUERY")),
            )).all()

    def test_modes_http_evidence_contract_and_audit(self):
        workshop = self.workshop()
        document = self.document()
        self.assertTrue(self.poll())
        cases = (
            ("SQL", "请查 SOP", "SQL"),
            ("RAG", "统计 Rotaryfeed 工序工时", "RAG"),
            ("HYBRID", "Rotaryfeed", "HYBRID"),
            ("AUTO", "查款号工时", "SQL"),
            ("AUTO", "查 Rotaryfeed SOP", "RAG"),
            ("AUTO", "查款号工时及 Rotaryfeed SOP", "HYBRID"),
        )
        for mode, question, route in cases:
            with self.subTest(mode=mode, question=question):
                body = self.check_status(self.query(mode, question, self.member), 200)
                self.assertEqual(set(body), {
                    "answer", "route_used", "sql_executed", "sql_rows", "sql_sources",
                    "rag_citations", "index_warnings",
                })
                self.assertEqual(body["route_used"], route)
                self.assertEqual(body["index_warnings"], [])
                if route in ("SQL", "HYBRID"):
                    row, = body["sql_rows"]
                    self.assertTrue({
                        "file_id", "version_id", "filename", "style_folder_code", "version_num", "row_index", "op_no",
                    }.issubset(row))
                    self.assertEqual((row["op_name"], row["row_index"]), ("合成工序", 13))
                    self.assertIn("LIMIT 200", body["sql_executed"])
                    self.assertEqual(body["sql_sources"][0]["version_id"], workshop["current_version_id"])
                    self.assertIn("[SQL 1]", body["answer"])
                else:
                    self.assertEqual((body["sql_executed"], body["sql_rows"], body["sql_sources"]), (None, [], []))
                if route in ("RAG", "HYBRID"):
                    citation, = body["rag_citations"]
                    self.assertEqual((citation["version_id"], citation["page_number"]), (
                        document["current_version_id"], 1,
                    ))
                    self.assertIn("[RAG 1]" if route == "HYBRID" else "[1]", body["answer"])
                else:
                    self.assertEqual(body["rag_citations"], [])
        self.assertEqual(self.synthesis.chat_completion.call_count, 2)
        records = self.audits()
        self.assertEqual(sum(audit.action == "AI_QUERY" for audit in records), 6)
        self.assertEqual(sum(audit.action == "NL2SQL_QUERY" for audit in records), 4)
        self.assertTrue(all("question" not in audit.detail and audit.ip_address for audit in records))

    def test_empty_evidence_rejected_sql_and_failed_synthesis(self):
        for mode in ("SQL", "RAG", "HYBRID"):
            with self.subTest(mode=mode):
                empty = self.check_status(self.query(mode), 200)
                self.assertIn("未", empty["answer"])
                self.assertEqual((empty["sql_rows"], empty["sql_sources"], empty["rag_citations"]), ([], [], []))
        self.synthesis.chat_completion.assert_not_called()

        self.workshop()
        self.document()
        self.assertTrue(self.poll())
        self.synthesis.chat_completion.return_value = '{"claims":[{"text":"编造结论","sources":["RAG 99"]}]}'
        fallback = self.check_status(self.query("HYBRID"), 200)
        self.assertIn("已查到的证据", fallback["answer"])
        self.assertIn("[SQL 1]", fallback["answer"])
        self.assertIn("[RAG 1]", fallback["answer"])
        self.assertNotIn("编造结论", fallback["answer"])

        self.sql_provider.chat_response = "无法查询"
        rejected = self.check_status(self.query("SQL"), 200)
        self.assertIn("SQL 查询未能完成", rejected["answer"])
        self.assertIsNone(rejected["sql_executed"])
        partial = self.check_status(self.query("HYBRID"), 200)
        self.assertIn("无法给出综合回答", partial["answer"])
        self.assertIn("SQL 查询未能完成", partial["answer"])
        self.assertEqual(len(partial["rag_citations"]), 1)
        self.assertEqual(self.synthesis.chat_completion.call_count, 1)
        self.assertEqual(sum(
            audit.detail.get("failures") == {"SQL": "SQL_QUERY_REJECTED"} for audit in self.audits()
        ), 2)

    def test_warnings_only_include_visible_current_versions_for_every_mode(self):
        workshop = self.workshop()
        failed_excel = self.publish_revision(workshop, b"invalid synthetic workbook", workshop=True)
        self.assertEqual(failed_excel["parse_status"], "FAILED_MANUAL")
        guide = self.document()
        self.assertTrue(self.poll())
        failed_rag = self.publish_revision(guide, b"invalid synthetic PDF")
        self.assertTrue(self.poll())
        pending_rag = self.publish_revision(guide, pdf_bytes("Rotaryfeed revised"))
        with self.sessions.begin() as session:
            self.assertIsNotNone(claim_next(session))
        pending_file = self.document("pending.pdf")
        deleted = self.document("deleted.pdf")
        hidden = self.document("hidden.pdf")
        self.check_status(self.api("DELETE", f"/files/{deleted['id']}"), 204)
        with self.sessions.begin() as session:
            session.get(File, UUID(hidden["id"])).department_id = "other"

        expected = {
            (failed_excel["id"], 2, "FAILED_MANUAL"),
            (pending_rag["id"], 3, "PROCESSING"),
            (pending_file["current_version_id"], 1, "PENDING"),
        }
        for mode in ("SQL", "RAG", "HYBRID", "AUTO"):
            with self.subTest(mode=mode):
                body = self.check_status(self.query(mode), 200)
                actual = {(item["version_id"], item["version_num"], item["index_status"])
                          for item in body["index_warnings"]}
                self.assertEqual(actual, expected)
                self.assertNotIn(failed_rag["id"], {item["version_id"] for item in body["index_warnings"]})
                if body["sql_sources"]:
                    self.assertEqual(body["sql_sources"][0]["version_id"], workshop["current_version_id"])
                if body["rag_citations"]:
                    self.assertEqual(body["rag_citations"][0]["version_id"], guide["current_version_id"])

    def test_invalid_requests_and_both_permission_gates_precede_model_calls(self):
        user_id, _ = token_identity(self.member["Authorization"].split()[1], "access")
        with patch("app.modules.ai_orchestrator.service.query_workshop") as sql, patch(
            "app.modules.ai_orchestrator.service.retrieve",
        ) as rag:
            for key in ("can_query_ai", "can_view_file"):
                with self.subTest(key=key):
                    with self.sessions.begin() as session:
                        setattr(session.get(UserPermissions, user_id), key, False)
                    for mode in ("AUTO", "SQL", "RAG", "HYBRID"):
                        self.check_status(self.query(mode, actor=self.member), 403)
                    with self.sessions.begin() as session:
                        setattr(session.get(UserPermissions, user_id), key, True)
            self.check_status(self.query("HYBRID", actor=self.account(admin=True, change_password=True)), 403)
            self.check_status(self.query("OTHER", actor=self.member), 422)
            self.check_status(self.query("AUTO", " ", self.member), 422)
            sql.assert_not_called()
            rag.assert_not_called()
        self.assertEqual(self.audits(), [])
