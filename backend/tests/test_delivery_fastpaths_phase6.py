import unicodedata

import pytest

from app.agent import delivery


def test_source_warnings_skips_content_nfkc_when_claim_has_no_quantity_or_mandatory(
    monkeypatch,
):
    source = {
        "article": "第六条",
        "document": "商业银行资本管理办法",
        "content": "第六条 商业银行应当满足核心一级资本充足率5%的要求。" * 10,
    }
    calls = []
    real_norm = unicodedata.normalize

    def track(form, text):
        calls.append(text)
        return real_norm(form, text)

    monkeypatch.setattr(delivery.unicodedata, "normalize", track)
    warnings = list(delivery._source_warnings("第六条适用商业银行。", [source], widget=False))
    assert warnings == []
    assert not any(source["content"] in c for c in calls)


def test_control_char_regex_matches_all_ascii_control_chars():
    for code in range(128):
        ch = chr(code)
        text = f"正常文本{ch}结束"
        expected_reject = code < 32 and ch not in "\t\r\n"
        if expected_reject:
            with pytest.raises(ValueError, match="control character"):
                delivery._candidate_blocks(text, delivery.TurnEvidence())
        else:
            blocks, missing = delivery._candidate_blocks(text, delivery.TurnEvidence())
            assert blocks and not missing


def test_split_stream_text_fastpath_without_backticks_or_tildes():
    plain = "根据第六条，商业银行应当符合资本要求[[e0123456789abcdef]]。"
    visible, tail = delivery.split_stream_text(plain)
    assert visible == "根据第六条，商业银行应当符合资本要求。"
    assert tail == ""

    partial = "根据第六条[[e01234"
    visible2, tail2 = delivery.split_stream_text(partial)
    assert visible2 == "根据第六条"
    assert tail2 == "[[e01234"

    fenced = "```ui:calculator\n{\"kind\":\"capital\"}\n```"
    visible3, tail3 = delivery.split_stream_text(fenced)
    assert visible3 == "\n"
    assert tail3 == ""


def test_version_prose_consistent_preserves_direct_call_error_semantics():
    block = delivery.CandidateBlock(
        "第六条规定有效[[e0123456789abcdef]]。", ("e0123456789abcdef",)
    )
    dirty_evidence = delivery.TurnEvidence(
        sources={
            "e0123456789abcdef": {"article": "第六条", "content": "第六条内容"},
            "unused_dirty": 123,  # type: ignore[dict-item]
        }
    )
    assert delivery._version_prose_consistent(block, dirty_evidence) is False

    missing_evidence = delivery.TurnEvidence(sources={})
    with pytest.raises(KeyError):
        delivery._version_prose_consistent(block, missing_evidence)
