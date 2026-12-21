"""Regression for bounded, negative-only literal checks, with real delivery."""

import pytest

from app.agent.explicit_conflicts import (
    card_floor_conflict,
    coverage_gap,
    explicit_conflict,
)
from tests.test_claim_review import BANK, INSURANCE, reference, run
from tests.test_claim_review import corpus as corpus


def deliver(draft, source):
    return run("请说明这一条的监管要求。", draft, [source])


def test_clause_leads_are_bound_to_the_named_article(corpus):
    source = corpus[BANK, "第二十六条"]
    for draft in (
        "据《商业银行资本管理办法》第二十六条，核心一级资本充足率的最低标准是6%。",
        "第二十六条规定，核心一级资本充足率必须高于5%。",
        "最低要求如下：核心一级资本充足率6%、一级资本充足率5%、资本充足率8%。",
        "核心一级资本充足率≥6%；一级资本充足率≥5%。",
    ):
        result = deliver(draft + "@", source)
        assert draft not in result.answer and result.status == "partial"
        assert result.checks[0].citations == [1]
    assert not explicit_conflict(
        "据《其他办法》第二十六条，核心一级资本充足率的最低标准是6%。",
        source.content,
        document=BANK,
    )
    assert not explicit_conflict(
        "实际值如下：核心一级资本充足率6%、一级资本充足率5%。", source.content
    )


def test_partial_list_only_withdraws_incorrect_floor_and_keeps_reference(corpus):
    source = corpus[BANK, "第二十六条"]
    draft = "- 核心一级资本充足率的最低标准是6%。@\n- 一级资本充足率必须不低于6%。@"
    result = deliver(draft, source)
    assert result.status == "partial" and not result.verified
    assert "标准是6%" not in result.answer and "≥5%" in result.answer
    assert "- 一级资本充足率必须不低于6%。[1]" in result.answer
    assert result.evidence_review.state == "needs_review"
    assert [(c.state, c.citations) for c in result.checks] == [("conflict", [1])]
    assert result.citations[0].version.id == source.version.id


def test_withhold_wrong_condition_not_its_correct_complement(corpus):
    source = corpus[INSURANCE, "第八条"]
    items = "核心偿付能力充足率不低于50%、综合偿付能力充足率不低于100%、风险综合评级在B类及以上，"
    bad = deliver(items + "满足其中任一项即达标。@", source)
    assert "满足其中任一项" not in bad.answer and bad.status == "partial"
    assert bad.checks[0].subject == "条件关系" and bad.checks[0].citations == [1]
    correct = items + "不符合其中任意一项即为不达标。"
    good = deliver(correct + "@", source)
    assert correct in good.answer and good.status == "answered" and not good.checks


@pytest.mark.parametrize(
    "label, value, reject",
    [
        ("甲占比下限", "１２．５０％", False),
        ("甲占比下限", "7%", True),
        ("乙比率", "12.5%", True),
        ("甲占比上限", "12.5%", True),
        ("甲占比", ">12.5%", True),
        ("乙比率", "≥7%", True),
        ("乙比率最高标准", "≤7%", False),
        ("乙比率", "≤7.00%", False),
    ],
)
def test_named_card_and_table_do_not_reassign_source_values(label, value, reject):
    source = "第五条 甲占比不得低于12.5%，乙比率不得高于7%。"
    assert card_floor_conflict(label, value, source) is reject


@pytest.mark.parametrize(
    "draft",
    [
        "职工占比、独立董事占比的最低要求分别为50%、10%。",
        "独立董事占比和职工占比的最低标准分别是10.00%和50%。",
        "独立董事占比的最低标准是10%。",
        "职工占比必须高于10%。",
        "职工占比不高于10%。",
    ],
)
def test_bind_order_operator_and_labels_instead_of_value_set(draft):
    source = "第四条 本章最低要求：（一）职工占比不得低于10%；（二）独立董事占比不得低于50%。"
    assert explicit_conflict(draft, source)


@pytest.mark.parametrize(
    "draft,source",
    [
        ("会员占比高于12%。", "会员占比不得低于12%。"),
        ("申请人必须申请复核。", "申请人可以申请复核材料延期。"),
        ("若会员占比高于12%，则需重新计算。", "会员占比不得低于12%。"),
        ("上年会员占比高于12%。", "会员占比不得低于12%。"),
        ("会员占比最低为20%。", "会员占比不低于12%。第二档，会员占比不低于20%。"),
        ("会员占比最低为20%。", "会员占比不低于12%。会员占比不低于20%。"),
        ("甲占比和乙占比的最低值分别为20%。", "甲占比不低于12%。乙占比不低于20%。"),
        ("“会员占比高于12%”是错误说法。", "会员占比不得低于12%。"),
        ("会员占比必须高于12%。", "非会员占比不得低于12%。"),
        ("会员占比必须高于12%。", "会员占比不得低于12%，但试点机构除外。"),
        (
            "甲占比和乙占比的最低值分别为12%和20%。",
            "甲占比不低于12%。乙占比不低于20%。",
        ),
        ("总额最低要求为" + "8" * 10000 + "%", "甲占比不低于12%。"),
        ("申请人必须完成备案。", "申请人可以完成备案。有关情形下必须完成备案。"),
        ("承办人必须完成备案。", "申请人可以完成备案。"),
        ("本次申请金额达到100万元（含）。", "申请金额超过100万元。"),
        ("申请金额达到100万元（含）是门槛。", "申请金额不得超过100万元。"),
        ("申请金额达到100万元（含）是门槛。", "合同金额超过100万元。"),
        ("达到门槛，申请人无需提交附加材料。", "申请人可以提交附加材料。"),
    ],
)
def test_no_cross_actor_no_hypothetical_no_inference(draft, source):
    assert explicit_conflict(draft, source) is None


@pytest.mark.parametrize(
    "source,draft,subject",
    [
        ("公司不得收费，但技术服务除外。", "公司均不得收费。", "禁止性规定的例外"),
        (
            "符合以下任意一项要求的，为合格：（一）到场；（二）委托。",
            "到场、委托，必须同时满足才合格。",
            "条件关系",
        ),
        (
            "未能按时到场的，申请人可以在下月内，就原申请事项申请复查。",
            "未到场，申请人必须按原申请事项申请复查。",
            "授权与强制义务",
        ),
        (
            "申请金额超过100万元。",
            "申报条件是申请金额达到100万元（含）。",
            "门槛是否含本数",
        ),
        (
            "机构应当自合同生效之日起8个工作日内备案。",
            "机构应当自合同生效之日起8日内备案。",
            "期限与单位",
        ),
    ],
)
def test_vary_actor_action_unit_and_exception(source, draft, subject):
    issue = explicit_conflict(draft, source)
    assert issue and issue[0] == subject


def test_missing_subquestion_does_not_invent_or_dismiss_amounts(corpus):
    result = deliver("应当罚款100万元。@", corpus[BANK, "第二十六条"])
    assert result.status == "partial" and "100万元" not in result.answer
    assert result.checks[0].state == "insufficient"
    assert (
        coverage_gap("罚款金额是多少？", "可处三万元以下处罚。", "可处三万元以下处罚。")
        is None
    )
    assert coverage_gap("罚款金额是多少？", "本条未列明金额。", "未说明。") is None


def test_cited_edition_is_not_the_effective_year():
    source = reference(
        1, "行业规定", "第五条", "第五条 机构应当履行备案义务。", "2021年修订"
    )
    good = "根据《行业规定》（2021年修订，2024年施行）第五条，机构应当履行备案义务。"
    result = deliver(good + "@", source)
    assert good in result.answer and not result.checks
    bad = "据《行业规定》2017年修订版第五条，机构应当履行备案义务。"
    result = deliver(bad + "@", source)
    assert result.status == "partial" and bad not in result.answer
    assert result.checks[0].subject == "制度版本"
    assert not explicit_conflict(
        bad, source.content, version="2021年修订", document="其他规定"
    )


@pytest.mark.parametrize(
    "label,question,draft,subject",
    [
        (
            "第二十六条",
            "请列明最低要求。",
            "三项指标全部满足就代表该行完全合规。",
            "适用范围",
        ),
        (
            "第三十条",
            "还需要满足哪些要求？",
            "系统重要性银行达到4%后无需再满足附加杠杆率要求。",
            "附加条件",
        ),
    ],
)
def test_unsupported_generalization_is_insufficient_not_verified(
    corpus, label, question, draft, subject
):
    result = run(question, draft + "@", [corpus[BANK, label]])
    assert result.status == "partial" and draft not in result.answer
    assert result.evidence_review.state == "needs_review" and not result.verified
    assert [(c.subject, c.state, c.citations) for c in result.checks] == [
        (subject, "insufficient", [1])
    ]


@pytest.mark.parametrize(
    "label,question,draft,missing",
    [
        (
            "第三十条",
            "对系统重要性银行的杠杆率有何要求？",
            "商业银行的杠杆率不得低于4%。",
            "附加杠杆率",
        ),
        (
            "第二十六条",
            "资本充足率下限和违规罚款金额是多少？",
            "资本充足率不得低于8%。",
            "罚款",
        ),
    ],
)
def test_explicit_secondary_gap_keeps_the_supported_clause(
    corpus, label, question, draft, missing
):
    source = corpus[BANK, label]
    result = run(question, draft + "@", [source])
    assert result.status == "partial" and draft + "[1]" in result.answer
    assert missing in result.answer and missing in result.checks[0].detail
    assert result.checks[0].state == "insufficient" and result.checks[0].citations == [
        1
    ]
    assert result.evidence_review.state == "needs_review"
    assert coverage_gap("仅问一般最低要求。", draft, source.content) is None
    assert (
        coverage_gap(question, draft + f"{missing}另查原文。", source.content) is None
    )
