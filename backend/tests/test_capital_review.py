"""Offline scenario tests against the published article text, never draft data."""

import json
import re
from datetime import date
from pathlib import Path

import pytest

from app.agent.capital_review import capital_review
from app.agent.regulatory_evidence import BANK
from app.rag.parsing.parameters import ParseRequest
from app.services.document_parsing import parse_document

ROOT = Path(__file__).resolve().parents[2]
CASE = next(
    q["query"]
    for q in map(
        json.loads,
        (ROOT / "backend/eval/finoracle_v2_suite.jsonl")
        .read_text(encoding="utf8")
        .splitlines(),
    )
    if q["id"] == "QA-CB-01"
)
DAY = date(2026, 12, 20)
A, B = "e0000000000000026", "e0000000000000027"


@pytest.fixture(scope="module")
def sources():
    path = next((ROOT / "data/regulations").glob("B02_*.md"))
    parsed = parse_document(
        path, ParseRequest(ocr="none", max_chunk_chars=800, chunk_overlap=100)
    )
    chunks = {chunk.article: chunk.content for chunk in parsed.chunks}
    return {
        alias: dict(
            id=alias,
            article=label,
            document=BANK,
            document_id="B02",
            version_id="B02-1",
            version="2023年发布",
            effective_date="2024-01-01",
            validity_status="effective",
            truncated=False,
            content=chunks[label],
        )
        for alias, label in ((A, "第二十六条"), (B, "第二十七条"))
    }


def review(question, sources, as_of=DAY):
    text, checks = capital_review(question, sources, as_of)
    assert all(aliases for _, state, _, aliases in checks if state == "verified")
    markers = set(re.findall(r"\[\[(.*?)\]\]", text))
    assert markers == {a for _, _, _, aliases in checks for a in aliases}
    assert markers <= sources.keys()
    return text, {
        subject: (state, detail, aliases) for subject, state, detail, aliases in checks
    }


def test_real_case_arithmetic_is_not_applicability(sources):
    md, checks = review(CASE, sources)
    assert "若适用一般口径，三项均达到最低线，未同时满足" in md
    assert "| 核心一级 | 6% | 达到5% | 低于7.5% | 15 |" in md
    assert "| 一级 | 8% | 达到6% | 低于8.5% | 5 |" in md
    assert "| 总资本 | 10% | 达到8% | 低于10.5% | 5 |" in md
    assert "不能相加" in md and "由核心一级资本满足" in md
    assert checks["一般口径最低线比较"][2] == (A,)
    state, detail, aliases = checks["含储备线推算"]
    assert state == "verified" and aliases == (A, B) and "6% + 2.5% = 8.5%" in detail
    assert (
        checks["本行实际适用要求"][0]
        == checks["正式公式与计量口径"][0]
        == "insufficient"
    )
    assert "机构档次" in md and "调整" in md and "第十九条" in md
    widget = json.loads(md.split("```ui:calculator")[1].split("```")[0])
    assert widget["inputs"] == {"rwa": 1000, "cet1": 60, "tier1": 80, "total": 100}
    assert widget["buffer_pct"] == 2.5


@pytest.mark.parametrize(
    "patch",
    [
        None,
        {"document": BANK + "（试行）"},
        {"version_id": "other"},
        {"document_id": "other"},
        {"version": "2012年发布"},
        {"truncated": True},
        {"validity_status": "repealed"},
        {"validity_warning": "日期不明"},
        {"expiry_date": DAY.isoformat()},
        {"content": "第二十七条 储备资本要求为2.5%。"},
        {"content": "计算结果7.5%、8.5%、10.5%"},
    ],
)
def test_bad_reserve_does_not_erase_minimum(sources, patch):
    provided = {A: sources[A]}
    if patch is not None:
        provided[B] = sources[B] | patch
    md, checks = review(CASE, provided)
    assert checks["一般口径最低线比较"][0] == "verified"
    assert checks["含储备线"][0] == "insufficient"
    assert "三项均达到最低线" in md and "7.5%" not in md and "ui:calculator" not in md


@pytest.mark.parametrize(
    "change", ["conflict", "wrong_date", "missing", "changed", "empty"]
)
def test_no_minimum_from_wrong_edition_or_partial_evidence(sources, change):
    provided = sources.copy()
    if change == "conflict":
        alias = "e0000000000000300"
        provided[alias] = sources[A] | {"id": alias, "content": "最低为4%。"}
    elif change == "missing":
        del provided[A]
    elif change == "changed":
        provided[A] = sources[A] | {
            "content": sources[A]["content"].replace("不得低于", "不得高于")
        }
    elif change == "empty":
        provided.clear()
    md, checks = review(
        CASE, provided, date(2023, 12, 31) if change == "wrong_date" else DAY
    )
    assert "10%" in md and not any(
        x in md for x in ("ui:calculator", "7.5%", "最低线，未同时满足")
    )
    assert all(state != "verified" for state, _, _ in checks.values())


def test_partial_inputs_do_not_default_to_zero(sources):
    md, checks = review(CASE.replace("一级资本净额80亿元，", ""), sources)
    assert "已测指标" in md and "6%" in md and "10%" in md
    assert checks["未测指标"][0] == "insufficient" and "缺少一级资本净额" in md
    assert "| 一级 |" not in md and "ui:calculator" not in md


def test_exact_equality_and_mixed_units(sources):
    question = (
        CASE.replace("60亿元", "750000万元")
        .replace("80亿元", "8500000000元")
        .replace("100亿元", "105亿元")
    )
    md, _ = review(question, sources)
    assert "均达到含储备线" in md and "低于" not in md
    assert "| 核心一级 | 7.5% | 达到5% | 达到7.5% | 0 |" in md


def test_rounding_cannot_hide_a_shortfall(sources):
    md, checks = review(CASE.replace("60亿元", "49.999999999999999999亿元"), sources)
    assert "至少一项低于最低线" in md and "低于5%" in md
    assert "| 5% |" not in md and "ui:calculator" not in md
    assert "49.999999999999999999" in checks["一般口径最低线比较"][1]


def test_third_tier_is_not_a_general_case(sources):
    md, checks = review(CASE.replace("某商业银行", "某第三档商业银行"), sources)
    assert "附件23" in md and "7.5%" not in md and "ui:calculator" not in md
    assert checks["适用门槛"][0] == "insufficient"


@pytest.mark.parametrize(
    "old,new",
    [
        ("60亿元", "约60亿元"),
        ("60亿元", "6 0亿元"),
        ("60亿元", "-60亿元"),
        ("60亿元", "60亿元，核心一级资本净额70亿元"),
        ("60亿元", "60万美元"),
        ("某", "2020年某"),
        ("某", "某系统重要性"),
        ("？", "，并计算杠杆率？"),
        ("？", "，储备比例调整到3%？"),
        ("风险加权资产", "调整后表内外资产余额"),
    ],
)
def test_not_a_single_supported_scenario(sources, old, new):
    assert capital_review(CASE.replace(old, new), sources, DAY) is None


@pytest.mark.parametrize(
    "old,new,state",
    [
        ("1000亿元", "0亿元", "insufficient"),
        ("1000亿元", "未知", "insufficient"),
        ("80亿元", "59亿元", "conflict"),
        ("100亿元", "70亿元", "conflict"),
    ],
)
def test_invalid_input_blocks_card(sources, old, new, state):
    md, checks = review(CASE.replace(old, new), sources)
    assert "ui:calculator" not in md and {item[0] for item in checks.values()} == {
        state
    }


def test_amounts_without_a_request_are_not_a_review(sources):
    assert capital_review(CASE.split("，请")[0], sources, DAY) is None


def test_no_numerators(sources):
    md, checks = review(
        "某商业银行风险加权资产" + CASE.split("风险加权资产")[1], sources
    )
    assert checks["试算分子"][0] == "insufficient" and "ui:calculator" not in md


def test_known_tier_does_not_prove_no_adjustment(sources):
    md, checks = review(
        CASE.replace("某商业银行", "第一档商业银行").replace("60亿元", "0元"), sources
    )
    assert "| 核心一级 | 0% | 低于5% | 低于7.5% | 75 |" in md
    assert "题设为第一档" in md and "未确认机构档次" not in md
    assert checks["本行实际适用要求"][0] == "insufficient"
