"""One decision, actual published-article text, exact direction and bounded intent."""

import json
import re
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from app.agent.calculator import CalculateArguments, calculate_regulatory_ratio
from app.agent.regulatory_decisions import parse_case
from app.agent.regulatory_evidence import BANK, FUND, INSURANCE, RISK
from app.rag.parsing.parameters import ParseRequest
from app.services.document_parsing import parse_document

ROOT = Path(__file__).resolve().parents[2]
QUESTIONS = {
    row["id"]: row["question"]
    for row in map(
        json.loads,
        (ROOT / "backend/eval/finoracle_pareto.jsonl")
        .read_text(encoding="utf8")
        .splitlines(),
    )
}


@pytest.fixture(scope="module")
def corpus():
    result = {}
    for document, code, version, start in (
        (BANK, "B02", "2023年发布", "2024-01-01"),
        (RISK, "B04", "2023年发布", "2023-07-01"),
        (INSURANCE, "I02", "2021年发布", "2021-03-01"),
        (FUND, "S05", "2015年修正", "2015-04-24"),
    ):
        path = next((ROOT / "data/regulations").glob(code + "_*.md"))
        parsed = parse_document(
            path, ParseRequest(ocr="none", max_chunk_chars=800, chunk_overlap=100)
        )
        for chunk in parsed.chunks:
            result[document, chunk.article] = dict(
                id=f"e{len(result):016x}",
                document=document,
                document_id=code,
                article=chunk.article,
                version=version,
                version_id=code + "-1",
                effective_date=start,
                content=chunk.content,
                validity_status="effective",
                truncated=False,
            )
    return result


def decide(question, corpus):
    case = parse_case(question)
    assert case
    sources = {corpus[key]["id"]: corpus[key] for key in case.basis}
    decision = case.bind(sources, date(2026, 10, 1))
    assert decision
    md = decision.markdown()
    assert md.startswith(f"**{decision.title}**")
    assert set(re.findall(r"\[\[(.*?)\]\]", md)) == sources.keys()
    assert len(decision.metrics) <= 4
    assert (
        type(decision).model_validate_json(decision.model_dump_json()).markdown() == md
    )
    return decision


@pytest.mark.parametrize(
    "key,title,detail",
    [
        ("H01", "不满足最低杠杆率要求", "资本缺口0.6亿元"),
        ("H02", "首次达到开会门槛；表决未通过", "还差10000票"),
        ("H03", "至少归为可疑类", "不能据此推算实际回收金额"),
        ("H04", "满足最低杠杆率要求；一级资本充足率不满足最低要求", "-0.2个百分点"),
        ("H06", "属于第二档", "增加8亿元"),
        ("H07", "偿付能力达标；属于重点核查对象", "59.999%"),
        ("H08", "首次未达到开会门槛", "可以、并非必须"),
        (
            "H09",
            "暂时无法确定所属机构档次；若适用第三十条，满足最低杠杆率要求",
            "差额0亿元",
        ),
        ("H10", "至少归为可疑类", "90%以上均含本数"),
        ("H12", "首次未达到开会门槛，重开达到三分之一的门槛；表决通过", "恰好达到门槛"),
        ("H13", "偿付能力不达标；不触发重点核查", "120%"),
    ],
)
def test_paired_live_questions(corpus, key, title, detail):
    result = decide(QUESTIONS[key], corpus)
    assert title in result.title and detail in result.markdown()


@pytest.mark.parametrize(
    "patch",
    [
        {"article": "第二十条"},
        {"version_id": "other"},
        {"document_id": "other"},
        {"version": "2012年发布"},
        {"effective_date": "2025-01-01"},
        {"validity_status": "repealed"},
        {"validity_status": "unknown"},
        {"date_status_conflict": True},
        {"truncated": True},
        {"content": "第三十条 不得低于4%。"},
        {"id": "e0000000000000000"},
        {"requested_version_found": False},
    ],
)
def test_no_regulatory_decision_from_incomplete_or_unverified_articles(corpus, patch):
    case = parse_case(QUESTIONS["H01"])
    sources = {corpus[key]["id"]: corpus[key] for key in case.basis}
    assert case.bind(sources, date(2023, 12, 31)) is None
    alias, original = sources.popitem()
    assert case.bind(sources) is None
    sources[alias] = original | patch
    assert case.bind(sources) is None


@pytest.mark.parametrize(
    "assets,overseas,tier",
    [
        (5000, None, "第一档"),
        (4999, None, "暂时无法确定"),
        (600, None, "暂时无法确定"),
        (3000, 300, "第一档"),
        (3001, 300, "第二档"),
        (2990, 299, "第二档"),
        (100, 0, "第二档"),
        (99, 1, "第二档"),
        (99, 0, "第三档"),
        (99, None, "暂时无法确定"),
    ],
)
def test_tier_alternatives_and_missing_is_not_zero(corpus, assets, overseas, tier):
    q = f"某商业银行并表调整后表内外资产余额{assets}亿元，"
    if overseas is not None:
        q += f"境外债权债务余额{overseas}亿元，"
    decision = decide(q + "属于哪档？", corpus)
    assert tier in decision.title
    assert (decision.status == "条件不足") == (overseas is None and assets < 5000)


@pytest.mark.parametrize(
    "capital,status,difference",
    [
        ("3.99999999999999999", "不满足", "-0.00000000000000001亿元"),
        ("4", "满足", "0亿元"),
        ("4.001", "满足", "0.001亿元"),
    ],
)
def test_leverage_measures_fixed_denominator_and_signed_amount(
    corpus, capital, status, difference
):
    decision = decide(
        f"银行一级资本净额{capital}亿，调整后表内外资产100亿，最低杠杆率达标吗？",
        corpus,
    )
    assert decision.status == decision.comparisons[0].status == status
    assert decision.comparisons[1].difference == difference
    assert ("缺口" in decision.markdown()) == (status == "不满足")


@pytest.mark.parametrize(
    "days,loss,floor",
    [
        (0, "49.99999999999999999", "次级类"),
        (90, "50", "可疑类"),
        (270, "49", "次级类"),
        (271, "49", "可疑类"),
        (360, "89.99999999999999999", "可疑类"),
        (360, "90", "损失类"),
        (361, "0", "损失类"),
    ],
)
def test_credit_loss_thresholds_do_not_round_or_override_overdue(
    corpus, days, loss, floor
):
    result = calculate_regulatory_ratio(
        CalculateArguments(
            kind="overdue_classification",
            overdue_days=days,
            expected_loss_pct=loss,
            credit_impaired=True,
        )
    )
    assert result["classification_floor"] == floor
    assert Decimal(str(json.loads(json.dumps(result))["expected_loss_pct"])) == Decimal(
        loss
    )
    decision = decide(
        f"贷款逾期{days}天，已发生信用减值，预期信用损失占账面余额{loss}%，最低哪类？",
        corpus,
    )
    assert decision.title.startswith(
        ("应归为" if floor == "损失类" else "至少归为") + floor
    )
    assert decision.comparisons[-1].actual == decision.comparisons[-2].actual


def test_missing_impairment_and_wrong_denominator(corpus):
    for prefix in ("", "信用减值未确认，", "未发生信用减值，"):
        decision = decide(prefix + "预期信用损失占账面余额95%，最低哪类？", corpus)
        assert decision.status == "条件不足" and "损失类" not in decision.title
    result = decide(
        "贷款逾期300天，已经信用减值。预期信用损失占抵押物估值92%、占该贷款账面余额47%。最低哪类？",
        corpus,
    )
    assert "可疑类" in result.title and result.comparisons[-1].actual == "47%"


@pytest.mark.parametrize(
    "core,actual,minimum,review",
    [
        ("5404319552844595", "10808639105689191", "9007199254740992", True),
        ("59.999999999999999", "120", "100", True),
        ("60", "120", "100", False),
        ("60", "119.99999999999999", "100", True),
    ],
)
def test_review_is_not_the_qualification_floor(corpus, core, actual, minimum, review):
    result = decide(
        f"保险公司核心资本{core}亿元，实际资本{actual}亿元，最低资本{minimum}亿元，风险综合评级B，是否达标？",
        corpus,
    )
    assert result.status == "满足"
    assert ("属于重点核查对象" in result.title) == review
    assert result.comparisons[0].actual == result.comparisons[3].actual
    assert result.comparisons[1].actual == result.comparisons[4].actual


def test_unknown_rating_missing_ratio_and_known_failure(corpus):
    result = decide("保险公司核心偿付能力充足率60%，是否达标？", corpus)
    assert result.status == "条件不足" and "重点核查条件待核" in result.title
    result = decide("保险公司综合偿付能力充足率99%，是否达标？", corpus)
    assert result.status == "不满足" and "属于重点核查对象" in result.title


@pytest.mark.parametrize(
    "matter,votes,outcome",
    [
        ("普通决议", 5, "表决通过"),
        ("更换管理人", 6, "表决未通过"),
        ("转换基金的运作方式", 7, "表决通过"),
        ("提前终止基金合同", 7, "表决通过"),
    ],
)
def test_votes_are_counted_against_attendance_and_rounded_up(
    corpus, matter, votes, outcome
):
    decision = decide(
        f"公募基金共20份，首次出席10份，{matter}{votes}票赞成，能否通过？", corpus
    )
    assert outcome in decision.title
    assert decision.comparisons[-1].threshold == (
        "5票" if matter == "普通决议" else "7票"
    )


@pytest.mark.parametrize(
    "question",
    [
        QUESTIONS["H01"].replace("一级资本净额", "核心一级资本净额"),
        QUESTIONS["H01"].replace("调整后表内外资产余额", "风险加权资产"),
        QUESTIONS["H01"].replace("第二档", "第三档"),
        QUESTIONS["H01"].replace("35.8亿", "-35.8亿"),
        QUESTIONS["H01"].replace("910亿元", "0亿元"),
        QUESTIONS["H01"] + "另外按旧版比较。",
        QUESTIONS["H01"] + "如果按第一档呢？",
        QUESTIONS["H01"].replace("资本管理办法", "资本管理办法（试行）"),
        QUESTIONS["H07"] + "还要采取哪些监管措施？",
        QUESTIONS["H07"] + "实际资本300亿元。",
        QUESTIONS["H07"].replace("《保险公司偿付能力管理规定》", "《保险法》"),
        QUESTIONS["H07"].replace("评级B", "评级BB或C"),
        QUESTIONS["H07"].replace("200亿元", "200万元"),
        QUESTIONS["H12"].replace("五个月", "两个月"),
        QUESTIONS["H12"].replace("原提案", "新提案"),
        QUESTIONS["H12"].replace("700万", "800万"),
        QUESTIONS["H12"].replace("340万票", "511万票"),
        QUESTIONS["H02"].replace("投赞成票", "投反对票"),
        QUESTIONS["H02"].replace("公募", "私募"),
        QUESTIONS["H03"].replace("已发生", "是否已发生"),
        QUESTIONS["H03"].replace("50%", "101%"),
        "商业银行贷款逾期3天，最低哪类？",
        "贷款逾期89天，债务人已破产，最低哪类？",
        "某银行调整后表内外资产80亿元，一级资本净额5亿元，机构档次和杠杆率是否达标？",
        "按此前的数字重新算一下。",
        "2020年保险公司核心偿付能力充足率50%，达标吗？",
    ],
)
def test_outside_closed_grammar_returns_to_react(question):
    assert parse_case(question) is None


def checks(decision):
    # Nonsequential numbers ensure article identity, not citation order, binds.
    numbers = {a: 19 - i for i, a in enumerate(decision.basis.references.values())}
    result = decision.checks(numbers)
    assert result and all(
        c.citations and set(c.citations) <= set(numbers.values()) for c in result
    )
    assert result == type(decision).model_validate_json(
        decision.model_dump_json()
    ).checks(numbers)
    return result


def test_qualification_and_review_have_independent_support_and_missing_inputs(corpus):
    for case, floor, review in (
        ("H07", "偿付能力达标", "属于重点核查对象"),
        ("H13", "偿付能力不达标", "不触发重点核查"),
    ):
        a, b = checks(decide(QUESTIONS[case], corpus))
        assert (a.subject, b.subject) == (floor, review)
        assert a.state == b.state == "verified"
        assert a.citations == [18, 19] and b.citations == [17, 19]
        assert "同时" in a.detail and "低于60%或" in b.detail
    a, b = checks(decide("保险公司核心充足率55%，是否达标？", corpus))
    assert a.state == "insufficient" and "综合偿付能力充足率、风险综合评级" in a.detail
    assert b.state == "verified" and b.subject == "属于重点核查对象"
    a, b = checks(decide("保险公司核心充足率60%，是否达标？", corpus))
    assert a.state == b.state == "insufficient"
    assert "综合偿付能力充足率" in b.detail and "评级" not in b.detail
    a, b = checks(decide("保险公司综合充足率99%，是否达标？", corpus))
    assert a.state == b.state == "verified"
    assert a.subject == "偿付能力不达标" and b.subject == "属于重点核查对象"


def test_leverage_binds_to_current_numbers_not_previous_answer(corpus):
    d = decide(QUESTIONS["H01"], corpus)
    (check,) = checks(d)
    assert check.citations == [17, 19, 18]
    assert check.subject == "不满足最低杠杆率要求" and check.state == "verified"
    assert all(
        v in check.detail for v in ("3.9341%", "4%", "资本缺口0.6亿元", "分母固定")
    )
    assert (
        d.checks({}) == []
        and d.checks(dict.fromkeys(d.basis.references.values(), 1)) == []
    )
    leverage, capital = checks(decide(QUESTIONS["H04"], corpus))
    assert leverage.state == capital.state == "verified"
    assert leverage.citations[0] == 16 and capital.citations[0] == 17
    assert "风险加权资产" in capital.detail and "-0.2个百分点" in capital.detail
    tier, conditional = checks(decide(QUESTIONS["H09"], corpus))
    assert tier.state == "insufficient" and "境外债权债务余额" in tier.detail
    assert conditional.state == "verified" and conditional.subject.startswith("若适用")
    assert "差额0亿元" in conditional.detail


@pytest.mark.parametrize(
    "matter,threshold", [("普通决议", "5票"), ("更换管理人", "7票")]
)
@pytest.mark.parametrize("missing", ["", "赞成票数未知，", "未提供赞成票数，"])
def test_missing_votes_are_not_zero_and_do_not_invalidate_quorum(
    corpus, matter, threshold, missing
):
    question = f"公募基金共20份，首次出席10份，{matter}，{missing}能否开会，能否通过？"
    d = decide(question, corpus)
    opening, vote = checks(d)
    assert opening.state == "verified" and opening.citations == [18]
    assert vote.state == "insufficient" and vote.citations == [18, 19]
    assert threshold in vote.detail and "补充赞成票数" in vote.detail
    assert d.comparisons[-1].actual == "未提供" and d.comparisons[-1].difference is None
    assert "表决未通过" not in d.markdown() and "缺票" not in dict(d.metrics)


def test_fund_does_not_infer_matter_or_read_shortfall_as_votes(corpus):
    prefix = "公募基金共20份，首次出席10份，"
    _, missing = checks(decide(prefix + "6票赞成，能否通过？", corpus))
    assert missing.state == "insufficient" and "审议事项" in missing.detail
    assert "补充赞成票" not in missing.detail
    assert parse_case(prefix + "普通决议，赞成票还差2票，能否通过？") is None
    assert parse_case(prefix + "普通决议，还差2票赞成，能否通过？") is None
    _, zero = checks(decide(prefix + "普通决议，0票赞成，能否通过？", corpus))
    assert zero.state == "verified" and "还差5票" in zero.detail
    _, failed = checks(decide(QUESTIONS["H02"], corpus))
    assert failed.state == "verified" and "还差10000票" in failed.detail
    _, permission = checks(decide(QUESTIONS["H08"], corpus))
    assert "并非必须" in permission.detail
    first, reopened, vote = checks(decide(QUESTIONS["H12"], corpus))
    assert "未达到" in first.subject and "重开达到" in reopened.subject
    assert vote.subject == "表决通过" and "恰好达到" in vote.detail


def test_risk_floor_and_missing_precondition_are_separate(corpus):
    floor, recovery = checks(decide(QUESTIONS["H03"], corpus))
    assert floor.state == "verified" and "可疑类" in floor.subject
    assert recovery.state == "insufficient" and "实际回收金额" in recovery.subject
    floor, incomplete = checks(decide("贷款已发生信用减值，最低哪类？", corpus))
    assert floor.state == "verified" and floor.citations == [18]
    assert incomplete.state == "insufficient" and "账面余额" in incomplete.detail
    floor, incomplete = checks(
        decide(
            "贷款逾期300天，信用减值未确认，预期信用损失占账面余额90%，最低哪类？",
            corpus,
        )
    )
    assert floor.state == "verified" and "可疑类" in floor.subject
    assert (
        incomplete.state == "insufficient" and "是否已发生信用减值" in incomplete.detail
    )
    (boundary,) = checks(
        decide(QUESTIONS["H10"].replace("89.8%", "89.999999999999999%"), corpus)
    )
    assert boundary.state == "verified" and "可疑类" in boundary.subject
    assert "89.999999999999999%" in boundary.detail and "超过360天" in boundary.detail
    assert boundary.citations == [17, 16]
