"""Regression excerpts from the admin audit; all references are local to each case."""

import pytest

from app.agent.calculator import CalculateArguments, calculate_regulatory_ratio
from app.agent.delivery import (
    CandidateBlock,
    TurnEvidence,
    _audit_warnings,
    _source_warnings,
)


def test_repeated_version_in_real_comparison_preserves_every_cell():
    table = (
        "| 维度 | 2012年试行版 | 2023年版 |\n|---|---|---|\n"
        "| 章名（第二章） | “资本充足率计算和监管要求” [[old]] | “资本监管指标计算和监管要求” [[new]] |\n"
        "| 监督检查与披露主体 | 银监会 [[old]] | 国家金融监督管理总局及其派出机构；信息披露义务表述统一为按本办法要求披露 [[other]] [[article]] |"
    )
    numbers = {"old": 1, "new": 2, "other": 2, "article": 3}
    rendered = CandidateBlock(table, tuple(numbers)).render(
        numbers, {"old": "已废止", "new": "现行有效", "other": "现行有效"}
    )
    for key, number in numbers.items():
        table = table.replace(f"[[{key}]]", f"[{number}]")
    assert rendered == table


@pytest.mark.parametrize(
    "name,wrong",
    [
        ("办法(试行)", False),
        ("办法（试行）", False),
        ("办法（修订）", True),
        ("办法", True),
    ],
)
def test_title_both_sides(name, wrong):
    warnings = list(
        _source_warnings(f"《{name}》", [{"document": "办法（试行）"}], widget=False)
    )
    assert ("制度名称不一致" in str(warnings)) is wrong


def overdue():
    ev = TurnEvidence()
    ev.record(
        {
            "evidence": [
                {
                    "id": 12,
                    "article": "第十条",
                    "content": "第十条 操作性或技术性原因导致的短期逾期除外（7天内）",
                },
                {"id": 13, "article": "第十一条", "content": "逾期超过90天"},
            ]
        }
    )
    for days in [90, 3]:
        result = calculate_regulatory_ratio(
            CalculateArguments(
                kind="overdue_classification",
                overdue_days=days,
                is_technical_overdue=days == 3,
            )
        )
        ev.record(dict(result, evidence_ids=[12, 13]))
    return ev


@pytest.mark.parametrize(
    "claim, ref, risk",
    [
        (
            "操作性或技术性原因导致的短期逾期除外（7天内）@。系统故障属于技术性原因，3天在7天除外范围内，因此不触发关注类下限，测算分类下限为正常类。",
            12,
            None,
        ),
        ("系统故障导致逾期3天@", 12, None),
        ("系统故障导致逾期4天@", 12, "4天"),
        ("系统故障导致逾期3天@", 13, "3天"),
        ("技术性逾期的法定上限为3天@", 12, "3天"),
        ("技术性逾期除外（3天内）@", 12, "3天"),
        ("逾期超过90天@", 13, None),
        ("逾期超过90天@", 12, "90天"),
        ("系统故障导致逾期3个月@", 12, "3个月"),
    ],
)
def test_overdue_scope(claim, ref, risk):
    ev = overdue()
    alias = ev.by_original[ref]
    block = CandidateBlock(claim.replace("@", f"[[{alias}]]"), (alias,))
    notes = " ".join(_audit_warnings(block, ev, {alias: 1}))
    if risk:
        assert risk in notes
    else:
        assert "未匹配" not in notes
    assert "3天" not in ev.sources[ev.by_original[12]]["content"]


@pytest.mark.parametrize(
    "claim,conflict",
    [
        ("已废止", False),
        ("现行有效", True),
        ("自2023年1月1日起施行", True),
        ("生效日：2013-01-01", False),
        ("生效日：2033-01-01", True),
        ("《另一制度》", True),
        ("《办法(试行)》", False),
    ],
)
def test_conflicting_version_annotated_locally_without_overwriting(claim, conflict):
    sources = {
        "old": {
            "document": "办法（试行）",
            "requested_version_found": True,
            "validity_status": "repealed",
            "effective_date": "2013-01-01",
        }
    }
    block = CandidateBlock(
        f"|维度|旧版|\n|---|---|\n|内容|原条文 [[old]]|\n|时效|{claim} [[old]]|",
        ("old",),
    )
    rendered = block.render({"old": 1}, {"old": "登记为已废止。"}, sources=sources)
    assert "|内容|原条文 [1]|" in rendered
    assert claim + " [1]" in rendered
    assert ("版本冲突" in rendered) is conflict
    notes = _audit_warnings(block, TurnEvidence(sources=sources), {"old": 1})
    assert ("版本冲突" in str(notes)) is conflict


def test_only_version_cannot_prove_substantive_content():
    version = {
        "document": "甲办法",
        "requested_version_found": True,
        "validity_status": "effective",
    }
    ev = TurnEvidence(sources={"v": version})
    block = CandidateBlock(
        "|项目|条文|\n|---|---|\n|第二章|“计算和监管要求” [[v]]|", ("v",)
    )
    assert any("版本" in n and "[1]" in n for n in _audit_warnings(block, ev, {"v": 1}))
    affirmative = CandidateBlock(
        "|项目|状态|\n|---|---|\n|时效|现行有效 [[v]]|", ("v",)
    )
    assert not _audit_warnings(affirmative, ev, {"v": 1})


def test_case_value_is_not_a_statutory_limit_even_with_calculator_result():
    ev = overdue()
    alias = ev.by_original[12]
    for claim in ["技术性逾期3天内除外", "法定例外是3天", "逾期3天为法定上限"]:
        block = CandidateBlock(f"{claim}[[{alias}]]", (alias,))
        assert "3天" in str(_audit_warnings(block, ev, {alias: 1}))


@pytest.mark.parametrize(
    "text,expected",
    [
        ("储备资本为2.5%[[a]]；最低留存40%[[b]]。", None),
        ("储备资本为2.5%[[b]]；最低留存40%[[a]]。", "2.5%"),
        ("第六条规定最低留存40%；第七条规定储备资本2.5%[[a]][[b]]。", "40%"),
        ("第六条规定储备资本2.5%；第七条规定最低留存40%[[a]][[b]]。", None),
        (
            "最低留存40%[[b]]。实务中常见的国内银行核心一级资本充足率目标多在8%—9%以上。",
            "统计",
        ),
        (
            '```ui:checklist\n{"items":[{"text":"最低留存40%","basis":"第六条 [[b]]"},{"text":"储备资本2.5%","basis":"第七条 [[a]]"}]}\n```',
            "第六条",
        ),
        (
            '```ui:checklist\n{"items":[{"text":"最低留存40%","basis":"第七条 [[b]]"},{"text":"储备资本2.5%","basis":"第六条 [[a]]"}]}\n```',
            None,
        ),
    ],
)
def test_claims_cannot_borrow_other_articles_or_items(text, expected):
    ev = TurnEvidence(
        sources={
            "a": {"article": "第六条", "content": "储备资本为2.5%。"},
            "b": {"article": "第七条", "content": "最低留存40%。"},
        }
    )
    notes = _audit_warnings(CandidateBlock(text, ("a", "b")), ev, {"a": 1, "b": 2})
    if expected:
        assert expected in str(notes)
    else:
        assert not notes


def review_measure(kind, claim, **args):
    ev = TurnEvidence()
    tool = calculate_regulatory_ratio(CalculateArguments(kind=kind, **args))
    ev.record(
        dict(
            tool,
            evidence=[
                {
                    "id": 1,
                    "content": "最低5%、6%、8%，储备资本为2.5%。"
                    if kind == "capital_adequacy"
                    else "报告最晚四个月内披露。",
                }
            ],
        )
    )
    m = ev.by_original[1]
    return " ".join(
        _audit_warnings(CandidateBlock(f"{claim}[[{m}]]", (m,)), ev, {m: 1})
    )


@pytest.mark.parametrize(
    "claim,wrong",
    [
        ("含储备合计7.5%、8.5%、10.5%。", False),
        ("含储备合计7.6%、8.5%、10.5%。", True),
        ("核心一级缺口1.5个百分点，差15亿元", False),
        ("核心一级缺口1.6个百分点，差16亿元", True),
        ("一级资本差5亿元", False),
        ("一级资本差5万元", True),
        ("核心一级差5亿元", True),
        ("核心一级差60亿元", True),
        ("本例风险加权资产1000亿元", False),
        ("本例风险加权资产1001亿元", True),
        ("法定最低为7.5%", True),
    ],
)
def test_capital(claim, wrong):
    notes = review_measure(
        "capital_adequacy",
        claim,
        cet1_capital=60,
        tier1_capital=80,
        total_capital=100,
        risk_weighted_assets=1000,
        unit="亿元",
    )
    assert bool(notes) is wrong


@pytest.mark.parametrize(
    "claim,wrong",
    [
        ("半年报最晚为2026年8月31日，年报最晚2027-04-30", False),
        ("半年报最晚为2026年8月30日", True),
        ("年报最晚2026-08-31", True),
        ("年报最晚2027-04-31", True),
    ],
)
def test_deadlines(claim, wrong):
    assert (
        bool(
            review_measure(
                "deadline", claim, deadline_type="periodic_report", fiscal_year=2026
            )
        )
        is wrong
    )


@pytest.mark.parametrize(
    "claim,wrong",
    [
        ("最低5% + 2.5% = 7.5%", False),
        ("最低5% + 2.5% = 8%", True),
        ("60 / 1000 = 6%", False),
        ("60 / 1000 = 8%", True),
        ("核心一级实际8%", True),
        ("总资本实际10%", False),
        ("逾期超过90天", False),
    ],
)
def test_arithmetic(claim, wrong):
    assert (
        bool(
            review_measure(
                "capital_adequacy",
                claim,
                cet1_capital=60,
                tier1_capital=80,
                total_capital=100,
                risk_weighted_assets=1000,
                unit="亿元",
            )
        )
        is wrong
    )


@pytest.mark.parametrize(
    "claim,wrong",
    [
        ("2026年内披露的2025年年报最晚2026-04-30", False),
        ("2026年内披露的2025年年报最晚2027-04-30", True),
        ("2026年度年报最晚2026-04-30", True),
        ("2026年度年报最晚2027-04-30", False),
    ],
)
def test_period(claim, wrong):
    assert (
        bool(
            review_measure(
                "deadline", claim, deadline_type="periodic_report", fiscal_year=2026
            )
        )
        is wrong
    )
