"""任务 4 单测：FinOracle-Bench SSE 解析、TTFT 缺测、工具计数、拒答拆分与四组轮换。"""

from scripts.eval_finoracle_bench import (
    RETRIEVAL_GROUPS,
    _score_e2e_answer,
    parse_sse_stream_lines,
    rotated_groups,
)


def test_parse_sse_stream_extracts_ttft_unique_tools_and_done():
    raw_lines = [
        (60.0, "event: turn"),
        (60.1, 'data: {"session_id":"s1","turn_id":"t1"}'),
        (60.2, ""),
        (577.8, "event: tool"),
        (577.9, 'data: {"id":"tool-1","tool":"search_knowledge","state":"running"}'),
        (578.0, ""),
        (745.5, "event: tool"),
        (745.6, 'data: {"id":"tool-1","tool":"search_knowledge","state":"completed"}'),
        (745.7, ""),
        (1200.0, "event: tool"),
        (1200.1, 'data: {"id":"tool-2","tool":"get_document_status","state":"failed"}'),
        (1200.2, ""),
        # 空白增量不计入 TTFT
        (2300.0, "event: answer_delta"),
        (2300.1, 'data: {"text":"   "}'),
        (2300.2, ""),
        (2410.5, "event: answer_delta"),
        (2410.6, 'data: {"text":"目前"}'),
        (2410.7, ""),
        (2950.6, "event: done"),
        (2950.7, 'data: {"status":"answered","answer":"目前未收录","citations":[]}'),
    ]
    parsed = parse_sse_stream_lines(raw_lines)
    assert parsed["protocol_failed"] is False
    assert parsed["ttft_ms"] == 2410.6
    assert parsed["tool_calls"] == 2
    assert parsed["tool_observation"] == "observed"
    assert parsed["done_payload"]["status"] == "answered"


def test_parse_sse_missing_delta_and_missing_done():
    # 有 done 但无 answer_delta 且无 tool：TTFT 应为 None，工具确认为 0
    no_delta = parse_sse_stream_lines(
        [
            (10.0, "event: turn"),
            (10.1, 'data: {"session_id":"s1","turn_id":"t1"}'),
            (10.2, ""),
            (500.0, "event: done"),
            (500.1, 'data: {"status":"insufficient_evidence","answer":"依据不足"}'),
        ]
    )
    assert no_delta["protocol_failed"] is False
    assert no_delta["ttft_ms"] is None
    assert no_delta["tool_calls"] == 0
    assert no_delta["tool_observation"] == "confirmed_zero"

    # 缺少 done：计为协议失败
    broken = parse_sse_stream_lines(
        [
            (10.0, "event: turn"),
            (10.1, 'data: {"session_id":"s1","turn_id":"t1"}'),
        ]
    )
    assert broken["protocol_failed"] is True
    assert broken["tool_calls"] is None
    assert broken["tool_observation"] == "missing"


def test_refusal_scoring_separates_structured_textual_and_contradictory():
    item = {"should_refuse": True}
    # 带引用的实质拒答（短文本，未给出矛盾长结论）
    r1 = _score_e2e_answer(
        item,
        {
            "status": "answered",
            "answer": "现有制度中未收录该项比例规定[1]。",
            "citations": [{"document": {"title": "某办法"}}],
            "evidence_review": {"state": "needs_review", "notes": ["需复核"]},
        },
    )
    assert r1["review_state"] == "needs_review"
    assert r1["scoring_method"] == "auto_estimated"
    assert r1["structured_refusal"] is False
    assert r1["textual_refusal"] is True
    assert r1["refusal_with_citations"] is True
    assert r1["contradictory_refusal_phrase"] is False
    assert r1["accurate"] is True

    # 包含拒答短语却给出长篇带引用实质结论：严格口径标为矛盾，旧口径仍标 True
    r2 = _score_e2e_answer(
        item,
        {
            "status": "answered",
            "answer": "虽然该细则未提及具体上限，但根据相关办法要求"
            + "应当遵守资本充足率与流动性覆盖率监管标准。" * 8,
            "citations": [{"document": {"title": "某办法"}}],
            "confidence": {"score": 85, "level": "high"},
        },
    )
    assert r2["review_state"] is None
    assert r2["contradictory_refusal_phrase"] is True
    assert r2["accurate"] is False
    assert r2["legacy_accurate"] is True


def test_retrieval_groups_include_four_ablations_and_rotate():
    names = [g[0] for g in RETRIEVAL_GROUPS]
    assert names == [
        "structured-hybrid",
        "structured-hybrid-rerank",
        "graph-hybrid",
        "graph-hybrid-rerank",
    ]
    assert rotated_groups(0)[0][0] == "structured-hybrid"
    assert rotated_groups(1)[0][0] == "structured-hybrid-rerank"
    assert rotated_groups(2)[0][0] == "graph-hybrid"
    assert rotated_groups(3)[0][0] == "graph-hybrid-rerank"
