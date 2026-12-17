import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

import pymupdf
from docx import Document

from app.modules.rag.extractor import DocumentError, extract_passages
from app.modules.rag.indexer import embed
from app.providers.base import ProviderError


def pdf_bytes(*pages: str) -> bytes:
    with pymupdf.open() as document:
        for content in pages:
            page = document.new_page()
            if content:
                page.insert_text((50, 70), content)
        return document.tobytes()


def word_bytes(title: str, body: str) -> bytes:
    document = Document()
    document.add_paragraph("Document introduction")
    document.add_heading(title, 1)
    document.add_heading("Procedure", 2)
    document.add_paragraph(body)
    table = document.add_table(rows=1, cols=2)
    for cell, content in zip(table.rows[0].cells, ("Setting", "Tension"), strict=True):
        cell.text = content
    target = BytesIO()
    document.save(target)
    return target.getvalue()


class RagExtractorTest(unittest.TestCase):
    def extract(self, content, extension):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "immutable.bin"
            path.write_bytes(content)
            return list(extract_passages(path, extension))

    def test_pdf_preserves_physical_page_numbers(self):
        pages = self.extract(pdf_bytes("Binding", "", "Trimming"), "pdf")
        self.assertEqual([(page.page_number, page.text, page.section_title) for page in pages],
                         [(1, "Binding", None), (3, "Trimming", None)])

    def test_word_preserves_title_nesting_and_tables(self):
        sections = self.extract(word_bytes("质检", "逐件检查"), "docx")
        self.assertEqual([section.section_title for section in sections], ["正文", "质检", "质检 / Procedure"])
        self.assertIn("逐件检查 Setting Tension", sections[-1].text)
        self.assertTrue(all(section.page_number is None for section in sections))

    def test_detects_pdf_even_when_filename_was_changed(self):
        self.assertEqual(self.extract(pdf_bytes("Trimming"), "txt")[0].page_number, 1)

    def test_unreadable_and_legacy_files_fail_without_content_in_errors(self):
        with self.assertRaisesRegex(DocumentError, "文档格式无效"):
            self.extract(b"corrupt fixture", "pdf")
        with self.assertRaisesRegex(DocumentError, "转换为"):
            self.extract(bytes.fromhex("D0 CF 11 E0 A1 B1 1A E1"), "doc")
        self.assertEqual(self.extract(pdf_bytes(""), "pdf"), [])

    def test_embedding_contract(self):
        provider = Mock()
        for vectors in ([], [[1.0]], [[0.0] * 1024], [[float("inf")] * 1024]):
            provider.embed_texts.return_value = vectors
            with self.assertRaises(ProviderError):
                embed(provider, ["test"], local_only=True)
        provider.embed_texts.return_value = [[1e-200] + [0.0] * 1023]
        self.assertEqual(embed(provider, ["test"], local_only=True), [[1.0] + [0.0] * 1023])
        provider.embed_texts.assert_called_with(["test"], local_only=True)
