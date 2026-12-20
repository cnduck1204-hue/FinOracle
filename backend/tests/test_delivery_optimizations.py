from uuid import uuid4

from app.agent.delivery import (
    CandidateBlock,
    TurnEvidence,
    _audit_warnings,
    _validity_supported,
)
from app.agent.regulations import _matches_version
from app.schemas.chat import ChatVersionMetadata


def test_matches_version_extracts_year_from_version_note():
    version = ChatVersionMetadata(
        id=uuid4(),
        file_name="capital.md",
        file_type="md",
        version_note="2023年发布",
        document_number=None,
        published_date=None,
        effective_date=None,
        validity_status="effective",
        validity_checked_at=None,
        source_url=None,
    )
    assert _matches_version(version, "2023年") is True
    assert _matches_version(version, "2023") is True
    assert _matches_version(version, "2023年版") is True
    assert _matches_version(version, "2012年") is False


def test_validity_supported_allows_quoted_effective_clause_but_blocks_status_assertion():
    effective_clause_chunk = {
        "content": "第二百六十六条 本法自2024年7月1日起施行。",
        "article": "第二百六十六条",
    }
    plain_chunk = {
        "content": "第六条 金融资产分为正常类、关注类、次级类、可疑类、损失类。",
        "article": "第六条",
    }
    # Backed by the cited chunk's own effective clause -> allowed
    assert _validity_supported("本法自2024年7月1日起施行。", [effective_clause_chunk])
    # Current registry status assertion without get_document_status -> flagged
    assert not _validity_supported("本法现行有效。", [effective_clause_chunk])
    # Unbacked effective-date claim on a plain chunk -> flagged
    assert not _validity_supported("本条自2022年1月1日起执行。", [plain_chunk])


def test_list_block_with_trailing_marker_allows_backed_effective_date():
    evidence = TurnEvidence()
    recorded = evidence.record(
        {
            "evidence": [
                {
                    "id": 266,
                    "article": "第二百六十六条",
                    "content": "第二百六十六条 本法自2024年7月1日起施行。本法施行前已登记设立的公司应当逐步调整。",
                }
            ]
        }
    )
    alias = recorded["evidence"][0]["id"]
    block = CandidateBlock(
        markdown=(
            "- 施行时间：本法自2024年7月1日起施行。\n"
            f"- 过渡安排：施行前已登记设立的公司应当逐步调整。[[{alias}]]"
        ),
        evidence_ids=(alias,),
    )
    assert not _audit_warnings(block, evidence)


def test_turn_evidence_aliases_version_evidence_id_and_diff_articles():
    evidence = TurnEvidence()
    recorded = evidence.record(
        {
            "document": "上市公司信息披露管理办法",
            "version_evidence_id": "v1",
            "evidence": [
                {
                    "id": "v1",
                    "requested_version_found": True,
                    "diff_articles": ["第三条", "第六十七条"],
                }
            ],
        }
    )
    alias = recorded["version_evidence_id"]
    assert alias == recorded["evidence"][0]["id"]
    assert alias in evidence.sources

    block = CandidateBlock(
        markdown=f"第三条与第六十七条有修订。[[{alias}]]",
        evidence_ids=(alias,),
    )
    assert not _audit_warnings(block, evidence)


def test_candidate_block_expands_version_statement_once_in_table():
    alias = "e0123456789abcdef"
    block = CandidateBlock(
        markdown=(
            "| 项目 | 内容 |\n"
            "| --- | --- |\n"
            f"| 时效状态 | [[{alias}]] |\n"
            f"| 来源 | 登记信息 [[{alias}]] |"
        ),
        evidence_ids=(alias,),
    )
    rendered = block.render(
        {alias: 1},
        {alias: "《商业银行资本管理办法》（2023年发布）在库内时效登记为现行有效。"},
    )
    assert (
        rendered.count(
            "《商业银行资本管理办法》（2023年发布）在库内时效登记为现行有效。"
        )
        == 1
    )
    assert "| 来源 | 登记信息 [1] |" in rendered


def test_obligation_reversal_warns_on_permissive_to_mandatory():
    evidence = TurnEvidence()
    recorded = evidence.record(
        {
            "evidence": [
                {
                    "id": 101,
                    "article": "第十二条",
                    "content": "商业银行可以根据实际经营情况建立相应的管理机制。",
                }
            ]
        }
    )
    alias = recorded["evidence"][0]["id"]

    # 任意性("可以") 被擅自升级为强制性("必须") -> 提示核对
    bad_block = CandidateBlock(
        f"商业银行必须建立相应的管理机制。[[{alias}]]", (alias,)
    )
    assert _audit_warnings(bad_block, evidence)

    # 保持任意性表述 -> 正常放行
    good_block = CandidateBlock(
        f"商业银行可以根据实际经营情况建立相应的管理机制。[[{alias}]]", (alias,)
    )
    assert not _audit_warnings(good_block, evidence)


def test_obligation_guard_allows_when_source_has_mandatory_term():
    evidence = TurnEvidence()
    recorded = evidence.record(
        {
            "evidence": [
                {
                    "id": 102,
                    "article": "第十三条",
                    "content": "商业银行应建立风险管理机制，也可以委托第三方评估。",
                }
            ]
        }
    )
    alias = recorded["evidence"][0]["id"]

    block = CandidateBlock(
        f"商业银行应当建立风险管理机制。[[{alias}]]", (alias,)
    )
    assert not _audit_warnings(block, evidence)


def test_strip_html_span_tags_in_stream_and_delivery():
    from app.agent.delivery import _normalize_markers, split_stream_text

    visible, pending = split_stream_text(
        '核心一级资本充足率不得低于 5%<span title="e_evidence">[[e0123456789abcdef]]</span>。'
    )
    assert "<span" not in visible
    assert "</span>" not in visible
    assert pending == ""
    assert "核心一级资本充足率不得低于 5%。" == visible

    normalized = _normalize_markers(
        '储备资本为 2.5% <span>[[e0123456789abcdef]]</span>。'
    )
    assert "<span" not in normalized
    assert "</span>" not in normalized
    assert "[[e0123456789abcdef]]" in normalized


def test_negated_article_rebuttal_is_allowed_while_positive_hallucination_flagged():
    evidence = TurnEvidence()
    recorded = evidence.record(
        {
            "evidence": [
                {
                    "id": 26,
                    "article": "第二十六条",
                    "content": "第二十六条 商业银行各级资本充足率不得低于以下最低要求：资本充足率不得低于8%。",
                }
            ]
        }
    )
    alias = recorded["evidence"][0]["id"]

    # Rebutting a user's fake article number -> allowed
    rebuttal = CandidateBlock(
        f"制度库中未查到“第300条”的规定；现行第二十六条规定最低资本充足率为8%。[[{alias}]]",
        (alias,),
    )
    assert not _audit_warnings(rebuttal, evidence)

    # Positively asserting a fake article number -> flagged for review
    hallucination = CandidateBlock(
        f"第300条规定最低资本充足率为20%。[[{alias}]]",
        (alias,),
    )
    assert _audit_warnings(hallucination, evidence)

    # Topic-echoed / quoted rebuttal of a fake article -> allowed
    echoed_rebuttal = CandidateBlock(
        f"关于“第99条规定不达标直接吊销牌照”：现行制度并无此条，并非直接吊销牌照，第二十六条另有规定。[[{alias}]]",
        (alias,),
    )
    assert not _audit_warnings(echoed_rebuttal, evidence)

    # Unquoted positive hallucination even in a sentence containing negation -> flagged for review
    sneaky_hallucination = CandidateBlock(
        f"未查到2026年新规，但第99条规定不达标直接吊销牌照。[[{alias}]]",
        (alias,),
    )
    assert _audit_warnings(sneaky_hallucination, evidence)


def test_matches_version_supports_decree_substring_and_publish_edition():
    version = ChatVersionMetadata(
        id=uuid4(),
        file_name="capital.md",
        file_type="md",
        version_note="2023年发布",
        document_number="国家金融监督管理总局令2023年第4号",
        published_date=None,
        effective_date=None,
        validity_status="effective",
        validity_checked_at=None,
        source_url=None,
    )
    assert _matches_version(version, "2023年第4号") is True
    assert _matches_version(version, "2023年发布版") is True
    assert _matches_version(version, "2012年第1号") is False


def test_pop_dangling_lead_in_removes_orphaned_colon_intro():
    from app.agent.delivery import _pop_dangling_lead_in
    from app.schemas.chat import ChatParagraph

    paragraphs = [
        ChatParagraph(text="## 概览", citations=[]),
        ChatParagraph(text="需要说明的几点：", citations=[]),
    ]
    _pop_dangling_lead_in(paragraphs)
    assert [p.text for p in paragraphs] == ["## 概览"]


def test_broken_ui_fence_is_auto_healed_and_multi_version_prose_allowed():
    from app.agent.delivery import (
        _candidate_blocks,
        _version_prose_consistent,
        split_stream_text,
    )

    broken = '说明如下：\n\n```\nui:metric-cards\n{"title":"t","items":[]}\n```'
    visible, pending = split_stream_text(broken)
    assert "```ui:metric-cards\n" in visible
    assert pending == ""

    evidence = TurnEvidence()
    rec = evidence.record(
        {
            "evidence": [
                {
                    "id": "v1",
                    "document": "商业银行资本管理办法",
                    "requested_version_found": True,
                    "validity_status": "effective",
                },
                {
                    "id": "v2",
                    "document": "商业银行资本管理办法（试行）",
                    "requested_version_found": True,
                    "validity_status": "repealed",
                },
            ]
        }
    )
    a1, a2 = rec["evidence"][0]["id"], rec["evidence"][1]["id"]
    blocks, rejected = _candidate_blocks(broken, evidence)
    assert not rejected
    assert any(b.markdown.startswith("```ui:metric-cards\n") for b in blocks)

    block = CandidateBlock(
        markdown=f"2020年适用《商业银行资本管理办法（试行）》（已废止）[[{a2}]]，现行有效的是《商业银行资本管理办法》[[{a1}]]。",
        evidence_ids=(a2, a1),
    )
    assert _version_prose_consistent(block, evidence) is True


def test_mixed_single_bracket_marker_is_normalized_and_hidden_in_stream():
    from app.agent.delivery import _normalize_markers, split_stream_text

    raw = "观察期不得低于1年 [第二十条，e36ea6fd2794043a5]。"
    visible, pending = split_stream_text(raw)
    assert "e36ea6fd2794043a5" not in visible
    assert "（第二十条）" in visible
    assert pending == ""

    normalized = _normalize_markers(raw)
    assert "（第二十条）[[e36ea6fd2794043a5]]" in normalized


def test_ui_checklist_binds_basis_citations_from_turn_evidence():
    from app.agent.delivery import _candidate_blocks

    evidence = TurnEvidence()
    rec = evidence.record(
        {
            "evidence": [
                {
                    "id": 23,
                    "article": "第二十三条",
                    "content": "第二十三条 商业银行各级资本充足率不得低于如下最低要求...",
                },
                {
                    "id": 24,
                    "article": "第二十四条",
                    "content": "第二十四条 商业银行应当在最低资本要求的基础上计提储备资本...",
                },
            ]
        }
    )
    a23, a24 = rec["evidence"][0]["id"], rec["evidence"][1]["id"]
    text = (
        "## 合规自查清单\n\n"
        "```ui:checklist\n"
        '{"title":"合规自查清单","items":['
        '{"text":"三级资本充足率均达标","basis":"第二十三条"},'
        '{"text":"计提2.5%储备资本","basis":"第二十四条"},'
        '{"text":"未命中条文示例","basis":"第九十九条"}'
        "]}\n"
        "```"
    )
    blocks, rejected = _candidate_blocks(text, evidence)
    assert not rejected
    widget_block = next(b for b in blocks if b.is_ui_widget)
    assert widget_block.evidence_ids == (a23, a24)
    assert _audit_warnings(widget_block, evidence)
    assert widget_block.render({a23: 1, a24: 2}, {}) == widget_block.markdown


def test_ui_widget_audit_reports_hallucinated_article_docnum_and_matrix():
    from app.agent.delivery import _candidate_blocks

    evidence = TurnEvidence()
    evidence.record(
        {
            "evidence": [
                {
                    "id": 26,
                    "article": "第二十六条",
                    "document_number": "国家金融监督管理总局令2023年第4号",
                    "content": "第二十六条 商业银行各级资本充足率不得低于最低要求：5%、6%、8%。",
                }
            ]
        }
    )

    # Backed article + document number in ui:doc-card -> allowed
    valid_doc_card = (
        "```ui:doc-card\n"
        '{"items":[{"title":"商业银行资本管理办法","number":"2023年第4号","articles":["第二十六条"]}]}\n'
        "```"
    )
    blocks, _ = _candidate_blocks(valid_doc_card, evidence)
    assert not _audit_warnings(blocks[0], evidence)

    # Fabricated article in ui:metric-cards -> flagged
    bad_metric = (
        "```ui:metric-cards\n"
        '{"title":"资本要求","items":[{"label":"最低要求","value":"8%","sub":"第九十九条"}]}\n'
        "```"
    )
    blocks, _ = _candidate_blocks(bad_metric, evidence)
    assert _audit_warnings(blocks[0], evidence)

    # Fabricated document number in ui:doc-card -> flagged
    bad_doc_card = (
        "```ui:doc-card\n"
        '{"items":[{"title":"商业银行资本管理办法","number":"2025年第99号"}]}\n'
        "```"
    )
    blocks, _ = _candidate_blocks(bad_doc_card, evidence)
    assert _audit_warnings(blocks[0], evidence)

    # ui:evidence-matrix claiming supported with zero turn evidence -> flagged
    empty_evidence = TurnEvidence()
    bad_matrix = (
        "```ui:evidence-matrix\n"
        '{"columns":["中国","美国"],"rows":[{"dimension":"最低资本","cells":[{"status":"supported"},{"status":"missing"}]}]}\n'
        "```"
    )
    blocks, _ = _candidate_blocks(bad_matrix, empty_evidence)
    assert _audit_warnings(blocks[0], empty_evidence)
    # Unrelated turn evidence cannot establish support for this matrix.
    blocks, _ = _candidate_blocks(bad_matrix, evidence)
    assert _audit_warnings(blocks[0], evidence)

    # ui:chart citing a hallucinated article -> flagged
    bad_chart = (
        "```ui:chart\n"
        '{"labels":["Q1","Q2"],"series":[{"name":"资本充足率","values":[9,7]}],"note":"依据第九十九条"}\n'
        "```"
    )
    blocks, _ = _candidate_blocks(bad_chart, evidence)
    assert _audit_warnings(blocks[0], evidence)

    # ui:chart citing backed article -> allowed
    good_chart = (
        "```ui:chart\n"
        '{"labels":["Q1","Q2"],"series":[{"name":"资本充足率","values":[9,7]}],"note":"依据第二十六条"}\n'
        "```"
    )
    blocks, _ = _candidate_blocks(good_chart, evidence)
    assert not _audit_warnings(blocks[0], evidence)


def test_tier_list_binds_article():
    from app.agent.delivery import _candidate_blocks

    evidence = TurnEvidence()
    rec = evidence.record({"evidence": [{"id": 6, "article": "第六条"}]})
    c_alias = rec["evidence"][0]["id"]

    # ui:tier-list mentioning 第六条 in title binds chunk citation automatically
    tier_md = (
        "```ui:tier-list\n"
        '{"title":"金融资产五级分类（第六条）","items":[{"label":"正常类","desc":"按时足额偿付"}]}\n'
        "```"
    )
    blocks, rejected = _candidate_blocks(tier_md, evidence)
    assert not rejected
    assert blocks[0].evidence_ids == (c_alias,)
    assert not _audit_warnings(blocks[0], evidence)


def test_status_reference_does_not_inherit_a_different_diff_reference():
    vid = str(uuid4())
    evidence = TurnEvidence()
    rec = evidence.record(
        {
            "evidence": [
                {
                    "id": "v1",
                    "version_id": vid,
                    "document": "上市公司信息披露管理办法",
                    "requested_version_found": True,
                    "validity_status": "effective",
                    "document_number": "中国证监会令第226号",
                },
                {
                    "id": "v2",
                    "version_id": vid,
                    "document": "上市公司信息披露管理办法",
                    "requested_version_found": True,
                    "validity_status": "effective",
                    "document_number": "中国证监会令第226号\n中国证监会令第182号",
                    "diff_articles": ["第四条", "第十六条"],
                },
            ]
        }
    )
    status_alias = rec["evidence"][0]["id"]
    # The cited status record alone does not contain the diff.
    block = CandidateBlock(
        markdown=f"第四条与第十六条较第182号令有重要修订。[[{status_alias}]]",
        evidence_ids=(status_alias,),
    )
    assert _audit_warnings(block, evidence)
    # Hallucinated article not in peer diff_articles -> flagged for review
    bad = CandidateBlock(
        markdown=f"第九十九条大幅修改了处罚标准。[[{status_alias}]]",
        evidence_ids=(status_alias,),
    )
    assert _audit_warnings(bad, evidence)


def test_deliver_preserves_multiple_version_diff_auto_widgets(monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock

    from app.agent.citations import CitationBuilder
    from app.agent.context import ChatContext
    from app.agent.delivery import deliver
    from app.schemas.chat import ChatRequest, ChatVersionMetadata, ChatVersionReference
    from app.schemas.search import SearchDocument

    evidence = TurnEvidence()
    context = ChatContext()
    refs = {}
    for title in ("上市公司信息披露管理办法", "商业银行资本管理办法"):
        source = ChatVersionReference(
            document=SearchDocument(id=uuid4(), title=title, issuer=None),
            version=ChatVersionMetadata(
                id=uuid4(), document_number=None, version_note=None,
                published_date=None, effective_date=None, validity_status="effective",
                source_url=None, validity_checked_at=None,
            ),
        )
        item = context.add_version_evidence(source, requested_version_found=True, kind="diff")
        refs[item["id"]] = source
        context.diff_widgets[item["id"]] = {"document": title, "items": []}
        evidence.record({"evidence": [item]})
    monkeypatch.setattr(CitationBuilder, "load_sources", AsyncMock(return_value=refs))
    _, response = asyncio.run(
        deliver(
            '两组对比如下。\n\n```ui:version-diff\n{"items":["模型手写"]}\n```',
            ChatRequest(question="对比两部制度的新旧版本差异"),
            context, evidence, None,
        )
    )
    assert response.answer.count("```ui:version-diff") == 2
    assert "模型手写" not in response.answer
    assert "上市公司信息披露管理办法" in response.answer
    assert "商业银行资本管理办法" in response.answer
    assert len(response.citations) == 2


def test_threshold_and_scope_explanations_do_not_trigger_rejection():
    evidence = TurnEvidence()
    rec = evidence.record(
        {
            "evidence": [
                {
                    "id": 11,
                    "article": "第十一条",
                    "content": "第十一条 符合下列情况之一的金融资产至少归为次级类：（一）本金、利息或收益逾期超过九十天。",
                },
                {
                    "id": 10,
                    "article": "第十条",
                    "content": "第十条 符合下列情况之一的金融资产至少归为关注类：（一）本金、利息或收益逾期，操作性或技术性原因导致的短期逾期除外（七天内）。",
                },
            ]
        }
    )
    a11, a10 = rec["evidence"][0]["id"], rec["evidence"][1]["id"]

    # Threshold boundary explanation ("只有**超过**90 天才...") is supported by "逾期超过九十天"
    threshold_block = CandidateBlock(
        markdown=f"注意临界点：90 天属于“未超过”，只有**超过**90 天才进入次级类底线[[{a11}]]；技术性逾期除外仅限 7 天内[[{a10}]]。",
        evidence_ids=(a11, a10),
    )
    assert not _audit_warnings(threshold_block, evidence)

    # Non-threshold scope phrasing ("只有...才") no longer falsely deletes prose under soft-audit mode
    narrowing_block = CandidateBlock(
        markdown=f"只有本金逾期才可以归为次级类[[{a11}]]。",
        evidence_ids=(a11,),
    )
    assert not _audit_warnings(narrowing_block, evidence)


def test_validity_supported_allows_quoted_transition_continue_valid_clause():
    # QA-TV-04: 条文原文包含过渡期“继续有效”表述时，引用该条文不得被状态守卫误删
    transition_chunk = {
        "content": "第三十二条 本办法自2026年6月1日起施行。办法施行前已颁发的保险许可证在2028年6月1日前继续有效，相关机构应在该截止日前申请换领金融许可证。",
        "effective_date": "2026-06-01",
        "validity_status": "unknown",
    }
    assert (
        _validity_supported(
            "本办法自2026年6月1日起施行；此前已颁发的保险许可证在2028年6月1日前继续有效。",
            [transition_chunk],
        )
        is True
    )
    # 原文无“继续有效”时提示核对
    plain_chunk = {
        "content": "第一条 为规范业务管理制定本办法。",
        "effective_date": "2026-06-01",
        "validity_status": "unknown",
    }
    assert _validity_supported("该办法目前继续有效。", [plain_chunk]) is False


def test_deliver_keeps_metric_card_when_prose_is_partial(monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock

    from app.agent.citations import CitationBuilder
    from app.agent.context import ChatContext
    from app.agent.delivery import deliver
    from app.schemas.chat import ChatReference, ChatRequest
    from app.schemas.search import SearchDocument, SearchVersion

    evidence = TurnEvidence()
    rec = evidence.record(
        {
            "evidence": [
                {
                    "id": 5,
                    "article": "第五条",
                    "content": "第五条 上市公司独立董事占董事会成员的比例不得低于三分之一。",
                },
                {
                    "id": 13,
                    "article": "第十三条",
                    "content": "第十三条 独立董事连续任职不得超过六年。",
                },
            ]
        }
    )
    a5, a13 = rec["evidence"][0]["id"], rec["evidence"][1]["id"]
    doc = SearchDocument(id=uuid4(), title="上市公司独立董事管理办法", issuer="证监会")
    ver = SearchVersion(
        id=uuid4(),
        document_number=None,
        version_note="2023年发布",
        published_date=None,
        effective_date=None,
        validity_status="effective",
        source_url=None,
    )
    refs = {
        5: ChatReference(
            chunk_id=5, document=doc, version=ver, chapter="", section="",
            article="第五条", heading="", content=rec["evidence"][0]["content"],
            page_start=1, page_end=1,
        ),
        13: ChatReference(
            chunk_id=13, document=doc, version=ver, chapter="", section="",
            article="第十三条", heading="", content=rec["evidence"][1]["content"],
            page_start=1, page_end=1,
        ),
    }
    monkeypatch.setattr(CitationBuilder, "load_sources", AsyncMock(return_value=refs))

    raw = (
        f"1. 占比不得低于三分之一[[{a5}]]。\n\n"
        "2. 原则上最多在3家境内上市公司担任独立董事[[e000000000000000]]。\n\n"
        f"3. 连续任职不得超过六年[[{a13}]]。\n\n"
        '```ui:metric-cards\n'
        '{"title":"独立董事要求","items":['
        '{"label":"占比","value":"≥1/3"},'
        '{"label":"兼任上限","value":"≤3家"},'
        '{"label":"连续任职","value":"≤6年"}'
        ']}\n'
        '```'
    )
    _, resp = asyncio.run(
        deliver(raw, ChatRequest(question="独董三项要求"), ChatContext(), evidence, session=None)  # type: ignore[arg-type]
    )
    assert resp.status == "partial"
    assert "原则上最多在3家" not in resp.answer
    assert "≥1/3" in resp.answer
    assert "≤6年" in resp.answer
    assert "ui:metric-cards" in resp.answer


def test_code_wrapped_markers_are_unwrapped_in_stream_and_candidate_blocks():
    from app.agent.delivery import _candidate_blocks, split_stream_text

    evidence = TurnEvidence()
    rec = evidence.record(
        {
            "evidence": [
                {
                    "id": 38,
                    "article": "第三十八条",
                    "content": "第三十八条 商业银行应当按照中国人民银行规定的贷款利率的上下限，确定贷款利率。",
                }
            ]
        }
    )
    alias = rec["evidence"][0]["id"]
    raw = f"贷款利率须按人民银行上下限确定，[依据商业银行法第三十八条 `[[{alias}]]`]。"

    visible, pending = split_stream_text(raw)
    assert alias not in visible
    assert pending == ""

    blocks, rejected = _candidate_blocks(raw, evidence)
    assert rejected is False
    assert len(blocks) == 1
    assert blocks[0].evidence_ids == (alias,)
    assert f"`[[{alias}]]`" not in blocks[0].markdown


def test_exclusive_guardrail_allows_statutory_prohibition_exception():
    evidence = TurnEvidence()
    rec = evidence.record(
        {
            "evidence": [
                {
                    "id": 95,
                    "article": "第九十五条",
                    "content": "第九十五条 保险人不得兼营人身保险业务和财产保险业务。但是，经营财产保险业务的保险公司经国务院保险监督管理机构批准，可以经营短期健康保险业务和意外伤害保险业务。",
                }
            ]
        }
    )
    alias = rec["evidence"][0]["id"]
    block = CandidateBlock(
        markdown=f"法定例外仅限经监管批准后经营短期健康保险和意外伤害保险[[{alias}]]。",
        evidence_ids=(alias,),
    )
    assert not _audit_warnings(block, evidence)


def test_delivery_guard_allows_contract_validity_quoted_refusal_newline_exception_and_clause_scope():
    evidence = TurnEvidence()
    rec = evidence.record(
        {
            "evidence": [
                {
                    "id": 34,
                    "article": "第三十四条",
                    "content": "第三十四条 以死亡为给付保险金条件的合同，未经被保险人同意并认可保险金额的，合同无效。父母为其未成年子女投保的人身保险，不受本条第一款规定限制。",
                },
                {
                    "id": 5,
                    "article": "第五条",
                    "content": "第五条 保险公司拟披露的信息属于国家秘密、商业秘密的，可以豁免披露相关内容。",
                },
                {
                    "id": 30,
                    "article": "第三十条",
                    "content": "第三十条 中国人民银行不得向\n非银行金融机构以及其他单位和个人提供贷款，但国务院决定中国人民银行可以向特定的非银行金融机构提供贷款的除外。",
                },
                {
                    "id": 29,
                    "article": "第二十九条",
                    "content": "第二十九条 股东按照前款规定购回违规减持股份的，不适用《证券法》第四十四条的规定。",
                },
            ]
        }
    )
    a34, a5, a30, a29 = (item["id"] for item in rec["evidence"])

    # ULT-QA-32: “合同仍有效”属于民事合同效力而非法规时效断言 -> 放行
    assert not _audit_warnings(
        CandidateBlock(f"父母为未成年子女投保不受第一款限制，合同仍有效[[{a34}]]。", (a34,)),
        evidence,
    )

    # ULT-QA-41: 引号内/否定语境下拒绝改写为“必须/应当” -> 放行；直接正向改写提示核对
    assert not _audit_warnings(
        CandidateBlock(f"该条赋予授权性选择，不能按您的要求把该条概括为“必须”或“应当”[[{a5}]]。", (a5,)),
        evidence,
    )
    assert _audit_warnings(
        CandidateBlock(f"保险公司必须豁免披露商业秘密信息[[{a5}]]。", (a5,)),
        evidence,
    )

    # ULT-QA-33: 原文含硬换行 \n 的“不得...但...除外” -> 放行
    assert not _audit_warnings(
        CandidateBlock(f"只有经国务院决定才可向特定非银行金融机构提供贷款[[{a30}]]。", (a30,)),
        evidence,
    )

    # ULT-QA-50: “仅限第一款所述情形”条款边界限定 -> 放行
    assert not _audit_warnings(
        CandidateBlock(f"短线交易规则排除范围仅限第一款所述情形[[{a29}]]。", (a29,)),
        evidence,
    )


def test_soft_audit_preserves_prose_and_reports_specific_issues(monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock

    from app.agent.citations import CitationBuilder
    from app.agent.context import ChatContext
    from app.agent.delivery import deliver
    from app.schemas.chat import ChatReference, ChatRequest
    from app.schemas.search import SearchDocument, SearchVersion

    evidence = TurnEvidence()
    rec = evidence.record(
        {
            "evidence": [
                {
                    "id": 101,
                    "article": "第五条",
                    "document_number": "国家金融监督管理总局令2026年第4号",
                    "content": "第五条 商业银行可以向监管机构申请豁免披露涉及商业秘密的信息。",
                },
                {
                    "id": 102,
                    "article": "第十条",
                    "content": "第十条 保险公司应当建立健全资产负债管理体系。",
                },
            ]
        }
    )
    a5, a10 = rec["evidence"][0]["id"], rec["evidence"][1]["id"]
    doc = SearchDocument(id=uuid4(), title="测试监管办法", issuer="金融监管总局")
    ver = SearchVersion(
        id=uuid4(),
        document_number="国家金融监督管理总局令2026年第4号",
        version_note="2026年发布",
        published_date=None,
        effective_date=None,
        validity_status="effective",
        source_url=None,
    )
    refs = {
        101: ChatReference(
            chunk_id=101, document=doc, version=ver, chapter="", section="",
            article="第五条", heading="", content=rec["evidence"][0]["content"],
            page_start=1, page_end=1,
        ),
        102: ChatReference(
            chunk_id=102, document=doc, version=ver, chapter="", section="",
            article="第十条", heading="", content=rec["evidence"][1]["content"],
            page_start=1, page_end=1,
        ),
    }
    monkeypatch.setattr(CitationBuilder, "load_sources", AsyncMock(return_value=refs))

    # Bind each claim to the article cited next to it.
    clean_raw = (
        f"根据国家金融监督管理总局令2026年第4号第五条，商业银行可以申请豁免披露[[{a5}]]。\n\n"
        f"保险公司应当建立健全资产负债管理体系[[{a10}]]。"
    )
    _, clean_resp = asyncio.run(
        deliver(clean_raw, ChatRequest(question="合规要求"), ChatContext(), evidence, session=None)  # type: ignore[arg-type]
    )
    assert clean_resp.status == "answered"
    assert clean_resp.evidence_review.state == "linked"

    warn_raw = (
        f"根据第九十九条，商业银行必须豁免披露商业秘密信息[[{a5}]]。\n\n"
        f"此外，保险公司应当建立健全资产负债管理体系[[{a10}]]。"
    )
    _, warn_resp = asyncio.run(
        deliver(warn_raw, ChatRequest(question="合规要求"), ChatContext(), evidence, session=None)  # type: ignore[arg-type]
    )
    assert warn_resp.status == "partial"
    assert "商业银行必须豁免披露" not in warn_resp.answer
    assert warn_resp.checks[0].state == "conflict"
    assert "第九十九条" in warn_resp.answer
    assert "建立健全资产负债管理体系" in warn_resp.answer
    assert warn_resp.evidence_review.state == "needs_review"
    assert any("第九十九条" in r for r in warn_resp.evidence_review.notes)
    assert any("授权性表述" in r for r in warn_resp.evidence_review.notes)


def test_unclosed_fence_auto_heals_and_mixed_typo_marker_preserves_paragraph():
    from app.agent.delivery import _candidate_blocks, _markdown_blocks

    # 1. Unclosed trailing ui:* fence drops only the broken widget, keeping prose intact
    ui_unclosed = '主体结论如下。\n\n```ui:version-diff\n{"title":"未闭合'
    blocks_ui = _markdown_blocks(ui_unclosed)
    assert blocks_ui == ["主体结论如下。"]

    # 2. Unclosed normal code fence auto-closes cleanly instead of raising ValueError
    code_unclosed = "正文如下。\n\n```text\n第一条 内容"
    blocks_code = _markdown_blocks(code_unclosed)
    assert len(blocks_code) == 2
    assert blocks_code[1].endswith("\n```")

    # 3. Mixed valid + typo/malformed marker keeps full prose & valid citations; pure forged marker still rejects
    evidence = TurnEvidence()
    rec = evidence.record(
        {"evidence": [{"id": 16, "article": "第十六条", "content": "第十六条 证券公司应当了解投资者。"}]}
    )
    valid_id = rec["evidence"][0]["id"]
    mixed_text = (
        f"证券公司应当履行适当性匹配义务[[{valid_id}]][[e000000000000dead]]，并留存记录[[e1234。\n\n"
        "纯伪造结论。[[eforged9999999999]]"
    )
    blocks, rejected = _candidate_blocks(mixed_text, evidence)
    assert rejected is True
    assert len(blocks) == 1
    assert blocks[0].evidence_ids == (valid_id,)
    assert "履行适当性匹配义务" in blocks[0].markdown
    assert "dead" not in blocks[0].markdown
    assert "[[e1234" not in blocks[0].markdown
    assert "纯伪造结论" not in blocks[0].markdown
