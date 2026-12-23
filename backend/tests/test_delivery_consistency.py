"""Paired final-delivery checks; no model, retrieval service or live session."""

import json

import pytest

from app.agent.claim_review import contradictions
from tests.test_claim_review import reference, run
from tests.test_evidence_delivery import replay as replay


def answer(text, article):
    return run("请逐项说明规则", text, [reference(1, "甲办法", "第六条", article)])


@pytest.mark.parametrize(
    "phrase",
    [
        "不得低于4%**（最低要求，不含等于）",
        "≥ ４％（不含本数）",
        ">=4.00%（不包括等号）",
        "至少4%，但不含等于",
    ],
)
def test_inclusive_floor_excluding_equality_only_removes_affected_item(phrase):
    source = "第六条 杠杆率不得低于4%。系统重要性银行还应满足附加要求。"
    result = answer(
        f"- 杠杆率**{phrase}。@\n- 系统重要性银行还应满足附加要求。@", source
    )
    assert result.status == "partial"
    assert phrase not in result.answer and "还应满足附加要求。[1]" in result.answer
    assert [(c.state, c.citations) for c in result.checks] == [("conflict", [1])]
    assert result.evidence_review.state == "needs_review"


@pytest.mark.parametrize(
    "claim",
    [
        "杠杆率不得低于4%（含等于）。",
        "“杠杆率不得低于4%（不含等于）”是错误说法。",
        "杠杆率不得低于4%（不含附加要求）。",
    ],
)
def test_floor_qualified_or_quoted_is_not_a_conflict(claim):
    result = answer(claim + "@", "第六条 杠杆率不得低于4%。")
    assert claim in result.answer and not result.checks


DEFINITION = (
    "保险公司须**同时**符合以下三项监管要求，才属于偿付能力达标公司@：\n\n"
    "1. 核心偿付能力充足率不低于50%；\n2. 综合偿付能力充足率不低于100%；\n"
    "3. 风险综合评级在B类及以上。\n\n"
    "三项要求须同时满足；不符合其中任意一项的，即为偿付能力不达标公司@。"
)


def test_complementary_definitions_preserve_every_condition_without_green_check():
    result = answer(DEFINITION, DEFINITION.replace("@", ""))
    assert result.status == "answered" and not result.checks
    assert all(
        x in result.answer for x in ["同时", "50%", "100%", "B类及以上", "任意一项"]
    )
    assert "相反判断" not in result.answer
    assert result.evidence_review.state == "needs_review"  # List itself has no markers.


def test_genuine_conflicts_still_detected_beside_general_rule():
    assert contradictions(
        DEFINITION + "该公司偿付能力达标。该公司偿付能力未达标。"
    ) == {"偿付能力"}
    assert contradictions(DEFINITION + "杠杆率达标。杠杆率不达标。") == {"杠杆率"}
    assert contradictions(
        "同时满足三项要求的，为偿付能力达标公司。同时满足三项要求的，为偿付能力不达标公司。"
    ) == {"偿付能力"}


def metrics(*pairs):
    payload = {"items": [{"label": label, "value": value} for label, value in pairs]}
    return "```ui:metric-cards\n" + json.dumps(payload, ensure_ascii=False) + "\n```"


def test_wrong_card_dropped_even_if_other_turn_evidence_has_its_percentage(replay):
    for rate in ("9%", "10%", "９％", "≥8%（不含本数）"):
        result = replay("第六条规定比例为8%。@1\n\n" + metrics(("比例", rate)))
        assert (
            "比例为8%。[1]" in result.answer and "ui:metric-cards" not in result.answer
        )
        assert result.status == "partial" and "指标卡" in result.answer
        assert result.evidence_review.state == "needs_review"
        assert [c.article for c in result.citations] == ["第六条"]


def test_card_cannot_reassign_rates_between_explicit_references(replay):
    draft = "比例为8%。@1\n\n比例为10%。@2\n\n"
    card = metrics(("甲@2", "8%"), ("乙@1", "10%"))
    assert "ui:metric-cards" not in replay(draft + card).answer
    valid = metrics(("甲@1", "8.00%"), ("乙@2", "10%"))
    assert "ui:metric-cards" in replay(draft + valid).answer


@pytest.mark.parametrize("first,second", [("6%", "5%"), ("≥6%", "≥5%"), (">5%", "≥6%")])
def test_card_cannot_swap_named_floors_with_same_set_of_numbers(first, second):
    body = (
        "核心一级资本充足率不得低于5%，一级资本充足率不得低于6%，资本充足率不得低于8%。"
    )
    source = "第六条 " + body
    wrong = metrics(
        ("核心一级", first), ("一级资本充足率", second), ("总资本充足率", "8%")
    )
    result = answer(body + "@\n\n" + wrong, source)
    assert result.status == "partial" and "ui:metric-cards" not in result.answer
    assert body + "[1]" in result.answer
    valid = metrics(
        ("核心一级", "≥5%"), ("一级资本充足率", "6%"), ("总资本充足率", "8.0%")
    )
    ok = answer(body + "@\n\n" + valid, source)
    assert valid in ok.answer and not ok.checks


@pytest.mark.parametrize(
    "value,accepted", [("37.5%", True), ("38%", False), ("≥37.5%", False)]
)
def test_recomputed_rate_card_is_bound_to_metric_and_cited_rule(value, accepted):
    ref = reference(1, "试算规定", "第三条", "第三条 回款率=回款额÷应收款，最低为60%。")
    draft = (
        "第三条规定回款率最低为60%。@\n\n- **回款率 = 3 ÷ 8 = 37.5%**，低于60%。\n\n"
    )
    question = "回款额3万元，应收款8万元，计算回款率"
    result = run(question, draft + metrics(("回款率", value)), [ref])
    assert ("ui:metric-cards" in result.answer) == accepted
    assert (
        "ui:metric-cards"
        not in run(question, draft + metrics(("其他比率", value)), [ref]).answer
    )
    assert (
        "ui:metric-cards"
        not in run(
            "回款额2万元，应收款8万元", draft + metrics(("回款率", value)), [ref]
        ).answer
    )


def test_auto_summary_uses_source_formulas_and_unambiguous_units():
    ref = reference(
        1,
        "周转办法",
        "第五条",
        "第五条 回款率=回款额÷应收款。现金占比率=(现金+存款)÷总额，最低为60%。",
    )
    draft = "依据第五条。@\n\n- 回款率=3万元÷8万元=37.5%\n- 现金占比率=(2万元+3万元)÷10万元=5万元÷10万元=50%"
    question = "回款额3万元，应收款8万元，现金2万元，存款3万元，总额10万元。"
    assert "ui:metric-cards" in run(question, draft, [ref]).answer
    for invalid in (
        question.replace("存款3万元", "存款3亿元"),
        question + "总额20万元",
        question.replace("应收款8万元", "应收款10万元"),
    ):
        assert "ui:metric-cards" not in run(invalid, draft, [ref]).answer
    assert (
        "ui:metric-cards"
        not in run(question, draft.replace("5万元÷", "4万元÷"), [ref]).answer
    )
