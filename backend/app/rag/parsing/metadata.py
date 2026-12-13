"""从已解析的制度切片中自动抽取基础元数据（文号、制定机关、发布/修订日期与生效日期）。

纯规则解析，不调用外部模型；只在字段缺失（或采集源默认发文机关需要校正）时回填草稿，
不自动修改 validity_status（时效状态须人工或独立规则核验）。
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Protocol


class _TextUnit(Protocol):
    content: str


@dataclass(frozen=True, slots=True)
class ExtractedMetadata:
    document_number: str | None = None
    issuer: str | None = None
    published_date: date | None = None
    effective_date: date | None = None


_DOC_NUMBER_BRACKET = re.compile(
    r"(?P<prefix>[\u4e00-\u9fff、\s]{1,42}?)\s*[〔\[（(]\s*(?P<year>(?:19|20)\d{2})\s*[〕\]）)]\s*第?\s*(?P<seq>\d{1,5})\s*号"
)
_DOC_NUMBER_ORDER = re.compile(
    r"(?P<prefix>[\u4e00-\u9fff、\s]{2,42}?令)\s*第?\s*(?:(?P<year>(?:19|20)\d{2})\s*年\s*第\s*)?(?P<seq>\d{1,5})\s*号"
)
_STRAY_PREFIX_LEAD = re.compile(r"^[\s日月年和与及、，,：:；;（(《〈]+")
_TITLE_TAIL_BEFORE_CODE = re.compile(
    r"^.+?(?:意见|通知|办法|规定|条例|准则|规则|决定|指引|方案)(?=[\u4e00-\u9fff]{2,10}$)"
)

_ENACTMENT_DATE = re.compile(
    r"(?P<year>(?:19|20)\d{2})\s*年\s*(?P<month>\d{1,2})\s*月\s*(?P<day>\d{1,2})\s*日"
    r"[^\n。；;]{0,60}?(?:通过|修订|修正|颁布|发布|公布)"
)
_EFFECTIVE_DATE = re.compile(
    r"(?:本(?:法|条例|办法|规定|规则|决定|修正案|细则|通知|意见|指引|准则|暂行办法|暂行规定|实施办法|实施细则)|"
    r"自)\s*(?:自\s*)?(?P<year>(?:19|20)\d{2})\s*年\s*(?P<month>\d{1,2})\s*月\s*(?P<day>\d{1,2})\s*日\s*起\s*(?:施行|实施|执行|生效)"
)
_EFFECTIVE_ON_PUBLISH = re.compile(r"自(?:公布|印发|发布)之日起(?:施行|实施|执行|生效)")
_FOOTER_DATE = re.compile(
    r"^\s*(?P<year>(?:19|20)\d{2})\s*年\s*(?P<month>\d{1,2})\s*月\s*(?P<day>\d{1,2})\s*日\s*$",
    re.M,
)

# 常见权威制定机关（按更具体的名称优先匹配，避免“国务院”截断“国务院办公厅”）
_KNOWN_ISSUERS = (
    "全国人民代表大会常务委员会",
    "全国人民代表大会",
    "国务院办公厅",
    "国务院",
    "国家金融监督管理总局办公厅",
    "国家金融监督管理总局",
    "中国银行保险监督管理委员会办公厅",
    "中国银行保险监督管理委员会",
    "中国银行业监督管理委员会",
    "中国保险监督管理委员会",
    "中国证券监督管理委员会",
    "中国人民银行办公厅",
    "中国人民银行",
    "国家外汇管理局",
    "中华人民共和国财政部",
    "财政部",
)


def _safe_date(year: str, month: str, day: str) -> date | None:
    try:
        return date(int(year), int(month), int(day))
    except ValueError:
        return None


def _collapse_inline(text: str) -> str:
    """合并 PDF 软换行（中文字符之间的换行与多余空白），便于跨行正则匹配。"""
    normalized = unicodedata.normalize("NFKC", text)
    # 保留段落换行，合并行内因排版折断的中文换行
    return re.sub(r"(?<=[\u4e00-\u9fff0-9（(《〈])\s*\n\s*(?=[\u4e00-\u9fff0-9）)》〉])", "", normalized)


def _clean_number_prefix(raw: str) -> str:
    cleaned = re.sub(r"\s+", "", raw)
    cleaned = _STRAY_PREFIX_LEAD.sub("", cleaned)
    # 若前缀里混入了前文短语（如“公布”“修订”等），截断到最早出现的已知机关名起点
    earliest = min(
        (idx for issuer in _KNOWN_ISSUERS if (idx := cleaned.find(issuer)) != -1),
        default=-1,
    )
    if earliest > 0:
        cleaned = cleaned[earliest:]
    else:
        cleaned = _TITLE_TAIL_BEFORE_CODE.sub("", cleaned)
    return cleaned


def _extract_document_number(header: str) -> str | None:
    # 只在首块前 800 字内逐行找文号，避免误抽正文里引用的其他制度文号或把标题行粘到文号前
    snippet = unicodedata.normalize("NFKC", header[:800])
    for line in snippet.splitlines():
        compact_line = line.strip()
        if not compact_line:
            continue
        candidate = re.sub(r"《[^》]{1,80}》", "", compact_line)
        if match := _DOC_NUMBER_BRACKET.search(candidate):
            prefix = _clean_number_prefix(match["prefix"])
            if prefix:
                return f"{prefix}〔{match['year']}〕{int(match['seq'])}号"
        if match := _DOC_NUMBER_ORDER.search(candidate):
            prefix = _clean_number_prefix(match["prefix"])
            if not prefix:
                continue
            year = match["year"]
            if year:
                return f"{prefix}{year}年第{int(match['seq'])}号"
            return f"{prefix}第{int(match['seq'])}号"
    return None


def _extract_issuer(
    header: str, footer: str, document_number: str | None = None
) -> str | None:
    header_joined = _collapse_inline(header[:1200])
    # 1. 立法沿革括号内：优先以最后一次通过/修订/修正的机关为准（如全国人大常委会）
    last_npc_standing = header_joined.rfind("全国人民代表大会常务委员会")
    last_npc = header_joined.rfind("全国人民代表大会")
    if last_npc_standing != -1 and re.search(
        r"全国人民代表大会常务委员会[^\n。）)]{0,40}?(?:通过|修订|修正|决定)",
        header_joined[last_npc_standing:],
    ):
        return "全国人民代表大会常务委员会"
    if last_npc != -1 and re.search(
        r"全国人民代表大会[^\n。）)]{0,40}?(?:通过|修订|修正|决定)",
        header_joined[last_npc:],
    ):
        return "全国人民代表大会"

    # 2. 落款区（末块最后几行）精确匹配机关名
    footer_lines = [line.strip() for line in footer[-400:].splitlines() if line.strip()]
    for line in reversed(footer_lines[-6:]):
        compact_line = re.sub(r"\s+", "", line)
        for issuer in _KNOWN_ISSUERS:
            if compact_line == issuer:
                return issuer

    # 3. 从文号中的权威发布机关提取（如“国家金融监督管理总局令2026年第5号”）
    if document_number:
        for issuer in _KNOWN_ISSUERS:
            if issuer in document_number:
                return issuer

    # 4. 标题首行前缀（如“国务院办公厅关于……的指导意见”）
    first_line = header_joined.splitlines()[0].strip() if header_joined.splitlines() else ""
    for issuer in _KNOWN_ISSUERS:
        if first_line.startswith(issuer):
            return issuer

    return None


def _extract_published_date(header: str, footer: str) -> date | None:
    # 1. 首块立法沿革中的最后一次通过/修订/修正日期
    header_joined = _collapse_inline(header[:1500])
    matches = list(_ENACTMENT_DATE.finditer(header_joined))
    if matches:
        last = matches[-1]
        if parsed := _safe_date(last["year"], last["month"], last["day"]):
            return parsed

    # 2. 末块落款日期（独立成行的“YYYY年M月D日”）
    footer_matches = list(_FOOTER_DATE.finditer(footer[-400:]))
    if footer_matches:
        last = footer_matches[-1]
        if parsed := _safe_date(last["year"], last["month"], last["day"]):
            return parsed

    return None


def _extract_effective_date(
    header: str, footer: str, published_date: date | None
) -> date | None:
    tail_joined = _collapse_inline(footer[-2000:])
    matches = list(_EFFECTIVE_DATE.finditer(tail_joined))
    if matches:
        last = matches[-1]
        if parsed := _safe_date(last["year"], last["month"], last["day"]):
            return parsed
    # 许多规章在标题下方括号内直接载明“自XXXX年X月X日起施行”
    head_joined = _collapse_inline(header[:1200])
    head_matches = list(_EFFECTIVE_DATE.finditer(head_joined))
    if head_matches:
        last = head_matches[-1]
        if parsed := _safe_date(last["year"], last["month"], last["day"]):
            return parsed
    if published_date is not None and (
        _EFFECTIVE_ON_PUBLISH.search(tail_joined)
        or _EFFECTIVE_ON_PUBLISH.search(head_joined)
    ):
        return published_date
    return None


def extract_document_metadata(chunks: Sequence[_TextUnit]) -> ExtractedMetadata:
    """从切片序列首尾抽取文号、制定机关、发布/修订日期与生效日期。"""
    if not chunks:
        return ExtractedMetadata()

    header = chunks[0].content or ""
    # 末尾最多拼接最后 4 个切片，覆盖附则、附件目录与落款分在多块的情况
    footer = "\n".join(unit.content or "" for unit in chunks[-4:])

    document_number = _extract_document_number(header)
    issuer = _extract_issuer(header, footer, document_number)
    published_date = _extract_published_date(header, footer)
    effective_date = _extract_effective_date(header, footer, published_date)

    # 修正版法律的附则里可能保留了原法首次施行日期（早于最新修订日期），此时不把旧施行日当作本次修订生效日
    if (
        published_date is not None
        and effective_date is not None
        and effective_date < published_date
    ):
        effective_date = None

    return ExtractedMetadata(
        document_number=document_number,
        issuer=issuer,
        published_date=published_date,
        effective_date=effective_date,
    )
