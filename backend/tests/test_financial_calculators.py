"""Comprehensive tests for generalized deterministic financial calculators."""

from datetime import date
from decimal import Decimal

import pytest

from app.agent.calculator import CalculateArguments, calculate_regulatory_ratio
from app.agent.capital_review import ratio_inputs
from app.agent.financial_calculators import (
    ALM_DOC,
    COMPANY_LAW,
    calculate_insurance_alm,
    calculate_rwa_weight,
    calculate_statutory_reserve,
    parse_alm_question,
    parse_rwa_question,
    parse_statutory_reserve_question,
    render_alm_review,
    render_rwa_review,
    render_statutory_reserve_review,
)
from app.agent.regulatory_evidence import BANK


def test_property_alm_normal_boundary_missing_and_invalid():
    # Normal shortfall
    res = calculate_insurance_alm(
        insurer_type="property",
        unit="亿元",
        stable_funds=Decimal("18"),
        mid_long_assets=Decimal("20"),
        insurance_service_revenue=Decimal("8"),
        comprehensive_investment_income=Decimal("1.5"),
        comprehensive_cost=Decimal("10"),
    )
    assert res["metrics"][0]["value_pct"] == 90.0
    assert res["metrics"][0]["meets_minimum"] is False
    assert res["metrics"][1]["value_pct"] == 95.0
    assert res["metrics"][1]["meets_minimum"] is False

    # Exact boundary 100% passes; 99.999% must NOT round up to pass!
    exact = calculate_insurance_alm(
        insurer_type="property",
        stable_funds=Decimal("20"),
        mid_long_assets=Decimal("20"),
    )
    assert exact["metrics"][0]["meets_minimum"] is True
    near = calculate_insurance_alm(
        insurer_type="property",
        stable_funds=Decimal("19.999"),
        mid_long_assets=Decimal("20"),
    )
    assert near["metrics"][0]["meets_minimum"] is False
    assert near["metrics"][0]["value_pct"] < 100

    # Missing denominator & zero denominator
    missing = calculate_insurance_alm(
        insurer_type="property", stable_funds=Decimal("10")
    )
    assert missing["metrics"][0]["meets_minimum"] is None
    zero_den = calculate_insurance_alm(
        insurer_type="property",
        stable_funds=Decimal("10"),
        mid_long_assets=Decimal("0"),
    )
    assert zero_den["metrics"][0]["meets_minimum"] is None

    # Negative denominator / invalid unit / missing everything
    assert (
        calculate_insurance_alm(
            insurer_type="property",
            stable_funds=Decimal("-1"),
            mid_long_assets=Decimal("10"),
        )["error"]
        == "INVALID_TOOL_ARGUMENTS"
    )
    assert (
        calculate_insurance_alm(insurer_type="property")["error"]
        == "INVALID_TOOL_ARGUMENTS"
    )
    assert (
        calculate_insurance_alm(insurer_type="unknown")["error"]
        == "INVALID_TOOL_ARGUMENTS"
    )
    assert (
        calculate_insurance_alm(insurer_type="property", unit="美元")["error"]
        == "INVALID_TOOL_ARGUMENTS"
    )


def test_life_alm_band_and_low_hedge_extra_rule():
    ok = calculate_insurance_alm(
        insurer_type="life",
        inflow_rate_sensitivity=Decimal("6"),
        outflow_rate_sensitivity=Decimal("6"),
        comprehensive_investment_income=Decimal("12"),
        liability_funding_cost=Decimal("10"),
        net_investment_income=Decimal("8"),
        liability_guaranteed_cost=Decimal("10"),
    )
    assert ok["metrics"][0]["meets_minimum"] is True
    assert ok["metrics"][1]["meets_minimum"] is True
    assert ok["metrics"][2]["meets_minimum"] is False

    # Below 50% triggers additional inflow sensitivity >= 5% check
    low = calculate_insurance_alm(
        insurer_type="life",
        inflow_rate_sensitivity=Decimal("4"),
        outflow_rate_sensitivity=Decimal("10"),
    )
    assert low["metrics"][0]["value_pct"] == 40.0
    assert low["metrics"][0]["meets_minimum"] is False
    assert "未满足该附加要求" in low["lines"][0]

    # Above 150% fails band
    high = calculate_insurance_alm(
        insurer_type="life",
        inflow_rate_sensitivity=Decimal("16"),
        outflow_rate_sensitivity=Decimal("10"),
    )
    assert high["metrics"][0]["meets_minimum"] is False
    assert high["metrics"][0]["value_pct"] == 160.0

    # Zero outflow sensitivity safely reported
    bad = calculate_insurance_alm(
        insurer_type="life",
        inflow_rate_sensitivity=Decimal("5"),
        outflow_rate_sensitivity=Decimal("0"),
    )
    assert bad["metrics"][0]["meets_minimum"] is None


def test_alm_parser_mixed_units_and_future_effective_warning(monkeypatch):
    import hashlib

    from app.agent import financial_calculators

    q = (
        "某财产保险公司（假设按2027-01-01施行的《保险公司资产负债管理办法》试算）"
        "沉淀资金为180000万元、中长期资产为20亿元；保险服务收入8亿元、综合投资收益1.5亿元，综合成本10亿元。"
        "计算沉淀资金覆盖率和收入覆盖率是否达标？"
    )
    params = parse_alm_question(q)
    assert params is not None
    content = (
        "第二十九条 财产保险公司资产负债管理监管指标包括沉淀资金覆盖率、收入覆盖率。"
    )
    digest = hashlib.sha256("".join(content.split()).encode()).hexdigest()
    monkeypatch.setitem(financial_calculators._ALM_DIGESTS, "第二十九条", digest)
    sources = {
        "e0000000000000001": {
            "id": "e0000000000000001",
            "document": ALM_DOC,
            "document_number": financial_calculators._ALM_NUMBER,
            "article": "第二十九条",
            "version_id": "v1",
            "document_id": "d1",
            "validity_status": "unknown",
            "effective_date": "2027-01-01",
            "content": content,
            "truncated": False,
        }
    }
    rendered = render_alm_review(params, sources, date(2026, 12, 23))
    assert rendered is not None
    text, checks, summary = rendered
    assert "90.00%" in text and "95.00%" in text
    assert "假设试算" in text and "2027-01-01" in text and "尚未生效" in text
    assert checks[0][1] == "verified"
    assert summary is not None and len(summary.metrics) == 2

    # Tampered article content MUST fail closed!
    tampered = {
        "e0000000000000001": {**sources["e0000000000000001"], "content": "已被篡改"}
    }
    assert render_alm_review(params, tampered, date(2026, 12, 23)) is None

    # Reject compound / historical questions
    assert parse_alm_question(q + "并对比旧版变化") is None
    assert parse_alm_question("两家保险公司资产负债管理如何计算") is None


def test_statutory_reserve_both_views_boundaries_and_conversion(monkeypatch):
    import hashlib

    from app.agent import regulatory_evidence

    # Classic gap-below-10% case (QA-063 structure with varied amounts)
    res = calculate_statutory_reserve(
        after_tax_profit=Decimal("1000"),
        prior_loss=Decimal("200"),
        registered_capital=Decimal("1000"),
        current_reserve=Decimal("460"),
        unit="万元",
    )
    assert res["distributable_base"] == 800.0
    assert res["ten_pct_amount"] == 80.0
    assert res["cap_50_pct"] == 500.0
    assert res["gap_to_cap"] == 40.0
    assert res["mandatory_minimum"] == 40.0
    assert res["balance_after_full"] == 540.0
    assert "足以弥补以前年度亏损" in res["lines"][1]
    assert "法定强制最低只需补提 40.00 万元" in res["summary"]
    assert "80.00 万元" in res["summary"]

    # Loss exceeds profit -> 0
    zero_profit = calculate_statutory_reserve(
        after_tax_profit=Decimal("100"),
        prior_loss=Decimal("150"),
        registered_capital=Decimal("1000"),
        current_reserve=Decimal("0"),
    )
    assert zero_profit["mandatory_minimum"] == 0.0
    assert zero_profit["ten_pct_amount"] == 0.0

    # Reserve already >= 50% cap -> 0 mandatory
    capped = calculate_statutory_reserve(
        after_tax_profit=Decimal("1000"),
        prior_loss=Decimal("0"),
        registered_capital=Decimal("1000"),
        current_reserve=Decimal("500"),
    )
    assert capped["mandatory_minimum"] == 0.0
    assert "可以不再提取" in capped["summary"]

    # Normal case below cap
    normal = calculate_statutory_reserve(
        after_tax_profit=Decimal("600"),
        prior_loss=Decimal("100"),
        registered_capital=Decimal("2000"),
        current_reserve=Decimal("300"),
    )
    assert normal["mandatory_minimum"] == 50.0
    assert normal["ten_pct_amount"] == 50.0

    # Capital conversion floor (§214: 25%)
    conv = calculate_statutory_reserve(
        convert_to_capital=True,
        registered_capital=Decimal("1000"),
        current_reserve=Decimal("400"),
        unit="万元",
    )
    assert conv["retain_minimum"] == 250.0
    assert conv["max_convertible"] == 150.0

    # Invalid / negative / missing
    assert (
        calculate_statutory_reserve(registered_capital=Decimal("1000"))["error"]
        == "INVALID_TOOL_ARGUMENTS"
    )
    assert (
        calculate_statutory_reserve(
            after_tax_profit=Decimal("100"),
            prior_loss=Decimal("-5"),
            registered_capital=Decimal("1000"),
            current_reserve=Decimal("0"),
        )["error"]
        == "INVALID_TOOL_ARGUMENTS"
    )

    # Varied phrasing & mixed units
    q_var = "某公司注册资本2000万元，当前法定公积金余额980万元，当年税后利润1000万元，未弥补亏损200万元，按公司法应提取多少法定公积金？"
    parsed = parse_statutory_reserve_question(q_var)
    assert parsed is not None
    cl_content = "第二百一十条 公司分配当年税后利润时..."
    cl_digest = hashlib.sha256("".join(cl_content.split()).encode()).hexdigest()
    monkeypatch.setitem(
        regulatory_evidence._EDITIONS,
        COMPANY_LAW,
        ("2023年修订", "2024-07-01", {"第二百一十条": cl_digest}),
    )
    sources = {
        "e0000000000000002": {
            "id": "e0000000000000002",
            "document": COMPANY_LAW,
            "article": "第二百一十条",
            "version": "2023年修订",
            "version_id": "v2",
            "document_id": "d2",
            "validity_status": "effective",
            "effective_date": "2024-07-01",
            "content": cl_content,
            "truncated": False,
        }
    }
    rendered = render_statutory_reserve_review(parsed, sources, date(2026, 12, 23))
    assert rendered is not None
    assert "20.00 万元" in rendered[0] and "80.00 万元" in rendered[0]
    # Conflicting duplicate mentions fail closed
    assert parse_statutory_reserve_question(q_var + "税后利润为500万元") is None
    assert parse_statutory_reserve_question(q_var + "并说明任意公积金顺序") is None


def test_rwa_weight_calculation_and_parser(monkeypatch):
    import hashlib

    from app.agent import regulatory_evidence

    res = calculate_rwa_weight(
        [
            {
                "kind": "interbank",
                "rating": "B",
                "book_value": 10,
                "impairment": 0.1,
                "short_term": True,
            },
            {
                "kind": "real_estate_dev",
                "book_value": 5,
                "impairment": 0,
                "prudent": True,
            },
        ],
        bank_tier=1,
        unit="亿元",
    )
    assert res["total_t1"] == "9.95"
    assert res["total_t2"] == "6.98"
    assert res["has_tier_diff"] is True

    # Invalid: impairment > book_value
    assert (
        calculate_rwa_weight(
            [
                {
                    "kind": "real_estate_dev",
                    "book_value": 5,
                    "impairment": 6,
                    "prudent": True,
                }
            ]
        )["error"]
        == "INVALID_TOOL_ARGUMENTS"
    )

    q = (
        "权重法下，商业银行对B级境内外商业银行同业拆放10亿元，减值准备0.1亿元，原始期限2个月；"
        "房地产开发项目表内贷款5亿元，未计提减值准备，符合审慎要求。合计风险加权资产是多少？"
    )
    parsed = parse_rwa_question(q)
    assert parsed is not None
    bank_arts = ("第五十五条", "第六十五条", "第七十条")
    bank_digests = {
        art: hashlib.sha256("".join((art + " 内容").split()).encode()).hexdigest()
        for art in bank_arts
    }
    monkeypatch.setitem(
        regulatory_evidence._EDITIONS,
        BANK,
        ("2023年发布", "2024-01-01", bank_digests),
    )
    sources = {
        f"e{i:016x}": {
            "id": f"e{i:016x}",
            "document": BANK,
            "article": art,
            "version": "2023年发布",
            "version_id": "vb",
            "document_id": "db",
            "validity_status": "effective",
            "effective_date": "2024-01-01",
            "content": art + " 内容",
            "truncated": False,
        }
        for i, art in enumerate(bank_arts)
    }
    rendered = render_rwa_review(parsed, sources, date(2026, 12, 23))
    assert rendered is not None
    assert "9.95 亿元" in rendered[0] and "6.98 亿元" in rendered[0]
    # Also parse without literal "权重法" when citing 商业银行资本管理办法 + 账面价值,
    # and with parenthetical qualifiers or non-prudent real-estate exposure.
    q_implicit = (
        "按《商业银行资本管理办法》计算：对一家A级境外商业银行拆放（账面价值8亿元、减值准备2000万元、原始期限6个月），"
        "以及房地产开发项目（不符合审慎要求）表内贷款（账面价值4亿元、减值准备0元），合计信用风险加权资产是多少亿元？"
    )
    parsed_imp = parse_rwa_question(q_implicit)
    assert parsed_imp is not None
    res_imp = calculate_rwa_weight(
        parsed_imp["items"], bank_tier=1, unit=parsed_imp["unit"]
    )
    assert res_imp["total_t1"] == "9.12"  # (8 - 0.2)*40% + 4*150% = 3.12 + 6.00 = 9.12
    assert parse_rwa_question("内评法下风险加权资产是多少") is None


def test_calculator_tool_dispatches_new_kinds():
    alm = calculate_regulatory_ratio(
        CalculateArguments(
            kind="insurance_alm",
            insurer_type="property",
            stable_funds=Decimal("18"),
            mid_long_assets=Decimal("20"),
        )
    )
    assert alm["kind"] == "insurance_alm" and alm["metrics"][0]["value_pct"] == 90.0

    reserve = calculate_regulatory_ratio(
        CalculateArguments(
            kind="statutory_reserve",
            after_tax_profit=Decimal("1000"),
            prior_loss=Decimal("200"),
            registered_capital=Decimal("1000"),
            current_reserve=Decimal("460"),
            unit="万元",
        )
    )
    assert reserve["mandatory_minimum"] == 40.0


@pytest.mark.parametrize(
    "question",
    [
        "一家一般商业银行风险加权资产900亿元，调整后表内外资产余额1000亿元，一级资本净额42亿元，核心一级资本净额55亿元。计算杠杆率和资本充足率是否达标？",
        "某非系统重要性商业银行核心一级资本净额7亿元、一级资本净额90000万元、总资本净额12亿元、风险加权资产100亿元、调整后表内外资产余额200亿元，杠杆率和各级资本充足率分别多少？",
    ],
)
def test_capital_review_ratio_inputs_accepts_general_phrasing_and_order(question):
    parsed = ratio_inputs(question)
    assert parsed is not None
    assert "风险加权资产" in parsed and "一级资本净额" in parsed
