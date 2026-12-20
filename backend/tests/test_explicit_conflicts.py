"""Constructed paired examples, not facts about actual institutions."""

import pytest

from app.agent.explicit_conflicts import explicit_conflict


@pytest.mark.parametrize(
    "source,claim,subject",
    [
        (
            "银行可以申请续期。银行应当留存凭证。",
            "银行必须申请续期。",
            "授权与强制义务",
        ),
        (
            "银行不得收取费用，但支付服务除外。",
            "银行对支付服务一律不得收取费用。",
            "禁止性规定的例外",
        ),
        (
            "核心一级资本充足率不得低于5%，一级资本充足率不得低于6%。",
            "核心一级资本充足率不得低于6%。",
            "核心一级资本充足率最低线",
        ),
        (
            "（一）核心一级资本充足率不得低于5%；（二）一级资本充足率不得低于6%。",
            "一级资本充足率最低要求为5%。",
            "一级资本充足率最低线",
        ),
        ("门槛为100万元。", "门槛为100亿元。", "门槛金额"),
        ("单笔限额为0.1亿元。", "单笔限额为100万元。", "单笔限额金额"),
    ],
)
def test_negative_only_bound_mismatch(source, claim, subject):
    conflict = explicit_conflict(claim, "第六条 " + source)
    assert conflict and conflict[0] == subject


@pytest.mark.parametrize(
    "source,claim",
    [
        ("银行可以申请续期。银行应当留存凭证。", "银行应当留存凭证。"),
        ("银行可以申请续期。银行应当留存凭证。", "银行并非必须申请续期。"),
        ("银行可以申请续期。符合上述条件则必须申请续期。", "银行必须申请续期。"),
        ("银行不得收取费用，但支付服务除外。", "银行对其他服务一律不得收取费用。"),
        (
            "银行不得收取费用，但支付服务除外。",
            "不能认定银行对支付服务一律不得收取费用。",
        ),
        (
            "核心一级资本充足率不得低于5%，一级资本充足率不得低于6%。",
            "一级资本充足率不得低于6%。",
        ),
        ("第一档，杠杆率不得低于4%。第二档，杠杆率不得低于5%。", "杠杆率不得低于5%。"),
        ("门槛为10000万元。", "门槛为1亿元。"),
        ("单日限额为100万元。", "单笔限额为1亿元。"),
        ("门槛为100万元。", "门槛为" + "9" * 5000 + "亿元。"),
    ],
)
def test_no_implicit_pass_or_false_conflict(source, claim):
    assert explicit_conflict(claim, source) is None
