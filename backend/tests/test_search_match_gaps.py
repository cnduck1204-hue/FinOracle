"""Narrow post-ranking checks: independently compare content, location and order."""

import pytest

from tests.test_search_match import hit, response


@pytest.mark.parametrize(
    ("request_text", "missing", "present", "reason"),
    [
        (
            "罚款金额是多少？",
            "将于2025年5月修订，费率为8%。",
            "处五十万元罚款。",
            "金额",
        ),
        (
            "申报门槛是多少元？",
            "超过规定金额的，依照第八条申报。",
            "不得超过人民币５０，０００元。",
            "金额",
        ),
        (
            "多久到账，最多几小时？",
            "受理后须告知流程时限。",
            "两个工作日内到账。",
            "时长",
        ),
        ("多少天内回复？", "每份回函打印三份。", "立即书面回复。", "时长"),
        (
            "计算公式是什么？",
            "本指标计算公式如下：",
            "计算公式如下：甲=乙/丙。",
            "公式",
        ),
        ("原文", "�", "只要满足本条规定的条件即可。", "正文"),
    ],
)
def test_exact_locator_does_not_mask_observable_gap(
    request_text, missing, present, reason
):
    query = "《测试办法》第一条" + request_text
    weak = hit(chunk_id=1, content=missing, score=2.0)
    strong = hit(chunk_id=2, content=present, score=1.0)
    result = response(weak, strong, query=query)
    assert [(h.chunk_id, h.score) for h in result.results] == [(1, 2.0), (2, 1.0)]
    first, second = [h.confidence for h in result.results]
    assert first.level == "medium" and reason in first.reasons[0]
    assert second.level == "high"
    assert response(weak, query=query).results[0].confidence == first
    assert (
        response(weak, query="《测试办法》第十条" + request_text)
        .results[0]
        .confidence.level
        == "low"
    )


def test_numeric_location_only_adjacent_to_quoted_title_and_uses_header():
    query = "《测试办法》 １２ 条之二"
    row = hit(
        article="第十二条之二",
        dense_rank=None,
        dense_score=None,
        keyword_rank=None,
        keyword_score=None,
    )
    other = hit(article="第十二条", content="参见第十二条之二。")
    result = response(other, row, query=query)
    assert [h.confidence.level for h in result.results] == ["low", "high"]
    assert result.coverage.gaps == []
    assert response(other, query=query).coverage.gaps == [
        "未定位到《测试办法》第12条之2"
    ]
    for topic in ("要求12条记录", "12个月内", "3条件", "三项要求"):
        assert response(other, query="《测试办法》" + topic).coverage.gaps == []


def test_unrelated_question_does_not_inherit_strong_title_match():
    row = hit(content="投资者应按时提交审查资料。")
    title = "《测试办法》"
    score = (
        response(row, query=title + "远程开户设备要什么颜色？").results[0].confidence
    )
    assert score.level == "medium" and "正文" in score.reasons[0]
    for text in (title, title + "原文", title + "审查资料如何提交？"):
        assert response(row, query=text).results[0].confidence.level == "high"


def test_exception_match_requires_explicit_exemption_language():
    query = "《测试办法》第一条对持股期限有哪些例外？"
    exception = hit(content="司法强制执行不受本条第一款规定限制。")
    general = hit(content="股东应当遵守本条第一款规定限制。")
    assert response(exception, query=query).results[0].confidence.level == "high"
    assert response(general, query=query).results[0].confidence.level == "medium"


def test_only_explicit_numeric_questions_not_procedural_or_cross_article():
    row = hit(content="金额超限的，应当登记申请人身份。")
    for text in (
        "转账金额一万元时需要登记什么？",
        "收费标准由谁制定？",
        "和第二条分别说明材料和时限是多少天？",
    ):
        assert (
            response(row, query="《测试办法》第一条" + text).results[0].confidence.level
            == "high"
        )


def test_penalty_multiple_is_not_an_explicit_currency_amount():
    row = hit(content="处违法所得一倍以上五倍以下罚款。")
    result = response(row, query="《测试办法》第一条按违法所得罚款多少倍？")
    assert result.results[0].confidence.level == "high"


def test_replacement_only_attachment_is_not_usable_text():
    base = hit(content="\ufffd \n\ufffd")
    empty = base.model_copy(
        update={"document": base.document.model_copy(update={"title": "附件3：报表"})}
    )
    result = response(empty, query="附件3")
    assert result.coverage.gaps == [
        "未在返回条文中定位到附件3正文",
        "部分结果缺少可比对的正文",
    ]


def test_numeric_gap_caps_monotonically_and_never_overrides_date_check():
    topic = "《测试办法》回复期限是多少天？"
    scores = [
        response(hit(dense_score=i / 100), query=topic).results[0].confidence.score
        for i in range(45, 91)
    ]
    assert scores == sorted(scores) and scores[0] < 55 and scores[-1] == 65
    row = hit()
    at_expiry = response(
        row, query="《测试办法》1条答复期限是几日？", day=row.version.expiry_date
    )
    assert at_expiry.results[0].confidence.level == "low"


def test_express_exemption_of_named_article_is_related_not_exact():
    q = "《测试办法》例外情况下是否适用第十二条？"
    other = hit(
        article="第十八条",
        content="处置异常时，不适用本办法第12条第一款。",
        dense_rank=None,
        dense_score=None,
        keyword_rank=None,
        keyword_score=None,
    )
    related = response(other, query=q)
    assert related.results[0].confidence.level == "medium"
    assert "明确排除" in related.results[0].confidence.reasons[0]
    assert related.coverage.gaps == ["未定位到《测试办法》第12条"]
    for question in (
        "《测试办法》第十二条原文",
        "《测试办法》例外情况下是否适用第一条？",
        "《其他办法》是否适用第十二条？",
        "是否适用第十二条？",
    ):
        assert response(other, query=question).results[0].confidence.level == "low"
    for text in (
        "参照本办法第十二条执行。",
        "不适用本办法第十二条之二。",
        "不适用《其他办法》第十二条。",
        "并非不适用本办法第十二条。",
    ):
        assert (
            response(other.model_copy(update={"content": text}), query=q)
            .results[0]
            .confidence.level
            == "low"
        )
    assert (
        response(other, query=q, day=other.version.expiry_date)
        .results[0]
        .confidence.level
        == "low"
    )
