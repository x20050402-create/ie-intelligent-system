import unittest

from app.modules.rag.chunker import split_passages
from app.modules.rag.extractor import Passage, clean_text


class RagChunkerTest(unittest.TestCase):
    def test_cleanup_keeps_unicode_and_removes_control_characters(self):
        self.assertEqual(clean_text("  稽\u200b查\x00\r\n cafe\u0301\t加\u00ad工  "), "稽查 café 加工")

    def test_slice_lengths_overlap_and_reconstruction(self):
        for length in (1, 499, 500, 799, 800, 801, 899, 900, 1500, 1501, 5233):
            with self.subTest(length=length):
                original = "".join(chr(0x4E00 + index) for index in range(length))
                pieces = list(split_passages([Passage(original, page_number=3)]))
                self.assertTrue(all(piece.page_number == 3 for piece in pieces))
                self.assertTrue(all(1 <= len(piece.text) <= 800 for piece in pieces))
                if length >= 500:
                    self.assertTrue(all(len(piece.text) >= 500 for piece in pieces[:-1]))
                if length >= 900:
                    self.assertGreaterEqual(len(pieces[-1].text), 500)
                for previous, following in zip(pieces, pieces[1:]):
                    self.assertEqual(previous.text[-100:], following.text[:100])
                reconstructed = pieces[0].text + "".join(piece.text[100:] for piece in pieces[1:])
                self.assertEqual(original, reconstructed)

    def test_boundaries_do_not_mix_pages_or_sections(self):
        inputs = [Passage("", page_number=1), Passage("正文", page_number=2),
                  Passage("要求", section_title="检验 / 外观")]
        self.assertEqual(list(split_passages(inputs)), inputs[1:])
