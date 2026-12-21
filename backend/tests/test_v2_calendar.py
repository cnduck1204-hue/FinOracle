"""S02 current article + real calculator; the model writes no widget JSON."""

import json
from datetime import date
from pathlib import Path

import pytest

from app.agent.calculator import CalculateArguments, calculate_regulatory_ratio
from app.rag.parsing.parameters import ParseRequest
from app.services.document_parsing import parse_document
from tests.test_claim_review import reference, run

QUESTION = "上市公司2026会计年度的中期报告和年度报告最晚何时披露？"


@pytest.fixture(scope="module")
def original():
    path = next(
        (Path(__file__).resolve().parents[2] / "data/regulations").glob("S02_*.pdf")
    )
    chunks = parse_document(
        path, ParseRequest(ocr="none", max_chunk_chars=800, chunk_overlap=100)
    ).chunks
    (text,) = (c.content for c in chunks if c.article == "第十三条")
    return reference(
        77, "上市公司信息披露管理办法", "第十三条", text, "2025年发布", "2025-07-01"
    )


@pytest.fixture
def article(original):
    return original.model_copy(deep=True)


def receipt(year=2026):
    return calculate_regulatory_ratio(
        CalculateArguments(
            kind="deadline", deadline_type="periodic_report", fiscal_year=year
        )
    ) | {"evidence_ids": [77]}


@pytest.mark.parametrize(
    "question", [QUESTION, "请问上市公司2026年度的年报、半年报分别什么时候披露？"]
)
def test_calendar_replaces_instead_of_repeating_draft(article, question):
    result = run(question, "年报最晚2026年4月30日。@", [article], tool=receipt())
    assert result.status == "answered" and result.answer.count("```ui:deadline") == 1
    prose, card = result.answer.split("```ui:deadline\n")
    assert "4月30" not in prose and "8月31" not in prose and "[1]" in prose
    assert "自然年" in prose and "次年" in prose
    assert json.loads(card.split("\n```")[0]) == receipt()["widget"]
    assert result.checks[0].citations == [1] and result.checks[0].state == "verified"
    assert "2026年4月" not in result.answer


@pytest.mark.parametrize(
    "question",
    [
        "上市公司2026年内要披露哪些报告？",
        "上市公司2026年度年报最迟何时披露？",
        QUESTION + "有例外吗？",
        QUESTION + "逾期罚多少钱？",
        QUESTION.replace("上市公司", "保险公司"),
    ],
)
def test_calendar_does_not_expand_or_erase_other_answers(article, question):
    result = run(question, "还需核实适用条件。@", [article], tool=receipt())
    assert "ui:deadline" not in result.answer and "还需核实" in result.answer


@pytest.mark.parametrize(
    "fault",
    [
        "old",
        "changed",
        "expired",
        "wrong-year",
        "unbound",
        "wrong-date",
        "tampered-card",
    ],
)
def test_calendar_never_uses_unbound_dates_or_edition(article, fault):
    tool = receipt()
    if fault == "old":
        article.version.version_note = "2021年发布"
    if fault == "expired":
        article.version.expiry_date = date(2026, 1, 1)
    if fault == "changed":
        article.content += "另有规定的除外。"
    if fault == "wrong-year":
        tool = receipt(2025)
    if fault == "unbound":
        tool.pop("evidence_ids")
    if fault == "wrong-date":
        tool["annual_report_deadline"] = "2026-04-30"
    if fault == "tampered-card":
        tool["widget"]["items"][1]["day"] = "29"
    result = run(QUESTION, "年报最晚2026年4月30日。@", [article], tool=tool)
    assert result.status == "partial" and result.checks[0].state == "insufficient"
    assert "ui:deadline" not in result.answer and "4月30" not in result.answer


@pytest.mark.parametrize("year", ["2024", "2025", "2027"])
def test_calendar_must_cover_full_report_period(article, year):
    result = run(
        QUESTION.replace("2026", year),
        "还需核实适用条件。@",
        [article],
        tool=receipt(int(year)),
    )
    assert result.status == "partial" and "ui:deadline" not in result.answer
    assert "生效期间" in result.answer and not result.citations


@pytest.mark.parametrize(
    "expiry, eligible",
    [("2026-12-31", False), ("2027-04-30", False), ("2027-05-01", True)],
)
def test_expiry_must_cover_both_deadlines(article, expiry, eligible):
    article.version.expiry_date = date.fromisoformat(expiry)
    result = run(QUESTION, "报告期末测算。@", [article], tool=receipt())
    assert ("ui:deadline" in result.answer) is eligible
    assert result.status == ("answered" if eligible else "partial")
    assert result.checks[0].state == ("verified" if eligible else "insufficient")
