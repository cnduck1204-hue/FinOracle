"""Offline, final-delivery regression. Real repository articles, constructed drafts."""

import asyncio
import json
from datetime import date
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest

from app.agent.citations import CitationBuilder
from app.agent.claim_review import contradictions, review_question, version_review
from app.agent.context import ChatContext
from app.agent.delivery import TurnEvidence, deliver
from app.agent.regulatory_decisions import parse_case
from app.agent.regulatory_evidence import (
    BANK,
    BANK_LAW,
    FUND,
    INSURANCE,
    INSURANCE_LAW,
    RISK,
    WORKING_LOAN,
)
from app.rag.parsing.parameters import ParseRequest
from app.schemas.chat import ChatReference, ChatRequest, ChatResponse
from app.schemas.search import SearchDocument, SearchVersion
from app.services.document_parsing import parse_document

ROOT = Path(__file__).resolve().parents[2]
TODAY = date(2026, 12, 20)
QUESTIONS = {
    q["id"]: q["question"]
    for q in map(
        json.loads,
        (ROOT / "backend/eval/finoracle_pareto.jsonl")
        .read_text(encoding="utf8")
        .splitlines(),
    )
}
CROSS = "依据《中华人民共和国商业银行法》第三十九条和《商业银行资本管理办法》第二十六条，商业银行资本充足率最低要求是否一致？只核对总资本充足率，分别列明条文。"
FOLLOW = "接上题，同一部资本管理办法对一级资本充足率和核心一级资本充足率的最低要求分别是多少？仅引用上一题对应条款。"
CAPITAL = "某商业银行核心一级资本净额60亿元，一级资本净额80亿元，资本净额100亿元，风险加权资产1000亿元，请测算各级资本充足率，并判断是否同时满足最低资本要求和储备资本要求？"


def reference(
    key, name, article, content, edition=None, start="2024-07-01", number=None
):
    return ChatReference(
        chunk_id=key,
        document=SearchDocument(id=uuid4(), title=name, issuer=None),
        version=SearchVersion(
            id=uuid4(),
            document_number=number,
            version_note=edition,
            published_date=None,
            effective_date=start,
            validity_status="effective",
            source_url=None,
        ),
        chapter="",
        section="",
        article=article,
        heading="",
        content=content,
        page_start=None,
        page_end=None,
    )


@pytest.fixture(scope="module")
def corpus():
    result = {}
    for name, code, edition, start in [
        (BANK, "B02", "2023年发布", "2024-01-01"),
        (BANK_LAW, "B01", "2015年修正", "2015-10-01"),
        (FUND, "S05", "2015年修正", "2015-04-24"),
        (INSURANCE, "I02", "2021年发布", "2021-03-01"),
        (RISK, "B04", "2023年发布", "2023-07-01"),
        (INSURANCE_LAW, "I01", "2015年修正", "2015-04-24"),
    ]:
        path = next((ROOT / "data/regulations").glob(code + "_*.md"))
        parsed = parse_document(
            path, ParseRequest(ocr="none", max_chunk_chars=800, chunk_overlap=100)
        )
        doc_id, version_id = uuid4(), uuid4()
        for chunk in parsed.chunks:
            ref = reference(
                len(result) + 1, name, chunk.article, chunk.content, edition, start
            )
            ref.document.id, ref.version.id = doc_id, version_id
            result[name, chunk.article] = ref
    return result


def run(question, draft, refs, *, before_delivery=None, tool=None):
    context = ChatContext(as_of=TODAY)
    evidence = TurnEvidence()
    row = evidence.record({"evidence": context.add_evidence(refs)})
    if tool:
        evidence.record(tool)
    markers = "".join(f"[[{item['id']}]]" for item in row["evidence"])
    if before_delivery:
        before_delivery(refs)

    async def load(builder, ids):
        return {s.chunk_id: s for s in refs if s.chunk_id in ids}

    with patch.object(CitationBuilder, "load_sources", load):
        paragraphs, response = asyncio.run(
            deliver(
                draft.replace("@", markers),
                ChatRequest(question=question),
                context,
                evidence,
                None,
            )
        )
    assert response.answer == "\n\n".join(p.text for p in paragraphs)
    assert response.citations == [c for p in paragraphs for c in p.citations]
    assert response == ChatResponse.model_validate_json(response.model_dump_json())
    assert all("checks" not in p.model_dump() for p in paragraphs)
    assert all(
        c.citations and set(c.citations) <= {ref.number for ref in response.citations}
        for c in response.checks or []
        if c.state == "verified"
    )
    return response


@pytest.mark.parametrize(
    "key,draft,expected,absent",
    [
        (
            "H01",
            "## 杠杆率达标\n\n杠杆率达标，资本富余0.6亿元。@",
            "不满足最低杠杆率要求",
            "资本富余",
        ),
        (
            "H01",
            "## 杠杆率不达标\n\n杠杆率不达标。@\n\n最终杠杆率达标。",
            "资本缺口0.6亿元",
            "杠杆率达标",
        ),
        ("H02", "## 表决通过\n\n表决通过，无需补票。@", "还差10000票", "无需补票"),
        ("H03", "最低归为次级类。@", "至少归为可疑类", "最低归为次级类"),
        (
            "H07",
            "偿付能力达标，所以不属于重点核查对象。@",
            "属于重点核查对象",
            "不属于重点核查对象",
        ),
    ],
)
def test_correctness_and_consistency_are_independent(
    corpus, key, draft, expected, absent
):
    question = QUESTIONS[key]
    case = parse_case(question)
    response = run(question, draft, [corpus[item] for item in case.basis])
    assert expected in response.answer and absent not in response.answer
    assert response.checks and any(c.state == "verified" for c in response.checks)
    assert all(c.state != "conflict" for c in response.checks)
    if key == "H07":
        assert "偿付能力达标" in response.answer
        assert len(response.checks) == 2


def test_known_exception_and_advice_are_separate(corpus):
    source = corpus[INSURANCE_LAW, "第十六条"]
    result = run(QUESTIONS["H05"], "可据此拒赔。投保人必须提交医疗记录。@", [source])
    assert "不能以这次漏报" in result.answer and "必须提交" not in result.answer
    assert [c.state for c in result.checks] == ["verified", "unchecked"]
    assert "第六款" in result.checks[0].detail
    assert (
        review_question(QUESTIONS["H05"].replace("已清楚", "不清楚"), {}, TODAY) is None
    )


@pytest.mark.parametrize(
    "change", ["remove", "version", "effective", "content", "expiry", "repealed"]
)
def test_lost_or_changed_basis_preserves_other_claim(corpus, change):
    refs = [
        corpus[BANK_LAW, "第三十九条"].model_copy(deep=True),
        corpus[BANK, "第二十六条"],
    ]

    def modify(refs):
        if change == "remove":
            refs.pop(0)
        elif change == "version":
            refs[0].version.id = uuid4()
        elif change == "effective":
            refs[0].version.effective_date = date(2027, 1, 1)
        elif change == "content":
            refs[0].content += "矛盾条款"
        elif change == "expiry":
            refs[0].version.expiry_date = TODAY
        else:
            refs[0].version.validity_status = "repealed"

    result = run(CROSS, "两个都是9%。@", refs, before_delivery=modify)
    assert [c.state for c in result.checks] == ["insufficient", "verified"]
    assert (
        result.status == "partial"
        and "9%" not in result.answer
        and "不得低于8%" in result.answer
    )
    assert len(result.citations) == 1 and result.citations[0].article == "第二十六条"


def test_cross_and_follow_require_new_evidence(corpus):
    refs = [corpus[BANK_LAW, "第三十九条"], corpus[BANK, "第二十六条"]]
    cross = run(CROSS, "两部法的规定不一致。@", refs)
    assert "8%。**[1][2]" in cross.answer
    assert [c.citations for c in cross.checks] == [[1], [2]]
    assert run(FOLLOW, "同上。", []).checks[0].state == "insufficient"
    follow = run(FOLLOW, "两者都是6%。@", refs[1:])
    assert (
        "核心一级资本充足率不得低于5%" in follow.answer
        and "一级资本充足率不得低于6%" in follow.answer
    )
    assert [c.citations for c in follow.checks] == [[1], [1]]


def test_conflicting_tool_cannot_replace_exact_question(corpus):
    tool = {
        "widget_type": "ui:calculator",
        "widget": {
            "kind": "capital_adequacy",
            "inputs": {"cet1": 47, "tier1": 80, "rwa": 1000, "total": 100},
            "unit": "亿元",
            "buffer_pct": 2.5,
        },
    }
    result = run(
        CAPITAL,
        "全部达标。@",
        [corpus[BANK, a] for a in ["第二十六条", "第二十七条"]],
        tool=tool,
    )
    assert "ui:calculator" not in result.answer and "全部达标" not in result.answer
    assert "低于7.5%" in result.answer and "6%" in result.answer
    assert result.checks[-1].state == "conflict"


def test_working_loan_binds_main_and_supplement():
    # Published text normalized like the markdown corpus. The edition is
    # identified by order number; a similarly named edition is not enough.
    main = reference(
        1,
        WORKING_LOAN,
        "第三十条",
        "第三十条 具有以下情形之一的流动资金贷款，应采用贷款人受托支付方式：（一）与借款人新建立信贷业务关系且借款人信用状况一般；（二）支付对象明确且向借款人某一交易对象单笔支付金额超过一千万元人民币；（三）贷款人认定的其他情形。",
        number="国家金融监督管理总局令2024年第2号",
    )
    other = main.model_copy(
        update={
            "article": "第二十九条",
            "chunk_id": 2,
            "content": "第二十九条 贷款人应根据借款人的行业特征、经营规模、管理水平、信用状况等因素和贷款业务品种，合理约定贷款资金支付方式及贷款人受托支付的金额标准。",
        }
    )
    q = QUESTIONS["ULT-QA-01"]
    result = run(q, "一千万元以上必须受托支付。@", [main, other])
    assert [c.citations for c in result.checks] == [[1], [2]]
    assert "恰好一千万元不触发" in result.answer and "一千万元以上" not in result.answer
    main.version.document_number = "其他令"
    assert run(q, "必须支付。@", [main]).checks[0].state == "insufficient"


@pytest.mark.parametrize(
    "draft,withhold",
    [
        ("银行必须重新申请。@", True),
        ("银行可以重新申请。@", False),
        ("金额100万元以上。@", True),
        ("金额超过100万元。@", False),
        ("杠杆率未达标。@\n\n结论：杠杆率达标。", True),
        ("偿付能力达标，属于重点核查对象。@", False),
        ("表决未通过。@\n\n表决通过。", True),
        ("金额为300万元。@", True),
    ],
)
def test_open_ended_has_no_positive_check(draft, withhold):
    ref = reference(1, "甲办法", "第六条", "第六条 金额超过100万元，银行可以重新申请。")
    response = run("请详细分析", draft, [ref])
    assert bool(response.checks) == withhold
    assert not any(c.state == "verified" for c in response.checks or [])
    if withhold:
        assert draft.split("@")[0] not in response.answer
    else:
        assert draft.split("@")[0] in response.answer


def test_same_fact_disagreement_is_not_a_factual_or_legal_pass():
    assert contradictions("杠杆率达标。杠杆率达标。") == set()
    assert contradictions("杠杆率未达标。杠杆率达标。") == {"杠杆率"}
    assert contradictions("偿付能力达标，属于重点核查对象。") == set()
    assert contradictions("若杠杆率未达标。若杠杆率达标。") == set()


def test_wrong_comparison_years_fail_before_article_summary():
    result = version_review(QUESTIONS["ULT-QA-14"], {}, (), {})
    assert result.items[0][1] == "insufficient"
    assert "57" not in result.markdown


@pytest.mark.parametrize(
    "template",
    [
        "|名称|比例|\n|---|---|\n|甲|比例为7%。@|\n|乙|比例为8%。@|",
        "- 比例为7%。@\n- 比例为8%。@",
    ],
)
def test_single_mismatched_number_keeps_other_items(template):
    result = run(
        "比较两项", template, [reference(1, "甲办法", "第六条", "第六条 比例为8%。")]
    )
    assert "7%" not in result.answer and "8%。[1]" in result.answer
    assert len(result.checks) == 1 and result.checks[0].citations == [1]
    assert any("7%" in n for n in result.evidence_review.notes)


def test_inconsistent_heading_and_tail_are_both_withdrawn():
    result = run(
        "议案结果如何？",
        "## 议案通过\n\n其他条款。@\n\n最后表决未通过。",
        [reference(1, "甲办法", "第六条", "第六条 做其他规定。")],
    )
    assert "议案通过" not in result.answer and "表决未通过" not in result.answer
    assert "其他条款。[1]" in result.answer
    assert result.checks[0].state == "conflict"


def test_two_conflicting_current_versions_never_vote_for_a_claim(corpus):
    source = corpus[BANK, "第二十六条"]
    rival = source.model_copy(deep=True)
    rival.chunk_id = 9999
    rival.version.id = uuid4()
    rival.content = rival.content.replace("5%", "9%")
    result = run(FOLLOW, "核心一级资本充足率要求9%。@", [source, rival])
    assert "9%" not in result.answer
    assert [c.state for c in result.checks] == ["conflict"]
    assert result.checks[0].citations == [1, 2]
    assert "同时登记有效" in result.answer
    rival.version.validity_status = "repealed"
    # A historical source can prevent unique binding, not assert two live versions.
    result = run(FOLLOW, "核心一级资本充足率要求9%。@", [source, rival])
    assert result.checks[0].state == "insufficient"


def test_no_closed_rule_with_requested_old_period_or_extra_question(corpus):
    ref = corpus[BANK, "第二十六条"]
    for prefix in ["2020年，", "依旧版，", "若适用试行办法，"]:
        response = run(prefix + FOLLOW, "旧版另行核实。@", [ref])
        assert not response.checks and not response.verified


@pytest.mark.parametrize(
    "claim, conflict",
    [
        ("核心一级资本充足率不得低于6%", True),
        ("一级资本充足率最低要求为5%", True),
        ("核心一级资本充足率不得低于5.00%", False),
        ("一级资本充足率不得低于6%", False),
    ],
)
def test_open_question_cannot_borrow_sibling_minimum(corpus, claim, conflict):
    result = run("逐项解读", claim + "。@", [corpus[BANK, "第二十六条"]])
    assert bool(result.checks) == conflict
    assert (claim not in result.answer) == conflict


@pytest.mark.parametrize(
    "clause,draft,should_withhold",
    [
        (
            "银行不得收取费用，但支付服务除外。",
            "银行对支付服务一律不得收取费用。",
            True,
        ),
        ("银行可以申请续期。银行应当留存凭证。", "银行必须申请续期。", True),
        (
            "核心一级资本充足率不得低于5%，一级资本充足率不得低于6%。",
            "核心一级资本充足率不得低于6%。",
            True,
        ),
        ("门槛为100万元。", "门槛为100亿元。", True),
        ("门槛为10000万元。", "门槛为1亿元。", False),
        ("银行可以申请续期。银行应当留存凭证。", "银行应当留存凭证。", False),
    ],
)
def test_one_claim_has_its_own_comparator(clause, draft, should_withhold):
    result = run(
        "逐项说明",
        draft + "@",
        [reference(1, "测试文本", "第六条", "第六条 " + clause)],
    )
    if should_withhold:
        assert result.status == "partial"
        assert draft not in result.answer
        assert result.checks[0].state == "conflict"
        assert result.checks[0].citations == [1]
        assert result.evidence_review.state == "needs_review"
    else:
        assert draft in result.answer
        assert not result.checks
