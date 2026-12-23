from decimal import Decimal

from app.agent.delivery import (
    TurnEvidence,
    _candidate_blocks,
    _source_warnings,
    split_stream_text,
)


def test_input_backed_ratio():
    inputs = {(Decimal(n), "万元") for n in (7, 2, 16)}

    def warnings(text):
        return list(
            _source_warnings(
                text,
                [{"content": "比率不得低于60%"}],
                widget=False,
                question_values=inputs,
            )
        )

    assert not warnings("比率=(收入7万元+收益2万元)÷成本16万元=9÷16=56.25%，低于60%")
    assert not warnings("比率=7÷16=43.75%")
    assert warnings("比率=7÷16=45%")
    assert warnings("比率=8÷16=50%")
    assert warnings("比率=7÷16=43.75%，监管底线为43.75%")


def test_citation_repair_requires_unique_same_version_quote():
    common = dict(document_id="d", version_id="v", title="试验规定")
    a, b = "e1234567890123456", "e2234567890123456"
    quote = "经营机构应当独立保管客户交付的全部申请材料"
    ev = TurnEvidence(
        sources={
            a: dict(common, article="第一条", content="可以委托办理"),
            b: dict(common, article="第七条", content=quote),
        }
    )

    def ids():
        return _candidate_blocks(f"{quote}。[[{a}]]", ev)[0][0].evidence_ids

    assert ids() == (b,)
    ev.sources[b]["version_id"] = "other"
    assert ids() == (a,)


def test_raw_tool_data_hidden_not_normal_json():
    payload = '{"changes":[{"base_content":"private","target_content":"new"}]}'
    for raw in [payload, "```json\n" + payload + "\n```"]:
        text = "说明\n\n" + raw + "\n\n结束"
        blocks, _ = _candidate_blocks(text, TurnEvidence())
        assert [b.markdown for b in blocks] == ["说明", "结束"]
        pending = visible = ""
        for c in text:
            out, pending = split_stream_text(pending + c)
            visible += out
        assert "private" not in visible
    assert split_stream_text('{"name":"example"}')[0] == '{"name":"example"}'


def test_named_math_never_authorizes_a_different_metric_or_floor():
    from app.agent.answer_guards import named_ratios

    amounts = {(Decimal(n), "元") for n in (3, 8)}
    rates = named_ratios("| 回款率 | 3 ÷ 8 | **37.5%** |", amounts)
    assert rates == {("回款率", Decimal("37.5"))}

    def warnings(text):
        return list(
            _source_warnings(
                text,
                [{"content": "比例不低于50%"}],
                widget=False,
                question_values=amounts,
                derived_rates=rates,
            )
        )

    assert not warnings("回款率37.5%低于50%")
    assert not warnings("回款率=3÷8=37.5%，因此 **37.5% < 50%**")
    assert warnings("最低回款率37.5%")
    assert warnings("负债率37.5%")
    assert warnings("法定下限=3÷8=37.5%")


def test_two_quoted_clauses_need_ordered_evidence():
    a, b, c = ("e" + str(i) * 16 for i in range(1, 4))
    first = "经营机构应当独立保管客户交付的全部申请材料"
    src = {
        "document_id": "a",
        "version_id": "b",
        "content": first
        + "。管理机构应当登记台账，同时采取适当措施，防止档案遗失及非授权访问。",
    }
    ev = TurnEvidence(sources={a: {**src, "content": "可以按需申请"}, b: src})

    def ids():
        text = (
            first + "；管理机构应采取适当措施，防止档案遗失及非授权访问。[[" + a + "]]"
        )
        return _candidate_blocks(text, ev)[0][0].evidence_ids

    assert ids() == (b,)
    ev.sources[c] = src
    assert ids() == (a,)


def test_negated_status_and_future_unknown_are_not_false_conflicts():
    from datetime import date
    from uuid import uuid4

    from app.agent.citations import (
        _article_excerpt,
        _version_statement,
        reference_from_chunk,
        reference_from_version,
    )
    from app.agent.context import ChatContext
    from app.agent.delivery import _version_conflict
    from app.models.document import Document, DocumentChunk, DocumentVersion
    from app.rag import DEFAULT_INGEST

    source = {
        "requested_version_found": True,
        "date_status_conflict": False,
        "validity_status": "unknown",
        "effective_date": "2027-01-01",
        "document": "保险公司资产负债管理办法",
    }
    assert not _version_conflict(
        "知识库既未标注该制度现行有效，也未标注其已废止", source
    )
    assert _version_conflict("该制度现行有效", source)

    as_of = date(2026, 12, 23)
    doc = Document(id=uuid4(), title="保险公司资产负债管理办法")
    ver = DocumentVersion(
        id=uuid4(),
        document_id=doc.id,
        file_name="alm.pdf",
        file_type="pdf",
        size_bytes=10,
        sha256="a" * 64,
        object_key="k",
        status="published",
        validity_status="unknown",
        published_date=date(2026, 8, 20),
        effective_date=date(2027, 1, 1),
        parse_options={},
    )
    chunk = DocumentChunk(
        id=1,
        version_id=ver.id,
        document_id=doc.id,
        ingest=DEFAULT_INGEST,
        ordinal=1,
        chapter="",
        section="",
        article="第五十三条",
        heading="",
        part=1,
        part_count=1,
        content="第五十三条 正文第一行\n- 15 -\n正文第二行。",
        content_sha256="b" * 64,
        sources=[],
    )
    ctx = ChatContext(as_of=as_of)
    ev = ctx.add_evidence([reference_from_chunk(chunk, ver, doc)])
    assert not ev[0].get("date_status_conflict")
    assert "尚未生效" in ev[0]["validity_warning"]

    stmt = _version_statement(
        reference_from_version(ver, doc), requested_version_found=True, as_of=as_of
    )
    assert "2026-08-20" in stmt
    assert "存在冲突" not in stmt
    assert "- 15 -" not in _article_excerpt(reference_from_chunk(chunk, ver, doc))


def test_answer_guards_thousands_commas_percent_mul_and_mixed_units():
    from fractions import Fraction

    from app.agent.answer_guards import named_ratios, ratio_results, source_ratios

    inputs = {(Decimal("75"), "亿元"), (Decimal("1000"), "亿元")}
    assert ratio_results("核心一级资本充足率 = 75 ÷ 1,000 × 100% = 7.5%", inputs)
    assert ("核心一级资本充足率", Decimal("7.5")) in named_ratios(
        "- 核心一级资本充足率 = 75 ÷ 1,000 = **7.5%**", inputs
    )
    rates = source_ratios(
        "沉淀资金覆盖率=沉淀资金÷中长期资产,最低监管标准为不低于100%。",
        "某公司沉淀资金为180000万元，中长期资产为20亿元。",
    )
    assert rates == {"沉淀资金覆盖率": Fraction(90)}


def test_case_restate_and_cross_article_reserve_sum_avoid_false_withdrawal():
    warnings = list(
        _source_warnings(
            "虽然该笔贷款仅逾期45天，尚未达到90天",
            [{"content": "逾期超过90天应至少划入次级类。"}],
            widget=False,
            question_values={(Decimal("45"), "天")},
        )
    )
    assert not warnings

    statutory_warnings = list(
        _source_warnings(
            "贷款逾期不得超过45天",
            [{"content": "逾期超过90天应至少划入次级类。"}],
            widget=False,
            question_values={(Decimal("45"), "天")},
        )
    )
    assert statutory_warnings

    sum_warnings = list(
        _source_warnings(
            "含储备资本最低要求为7.5%",
            [{"content": "储备资本要求为风险加权资产的2.5%。"}],
            widget=False,
            turn_sources={"a": {"content": "核心一级资本充足率不得低于5%。"}},
        )
    )
    assert sum_warnings
    assert "未匹配引用或测算结果" not in sum_warnings[0]
    assert "叠加计算" in sum_warnings[0]


def test_comparison_widget_flags_ungrounded_article_label():
    from app.agent.delivery import CandidateBlock, _check_comparison_widget_articles

    blk = CandidateBlock(
        markdown=(
            "```ui:comparison\n"
            '{"left_title":"办法甲 第四十条","right_title":"办法乙 第十一条(七)","rows":[]}\n'
            "```"
        ),
        evidence_ids=(),
    )
    fresh = {
        "e1": {"article": "第四十条", "content": "第四十条 正文"},
        "e2": {"article": "第十五条", "content": "第十五条 正文"},
    }
    checks = []
    warnings = []
    _check_comparison_widget_articles([blk], fresh, checks, warnings)
    assert len(checks) == 1
    assert checks[0].subject == "卡片条号" and checks[0].state == "conflict"
    assert "第十一条" in checks[0].detail

    # Grounded card produces zero conflict checks
    ok_blk = CandidateBlock(
        markdown=(
            "```ui:comparison\n"
            '{"left_title":"办法甲 第四十条","right_title":"办法乙 第十五条(七)","rows":[]}\n'
            "```"
        ),
        evidence_ids=(),
    )
    ok_checks, ok_warnings = [], []
    _check_comparison_widget_articles([ok_blk], fresh, ok_checks, ok_warnings)
    assert ok_checks == [] and ok_warnings == []


def test_supplement_missing_articles_scopes_to_same_doc_version(monkeypatch):
    import asyncio
    from datetime import date
    from uuid import uuid4

    import app.agent.articles as articles_mod
    from app.agent.citations import CitationBuilder, reference_from_chunk
    from app.agent.context import ChatContext
    from app.agent.delivery import CandidateBlock, _supplement_missing_articles
    from app.models.document import Document, DocumentChunk, DocumentVersion
    from app.rag import DEFAULT_INGEST
    from app.schemas.chat import ChatRequest

    doc_id, ver_id = uuid4(), uuid4()
    doc = Document(id=doc_id, title="测试分类办法")
    ver = DocumentVersion(
        id=ver_id,
        document_id=doc_id,
        file_name="t.pdf",
        file_type="pdf",
        size_bytes=10,
        sha256="a" * 64,
        object_key="k",
        status="published",
        validity_status="effective",
        effective_date=date(2024, 1, 1),
        parse_options={},
    )
    chunk13 = DocumentChunk(
        id=864,
        version_id=ver_id,
        document_id=doc_id,
        ingest=DEFAULT_INGEST,
        ordinal=13,
        chapter="",
        section="",
        article="第十三条",
        heading="",
        part=1,
        part_count=1,
        content="第十三条 债务人已进入破产清算程序的，归为损失类。",
        content_sha256="b" * 64,
        sources=[],
    )
    a1 = "e1111111111111111"
    ev = TurnEvidence(
        by_alias={a1: 863},
        by_original={863: a1},
        sources={
            a1: {
                "id": a1,
                "document_id": str(doc_id),
                "version_id": str(ver_id),
                "document": "测试分类办法",
                "article": "第十二条",
                "content": "第十二条 逾期超过270天至少归为可疑类。",
                "validity_status": "effective",
            }
        },
    )
    fresh = ev.sources.copy()
    blk = CandidateBlock(
        markdown=f"破产清算适用第十三条，不同于第十二条。[[{a1}]]",
        evidence_ids=(a1,),
    )

    calls = []

    async def fake_get_basis(reqs, doc_ids, session, ctx):
        calls.append([(r.document, r.article) for r in reqs])
        return [
            {
                "evidence": [
                    {
                        "id": 864,
                        "document_id": str(doc_id),
                        "version_id": str(ver_id),
                        "document": "测试分类办法",
                        "article": "第十三条",
                        "content": chunk13.content,
                        "validity_status": "effective",
                        "truncated": False,
                    }
                ]
            }
        ]

    class FakeBuilder(CitationBuilder):
        async def load_sources(self, ids):
            return {864: reference_from_chunk(chunk13, ver, doc)} if 864 in ids else {}

    monkeypatch.setattr(articles_mod, "get_basis_articles", fake_get_basis)
    builder = FakeBuilder(ChatContext(as_of=date(2026, 12, 23)), None, None)  # type: ignore[arg-type]
    new_blocks, new_fresh, new_sources = asyncio.run(
        _supplement_missing_articles(
            [blk],
            ChatRequest(question="测试问题"),
            ChatContext(as_of=date(2026, 12, 23)),
            ev,
            fresh,
            {},
            builder,
            None,  # type: ignore[arg-type]
        )
    )
    assert calls == [[("测试分类办法", "第13条")]]
    assert len(new_blocks[0].evidence_ids) == 2
    assert 864 in new_sources
    added_alias = new_blocks[0].evidence_ids[1]
    assert new_fresh[added_alias]["article"] == "第十三条"
    assert f"[[{added_alias}]]" in new_blocks[0].markdown
