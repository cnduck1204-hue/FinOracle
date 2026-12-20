"""Warn on source loss without inventing text or certifying legal validity."""

import re
from collections.abc import Sequence

from app.rag.parsing.models import Chunk, TextBlock

_EMPTY_FORMULA = re.compile(r"(?:计算)?公式(?:如下|为)?[：:]\s*$")


def quality_warnings(
    blocks: Sequence[TextBlock], chunks: Sequence[Chunk], *, has_images: bool
) -> list[str]:
    warnings = []
    for chunk in chunks:
        if chunk.part == chunk.part_count and _EMPTY_FORMULA.search(chunk.content):
            label = chunk.article or f"切片 {chunk.ordinal}"
            warning = f"{label}：公式引导语后没有公式，请核对原件"
            if has_images:
                warning += "（可能遗漏图片公式）"
            warnings.append(warning)
    for block in blocks:
        if block.kind == "table":
            widths = {
                line.count("|") for line in block.text.splitlines() if line.strip()
            }
            if len(widths) != 1 or 0 in widths:
                position = (
                    f"第 {block.page} 页" if block.page else f"文本块 {block.order}"
                )
                warnings.append(
                    f"{position}：表格列数不一致或缺少分隔符，请核对合并单元格和原件"
                )
    return list(dict.fromkeys(warnings))[:30]


def capital_dependencies(reviewed_titles: set[str]) -> list[str]:
    """Accept independently reviewed titles only, never body mentions or a TOC."""
    required = (
        "附件19：调整后表内外资产余额计算方法",
        "附件23：第三档商业银行资本监管规定",
        "系统重要性银行附加监管规定（试行）",
    )
    return [title for title in required if title not in reviewed_titles]
