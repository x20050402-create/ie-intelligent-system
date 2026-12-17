"""Extract text from immutable PDF and Word blobs without touching the original."""

from __future__ import annotations

from functools import lru_cache
import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from unicodedata import normalize

if TYPE_CHECKING:
    from docx.text.paragraph import Paragraph


logger = logging.getLogger(__name__)
OCR_FALLBACK_MIN_CHARS = 10


class DocumentError(ValueError):
    """The file cannot be indexed without changing its content or format."""


@dataclass(frozen=True)
class Passage:
    text: str
    page_number: int | None = None
    section_title: str | None = None


def clean_text(value: str) -> str:
    value = normalize("NFC", value).replace("\u00ad", "").replace("\u200b", "")
    value = "".join(character for character in value if character.isprintable() or character.isspace())
    return " ".join(value.split())


@lru_cache(maxsize=1)
def _ocr_engine():
    try:
        from rapidocr import RapidOCR
    except ImportError:
        return None
    return RapidOCR()


def _ocr_pdf_page(page) -> str:
    engine = _ocr_engine()
    if engine is None:
        return ""
    try:
        pixmap = page.get_pixmap(dpi=200, alpha=False)
        output = engine(pixmap.tobytes("png"))
        txts = getattr(output, "txts", None)
        if txts is not None:
            lines = [text for text in txts if isinstance(text, str) and text.strip()]
            return clean_text(" ".join(lines))
        if isinstance(output, tuple) and output and output[0]:
            lines = [item[1] for item in output[0] if len(item) >= 2 and isinstance(item[1], str)]
            return clean_text(" ".join(lines))
        return ""
    except Exception:
        logger.exception("Offline OCR failed for PDF page")
        return ""


def pdf_passages(path: Path) -> Iterator[Passage]:
    import pymupdf

    # Choose the PDF handler explicitly because the stored blob uses a .bin suffix.
    with path.open("rb") as source, pymupdf.open(stream=source.read(), filetype="pdf") as document:
        if document.needs_pass:
            raise DocumentError("PDF 已加密，无法提取文本")
        for number, page in enumerate(document, 1):
            content = clean_text(page.get_text(sort=True))
            if len(content) < OCR_FALLBACK_MIN_CHARS:
                ocr_text = _ocr_pdf_page(page)
                if ocr_text:
                    content = f"{content} {ocr_text}".strip() if content else ocr_text
            if content:
                yield Passage(content, page_number=number)


def heading_level(paragraph: Paragraph) -> int | None:
    from docx.oxml.ns import qn

    def outline_level(properties):
        element = properties.find(qn("w:outlineLvl")) if properties is not None else None
        return int(element.get(qn("w:val"))) + 1 if element is not None else None

    level = outline_level(paragraph._p.pPr)
    if level is not None:
        return level if level <= 9 else None

    style = paragraph.style
    seen = set()
    while style is not None and style.style_id not in seen:
        seen.add(style.style_id)
        if style.style_id == "Title":
            return 0
        if match := re.fullmatch(r"Heading\s*([1-9])", style.style_id, re.IGNORECASE):
            return int(match[1])
        level = outline_level(style.element.find(qn("w:pPr")))
        if level is not None:
            return level if level <= 9 else None
        style = style.base_style
    return None


def word_passages(path: Path) -> Iterator[Passage]:
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    with path.open("rb") as source:
        document = Document(source)
    headings: list[tuple[int, str]] = []
    lines: list[str] = []
    title = "正文"
    for block in document.iter_inner_content():
        if isinstance(block, Paragraph):
            content = clean_text(block.text)
            if not content:
                continue
            level = heading_level(block)
            if level is not None:
                if lines:
                    yield Passage(" ".join(lines), section_title=title)
                headings = [(depth, heading) for depth, heading in headings if depth < level]
                headings.append((level, content))
                title = " / ".join(heading for _, heading in headings)[-255:]
                lines = [content]
            else:
                lines.append(content)
        elif isinstance(block, Table):
            lines.extend(
                clean_text(" ".join(cell.text for cell in row.cells)) for row in block.rows
            )
    if content := clean_text(" ".join(lines)):
        yield Passage(content, section_title=title)


def extract_passages(path: Path, extension: str) -> Iterator[Passage]:
    try:
        # A file may have been renamed since this version was published.
        with path.open("rb") as source:
            header = source.read(1024)
        if b"%PDF-" in header:
            yield from pdf_passages(path)
        elif header.startswith(b"PK\x03\x04"):
            yield from word_passages(path)
        elif header.startswith(bytes.fromhex("D0 CF 11 E0 A1 B1 1A E1")) or extension == "doc":
            raise DocumentError("旧版 .doc 文档需转换为 .docx 后才能索引")
        else:
            raise DocumentError("文档格式无效，无法提取文本")
    except DocumentError:
        raise
    except Exception as exc:
        raise DocumentError("文档无法读取或解析") from exc
