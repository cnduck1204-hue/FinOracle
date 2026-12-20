from app.agent import delivery


def test_no_document_number_skips_source_compaction_but_checks_claim(monkeypatch):
    source = {"article": "第六条", "content": "可以在30天申请。"}
    seen = []
    compact = delivery.compact

    def track(text):
        seen.append(text)
        return compact(text)

    monkeypatch.setattr(delivery, "compact", track)
    warnings = list(delivery._source_warnings("第六条规定31天", [source], widget=False))
    assert warnings == ["“31天”未匹配引用或测算结果，请核对数值或推算依据。"]
    assert not any(source["content"] in text for text in seen)


def test_document_numbers_in_metadata_and_text_preserve_warning_order():
    sources = [{"document_number": "〔２０２３〕 １２号"}, {"content": "第 ８ 号"}]
    claim = "第８号、〔2023〕12号、第９号、第10号、第9号"
    for widget in (False, True):
        assert list(delivery._source_warnings(claim, sources, widget=widget)) == [
            "文号“第9号”未见于所引依据。",
            "文号“第10号”未见于所引依据。",
            "文号“第9号”未见于所引依据。",
        ]
