"""解析元数据自动抽取单元测试：文号、制定机关、发布/修订日期与生效日期。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from app.rag.parsing.metadata import extract_document_metadata


@dataclass(frozen=True)
class _Chunk:
    content: str


def test_extracts_npc_standing_committee_law_metadata():
    chunks = [
        _Chunk(
            "中华人民共和国反不正当竞争法\n"
            "（1993 年 9 月 2 日第八届全国人民代表大会常务委员会\n"
            "第三次会议通过 2017 年 11 月 4 日第十二届全国人民\n"
            "代表大会常务委员会第三十次会议第一次修订 2025 年 6 月 27 日第十四届全\n"
            "国人民代表大会常务委员会第十六次会议第二次修订）"
        ),
        _Chunk("第四十一条 本法自 2025 年 10 月 15 日起施行。"),
    ]
    meta = extract_document_metadata(chunks)
    assert meta.document_number is None
    assert meta.issuer == "全国人民代表大会常务委员会"
    assert meta.published_date == date(2025, 6, 27)
    assert meta.effective_date == date(2025, 10, 15)


def test_extracts_state_council_doc_number_and_footer_date():
    chunks = [
        _Chunk(
            "国务院办公厅关于加强监管防范风险\n"
            "促进私募投资基金高质量发展的指导意见\n"
            "国办函〔2026〕54 号\n"
            "各省、自治区、直辖市人民政府："
        ),
        _Chunk("六、保障措施\n国务院办公厅\n2026 年 6 月 3 日\n（本文有删减）"),
    ]
    meta = extract_document_metadata(chunks)
    assert meta.document_number == "国办函〔2026〕54号"
    assert meta.issuer == "国务院办公厅"
    assert meta.published_date == date(2026, 6, 3)
    assert meta.effective_date is None


def test_ignores_stale_original_effective_date_on_amended_law():
    chunks = [
        _Chunk(
            "中华人民共和国网络安全法\n"
            "（2016 年 11 月 7 日第十二届全国人民代表大会常务委\n"
            "员会第二十四次会议通过根据2025年10月28日第十\n"
            "四届全国人民代表大会常务委员会第十八次会议《关于\n"
            "修改〈中华人民共和国网络安全法〉的决定》修正）"
        ),
        _Chunk("第八十一条 本法自 2017 年 6 月 1 日起施行。"),
    ]
    meta = extract_document_metadata(chunks)
    assert meta.issuer == "全国人民代表大会常务委员会"
    assert meta.published_date == date(2025, 10, 28)
    assert meta.effective_date is None


def test_effective_on_publish_uses_published_date():
    chunks = [
        _Chunk(
            "中华人民共和国民事诉讼法\n"
            "（1991年4月9日通过 根据2023年9月1日第十四届全国人民代表大会常务委员会第五次会议决定修正）"
        ),
        _Chunk("第三百零六条 本法自公布之日起施行。"),
    ]
    meta = extract_document_metadata(chunks)
    assert meta.issuer == "全国人民代表大会常务委员会"
    assert meta.published_date == date(2023, 9, 1)
    assert meta.effective_date == date(2023, 9, 1)
