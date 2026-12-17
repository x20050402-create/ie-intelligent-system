import re
import unicodedata
from typing import Literal


Route = Literal["SQL", "RAG", "HYBRID"]
Mode = Literal["AUTO", "SQL", "RAG", "HYBRID"]

DOCUMENT = re.compile(
    r"(?<![A-Z0-9])(?:sop|pdf|docx?|word)(?![A-Z0-9])|作业指导书|规范|标准资料|工艺标准|技术标准|文档|"
    r"操作指南|操作步骤|手册|培训资料|注意事项|标准(?:要求|规定)|(?:依据|根据|参照|按).{0,8}标准",
    re.IGNORECASE,
)
STRUCTURED = re.compile(
    r"(?<![A-Z0-9])(?:SS|AW)[0-9]{2}_[A-Z0-9-]+|(?<![A-Z0-9])GTM(?![A-Z0-9])|款号|统计|排序|排名|汇总|"
    r"工序(?:号|表|数量|清单|对比|顺序|明细)|(?:多少|几)(?:道|个|条)工序|"
    r"(?:本款|该款|这款|某款).{0,12}(?:工序|工时)",
    re.IGNORECASE,
)
TIMING = re.compile(
    r"(?:工时|耗时).{0,12}(?:多少|统计|排序|最[长短高低]|合计|平均|对比|最多|最少|分布)|"
    r"(?:平均|最[长短高低]|总|各|实际|计算|统计|多少|查询|比较).{0,6}(?:工时|耗时)",
)


def choose_route(question: str, mode: Mode) -> Route:
    if mode != "AUTO":
        return mode

    normalized = unicodedata.normalize("NFKC", question)
    if DOCUMENT.search(normalized):
        return "HYBRID" if STRUCTURED.search(normalized) or TIMING.search(normalized) else "RAG"
    if STRUCTURED.search(normalized) or TIMING.search(normalized) or "工时" in normalized or "工序" in normalized:
        return "SQL"
    return "RAG"
