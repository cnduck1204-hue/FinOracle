"""Regressions from live QA turns: prevent false-positive wipes while preserving real catches."""

from decimal import Decimal

import pytest

from app.agent.calculator import CalculateArguments, calculate_regulatory_ratio
from app.agent.delivery import TurnEvidence, _source_warnings


def _solvency_ev():
    ev = TurnEvidence()
    ev.record(
        {
            "evidence": [
                {
                    "id": 23,
                    "document": "保险公司偿付能力管理规定",
                    "article": "第二十三条",
                    "content": "核心偿付能力充足率低于60%或综合偿付能力充足率低于120%的保险公司为重点核查对象。",
                },
                {
                    "id": 8,
                    "document": "保险公司偿付能力管理规定",
                    "article": "第八条",
                    "content": "核心偿付能力充足率不低于50%；综合偿付能力充足率不低于100%；风险综合评级在B类及以上。",
                },
            ]
        }
    )
    tool = calculate_regulatory_ratio(
        CalculateArguments(
            kind="solvency",
            core_capital=80,
            actual_capital=150,
            minimum_capital=100,
            risk_rating="B",
        )
    )
    ev.record(dict(tool, evidence_ids=[8, 23]))
    return ev


def test_generic_short_title_only_exempt_for_exact_single_suffix():
    # Allowed: single cited doc ending with exact noun 《规定》.
    ok = list(
        _source_warnings(
            "《规定》第二十三条",
            [{"document": "保险公司偿付能力管理规定", "article": "第二十三条", "content": "低于60%"}],
            widget=False,
        )
    )
    assert not ok

    # Still flagged: trial suffix （试行） or ambiguous multiple docs or mismatched noun.
    assert any(
        "制度名称不一致" in w
        for w in _source_warnings("《办法》", [{"document": "办法（试行）"}], widget=False)
    )
    assert any(
        "制度名称不一致" in w
        for w in _source_warnings(
            "《规定》",
            [{"document": "甲规定"}, {"document": "乙规定"}],
            widget=False,
        )
    )
    assert any(
        "制度名称不一致" in w
        for w in _source_warnings("《规定》", [{"document": "保险公司办法"}], widget=False)
    )


def test_hypothesis_question_values_allowed_without_weakening_wrong_numbers():
    source = {
        "document": "保险公司偿付能力管理规定",
        "article": "第八条",
        "content": "核心偿付能力充足率不低于50%。",
    }
    qvals = {(Decimal("61"), "%"), (Decimal("55"), "%"), (Decimal("46"), "%")}
    warnings = list(
        _source_warnings(
            "假设 Q1、Q2、Q3 核心偿付能力充足率为 61%、55%、46%，均低于或接近 50%",
            [source],
            widget=False,
            question_values=qvals,
        )
    )
    assert not warnings

    # A number not present in the question (62%) is still caught.
    bad = list(
        _source_warnings(
            "假设 Q1 核心偿付能力充足率为 62%",
            [source],
            widget=False,
            question_values=qvals,
        )
    )
    assert any("62%" in w for w in bad)

    # A statutory floor claim is still checked against the article text, not question_values.
    bad_rule = list(
        _source_warnings(
            "假设监管底线不低于 61%",
            [source],
            widget=False,
            question_values=qvals,
        )
    )
    assert any("61%" in w for w in bad_rule)


def test_natural_solvency_result_restatement_passes_while_wrong_values_fail():
    ev = _solvency_ev()
    alias = ev.by_original[23]
    source = ev.sources[alias]
    facts = tuple(f for f in ev.calculations if f.basis == alias)

    good = list(
        _source_warnings(
            "第二十三条将核心偿付能力充足率低于60%或综合偿付能力充足率低于120%的公司列为重点核查对象；本公司两项分别 80%、150%，均高于重点核查线。",
            [source],
            widget=False,
            facts=facts,
        )
    )
    assert not good

    wrong = list(
        _source_warnings(
            "本公司两项分别 81%、150%",
            [source],
            widget=False,
            facts=facts,
        )
    )
    assert any("81%" in w for w in wrong)

    wrong_label = list(
        _source_warnings(
            "本公司核心偿付能力充足率达到 150%",
            [source],
            widget=False,
            facts=facts,
        )
    )
    assert any("150%" in w for w in wrong_label)

    # Genuine mis-attributed cross-regulation article stays caught.
    cross_doc = list(
        _source_warnings(
            "依据《企业会计准则第22号》第四十条",
            [{"document": "商业银行金融资产风险分类办法", "article": "第六条", "content": "分为五类。"}],
            widget=False,
        )
    )
    assert any("第四十条" in w for w in cross_doc)
    assert any("制度名称不一致" in w for w in cross_doc)


@pytest.mark.parametrize(
    "claim,expect_warning",
    [
        ("本笔贷款逾期95天，已超过90天。", False),
        ("本笔贷款逾期96天，已超过90天。", True),
    ],
)
def test_case_overdue_days_checked_against_question_values(claim, expect_warning):
    source = {
        "document": "商业银行金融资产风险分类办法",
        "article": "第十一条",
        "content": "第十一条 逾期超过90天。",
    }
    warnings = list(
        _source_warnings(
            claim,
            [source],
            widget=False,
            question_values={(Decimal("95"), "天")},
        )
    )
    assert bool(warnings) is expect_warning


def test_cross_article_values_and_sums_emit_soft_warnings_without_withdrawing():
    # Test directly at _source_warnings level for cross-article value, sum, and
    # multi-source permissive guard.
    a26 = {
        "document": "商业银行资本管理办法",
        "article": "第二十六条",
        "content": "核心一级资本充足率不得低于5%。一级资本充足率不得低于6%。资本充足率不得低于8%。",
    }
    a27 = {
        "document": "商业银行资本管理办法",
        "article": "第二十七条",
        "content": "储备资本要求为风险加权资产的2.5%，由核心一级资本来满足。",
    }
    a178 = {
        "document": "商业银行资本管理办法",
        "article": "第一百七十八条",
        "content": "商业银行应按照本办法披露资本充足率相关信息，误差阈值不超过1%。",
    }
    turn = {"a26": a26, "a27": a27, "a178": a178}

    # 8% attached to a178 (present in a26) still triggers unmatched check for safety,
    # while clarifying that it exists in other turn evidence (misplaced marker).
    w_cross = list(_source_warnings("资本充足率最低8%", [a178], widget=False, turn_sources=turn))
    assert len(w_cross) == 1
    assert "未匹配引用或测算结果" in w_cross[0]
    assert "见于本轮其他已取依据" in w_cross[0]

    # 7.5% attached to a27 (sum of 2.5% in a27 + 5% in a26) -> soft warning.
    w_sum = list(
        _source_warnings("叠加储备资本后核心一级合计为7.5%", [a27], widget=False, turn_sources=turn)
    )
    assert len(w_sum) == 1
    assert "叠加计算" in w_sum[0]
    assert "未匹配引用或测算结果" not in w_sum[0]

    # Cross-article entity hypothesis value ("Q3（46%）已跌破底线") passes cleanly.
    w_q3 = list(
        _source_warnings(
            "Q3（46%）已跌破底线，低于50%。",
            [{"document": "保险公司偿付能力管理规定", "article": "第八条", "content": "核心偿付能力充足率不低于50%。"}],
            widget=False,
            question_values={(Decimal("61"), "%"), (Decimal("55"), "%"), (Decimal("46"), "%")},
        )
    )
    assert not w_q3

    # Multi-source mixed citation with permissive second article does NOT trigger false conflict.
    s8 = {
        "document": "保险公司偿付能力管理规定",
        "article": "第八条",
        "content": "保险公司同时符合以下三项监管要求的，为偿付能力达标公司。",
    }
    s22 = {
        "document": "保险公司偿付能力管理规定",
        "article": "第二十二条",
        "content": "监管机构可以视情况采取核查措施。",
    }
    assert not list(
        _source_warnings("三项要求必须同时满足", [s8, s22], widget=False)
    )
    # Single permissive source still triggers conflict.
    assert any(
        "授权性表述" in w
        for w in _source_warnings("机构必须采取核查措施", [s22], widget=False)
    )
    # Truly invented percentage is still hard-flagged for withdrawal.
    invented = list(
        _source_warnings("资本充足率最低19%。", [a26], widget=False, turn_sources=turn)
    )
    assert any("未匹配引用或测算结果" in w for w in invented)


def test_cross_referenced_articles_in_source_content_are_allowed():
    # 外资银行管理条例第二十八条 explicitly cites 第九条、第十条、第十一条.
    src28 = {
        "document": "中华人民共和国外资银行管理条例",
        "article": "第二十八条",
        "content": "第二十八条 外商独资银行、中外合资银行变更股东的，变更后的股东应当符合本条例第九条、第十条或者第十一条关于股东的条件。",
    }
    ok = list(
        _source_warnings(
            "变更股东须满足第九条、第十条或者第十一条条件。", [src28], widget=False
        )
    )
    assert not ok

    # Unrelated article (e.g. 第四十条) not present in content is still caught.
    bad = list(
        _source_warnings("变更股东须满足第四十条条件。", [src28], widget=False)
    )
    assert any("第四十条" in w for w in bad)


def test_widget_ids_disambiguates_article_using_inline_doc_hint():
    from app.agent.delivery import _widget_ids

    ev = TurnEvidence(
        sources={
            "ins17": {
                "document": "中华人民共和国保险法",
                "article": "第十七条",
                "content": "第十七条 订立保险合同……",
            },
            "other17": {
                "document": "中华人民共和国反洗钱法",
                "article": "第十七条",
                "content": "第十七条 其他条文……",
            },
            "suit37": {
                "document": "金融机构产品适当性管理办法",
                "article": "第三十七条",
                "content": "第三十七条 适当性告知……",
            },
        }
    )
    md = '```ui:evidence-matrix\n{"columns":["A"],"rows":[{"dimension":"销售","cells":[{"status":"supported","note":"保险法第十七条、适当性管理办法第三十七条"}]}]}\n```'
    ids = _widget_ids(md, ev)
    assert "ins17" in ids
    assert "suit37" in ids
    assert "other17" not in ids


def test_capital_clause_scoping_min_gap_and_cited_pair_sum():
    a26 = {
        "id": 26,
        "document": "商业银行资本管理办法",
        "article": "第二十六条",
        "content": "核心一级资本充足率不得低于5%。一级资本充足率不得低于6%。资本充足率不得低于8%。",
    }
    a27 = {
        "id": 27,
        "document": "商业银行资本管理办法",
        "article": "第二十七条",
        "content": "商业银行应在最低资本要求的基础上计提储备资本。储备资本要求为风险加权资产的2.5%，由核心一级资本来满足。",
    }
    ev = TurnEvidence()
    ev.record({"evidence": [a26, a27]})
    tool = calculate_regulatory_ratio(
        CalculateArguments(
            kind="capital_adequacy",
            total_capital=7.4,
            risk_weighted_assets=100,
        )
    )
    ev.record(dict(tool, evidence_ids=[26, 27]))
    aliases = [ev.by_original[26], ev.by_original[27]]
    sources = [ev.sources[a] for a in aliases]
    facts = tuple(f for f in ev.calculations if f.basis in aliases)

    # 1) "不可只看合计" in an earlier clause must not poison 8% / 2.5%,
    #    and "储备资本后为 10.5%" must match combined = 10.5%.
    assert not list(
        _source_warnings(
            "口径提示（三道线由低到高，不可只看合计）：8% 为第二十六条最低资本要求；加 2.5% 储备资本后为 10.5%；",
            sources,
            widget=False,
            facts=facts,
        )
    )
    # 2) Parenthetical "（由核心一级资本满足）" must not override metric label for 10.5%.
    assert not list(
        _source_warnings(
            "资本充足率最低要求为 8%，在此基础上须计提风险加权资产 2.5% 的储备资本（由核心一级资本满足），合计 10.5%。",
            sources,
            widget=False,
            facts=facts,
        )
    )
    # 3) Minimum-capital shortfall ("缺口 0.6 个百分点") matches min_gap while wrong gap fails.
    assert not list(
        _source_warnings(
            "丙 7.4%：未达 8% 最低要求，缺口 0.6 个百分点",
            [sources[0]],
            widget=False,
            facts=facts,
            question_values={(Decimal("7.4"), "%")},
        )
    )
    bad_min_gap = list(
        _source_warnings(
            "丙 7.4%：未达 8% 最低要求，缺口 3.1 个百分点",
            [sources[0]],
            widget=False,
            facts=facts,
            question_values={(Decimal("7.4"), "%")},
        )
    )
    assert any("3.1" in w and "未匹配引用或测算结果" in w for w in bad_min_gap)

    # 4) Wrong combined value ("合计 11%") is still caught.
    bad_combined = list(
        _source_warnings(
            "资本充足率最低要求为 8%，加 2.5% 储备资本后为 11%。",
            sources,
            widget=False,
            facts=facts,
        )
    )
    assert any("11%" in w and "未匹配引用或测算结果" in w for w in bad_combined)

    # 5) Pairwise sum across two *distinct* cited sources downgrades to soft warning,
    #    whereas single-source self-addition (5% + 5% = 10%) stays hard-flagged.
    soft = list(
        _source_warnings(
            "满足 8% 最低要求，但低于 10.5%",
            sources,
            widget=False,
        )
    )
    assert len(soft) == 1
    assert "叠加计算" in soft[0]
    assert "未匹配引用或测算结果" not in soft[0]

    single_src_sum = list(
        _source_warnings(
            "低于 10%",
            [sources[0]],
            widget=False,
        )
    )
    assert any("未匹配引用或测算结果" in w for w in single_src_sum)

    # Statutory floor claims still stay hard-flagged even when two cited articles sum to it.
    floor_sum = list(
        _source_warnings(
            "资本充足率最低要求为 10.5%",
            sources,
            widget=False,
        )
    )
    assert any("未匹配引用或测算结果" in w for w in floor_sum)
