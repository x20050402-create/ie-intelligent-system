from collections.abc import Iterable, Iterator
from dataclasses import replace

from app.modules.rag.extractor import Passage


MIN_CHARS = 500
MAX_CHARS = 800
OVERLAP_CHARS = 100


def split_passages(passages: Iterable[Passage]) -> Iterator[Passage]:
    for passage in passages:
        length = len(passage.text)
        if not length:
            continue
        stride = MAX_CHARS - OVERLAP_CHARS
        count = max(1, (length - OVERLAP_CHARS + stride - 1) // stride)
        # Balance lengths within the page/section to avoid a short trailing fragment.
        total = length + (count - 1) * OVERLAP_CHARS
        size, remainder = divmod(total, count)
        start = 0
        for index in range(count):
            # Preserve exact overlap even when a short section or final fragment is unavoidable.
            end = length if index == count - 1 else start + max(MIN_CHARS, size + (index < remainder))
            yield replace(passage, text=passage.text[start:end])
            start = end - OVERLAP_CHARS
