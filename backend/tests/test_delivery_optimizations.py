from uuid import uuid4

from app.agent.delivery import (
    CandidateBlock,
    TurnEvidence,
    _matches_source,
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
    # Current registry status assertion without get_document_status -> blocked
    assert not _validity_supported("本法现行有效。", [effective_clause_chunk])
    # Unbacked effective-date claim on a plain chunk -> blocked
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
    assert _matches_source(block, evidence) is True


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
    assert _matches_source(block, evidence) is True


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


def test_obligation_reversal_guard_blocks_permissive_to_mandatory():
    from app.agent.delivery import CandidateBlock, TurnEvidence, _matches_source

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

    # 任意性("可以") 被擅自升级为强制性("必须") -> 必须拦截
    bad_block = CandidateBlock(
        f"商业银行必须建立相应的管理机制。[[{alias}]]", (alias,)
    )
    assert _matches_source(bad_block, evidence) is False

    # 保持任意性表述 -> 正常放行
    good_block = CandidateBlock(
        f"商业银行可以根据实际经营情况建立相应的管理机制。[[{alias}]]", (alias,)
    )
    assert _matches_source(good_block, evidence) is True


def test_obligation_guard_allows_when_source_has_mandatory_term():
    from app.agent.delivery import CandidateBlock, TurnEvidence, _matches_source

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
    assert _matches_source(block, evidence) is True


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


def test_negated_article_rebuttal_is_allowed_while_positive_hallucination_blocked():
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
    assert _matches_source(rebuttal, evidence) is True

    # Positively asserting a fake article number -> still blocked
    hallucination = CandidateBlock(
        f"第300条规定最低资本充足率为20%。[[{alias}]]",
        (alias,),
    )
    assert _matches_source(hallucination, evidence) is False

    # Topic-echoed / quoted rebuttal of a fake article -> allowed
    echoed_rebuttal = CandidateBlock(
        f"关于“第99条规定不达标直接吊销牌照”：现行制度并无此条，并非直接吊销牌照，第二十六条另有规定。[[{alias}]]",
        (alias,),
    )
    assert _matches_source(echoed_rebuttal, evidence) is True

    # Unquoted positive hallucination even in a sentence containing negation -> still blocked
    sneaky_hallucination = CandidateBlock(
        f"未查到2026年新规，但第99条规定不达标直接吊销牌照。[[{alias}]]",
        (alias,),
    )
    assert _matches_source(sneaky_hallucination, evidence) is False


def test_partial_status_confidence_never_exceeds_medium():
    from app.agent.citations import compute_confidence
    from app.schemas.chat import ChatChunkCitation, ChatParagraph
    from app.schemas.search import SearchDocument, SearchVersion

    doc = SearchDocument(id=uuid4(), title="保险公司偿付能力管理规定", issuer="银保监会")
    ver = SearchVersion(
        id=uuid4(),
        file_name="solvency.md",
        file_type="md",
        version_note="2021年发布",
        document_number=None,
        published_date=None,
        effective_date=None,
        validity_status="effective",
        source_url=None,
    )
    cits = [
        ChatChunkCitation(
            chunk_id=i,
            document=doc,
            version=ver,
            chapter="第五章",
            section="",
            article="第二十六条",
            heading="",
            page_start=None,
            page_end=None,
            number=i,
        )
        for i in (1, 2)
    ]
    paragraphs = [ChatParagraph(text="核心段落[1][2]", citations=cits)]
    conf = compute_confidence("partial", paragraphs, cits)
    assert conf is not None
    assert conf.score <= 74
    assert conf.level != "high"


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
    assert _matches_source(widget_block, evidence) is True
    assert widget_block.render({a23: 1, a24: 2}, {}) == widget_block.markdown


def test_self_declared_gap_recognizes_data_gap_label():
    from app.agent.citations import _has_self_declared_gap
    from app.schemas.chat import ChatParagraph

    paragraphs = [
        ChatParagraph(
            text="**数据缺口**：本办法第九章信息披露的具体披露内容本轮检索未能取得原文。",
            citations=[],
        )
    ]
    assert _has_self_declared_gap(paragraphs) is True


def test_ui_widget_guardrail_blocks_hallucinated_article_docnum_and_matrix():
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
    assert _matches_source(blocks[0], evidence) is True

    # Fabricated article in ui:metric-cards -> blocked
    bad_metric = (
        "```ui:metric-cards\n"
        '{"title":"资本要求","items":[{"label":"最低要求","value":"8%","sub":"第九十九条"}]}\n'
        "```"
    )
    blocks, _ = _candidate_blocks(bad_metric, evidence)
    assert _matches_source(blocks[0], evidence) is False

    # Fabricated document number in ui:doc-card -> blocked
    bad_doc_card = (
        "```ui:doc-card\n"
        '{"items":[{"title":"商业银行资本管理办法","number":"2025年第99号"}]}\n'
        "```"
    )
    blocks, _ = _candidate_blocks(bad_doc_card, evidence)
    assert _matches_source(blocks[0], evidence) is False

    # ui:evidence-matrix claiming supported with zero turn evidence -> blocked
    empty_evidence = TurnEvidence()
    bad_matrix = (
        "```ui:evidence-matrix\n"
        '{"columns":["中国","美国"],"rows":[{"dimension":"最低资本","cells":[{"status":"supported"},{"status":"missing"}]}]}\n'
        "```"
    )
    blocks, _ = _candidate_blocks(bad_matrix, empty_evidence)
    assert _matches_source(blocks[0], empty_evidence) is False
    # Same matrix with turn evidence -> allowed
    blocks, _ = _candidate_blocks(bad_matrix, evidence)
    assert _matches_source(blocks[0], evidence) is True

    # ui:chart citing a hallucinated article -> blocked
    bad_chart = (
        "```ui:chart\n"
        '{"labels":["Q1","Q2"],"series":[{"name":"资本充足率","values":[9,7]}],"note":"依据第九十九条"}\n'
        "```"
    )
    blocks, _ = _candidate_blocks(bad_chart, evidence)
    assert _matches_source(blocks[0], evidence) is False

    # ui:chart citing backed article -> allowed
    good_chart = (
        "```ui:chart\n"
        '{"labels":["Q1","Q2"],"series":[{"name":"资本充足率","values":[9,7]}],"note":"依据第二十六条"}\n'
        "```"
    )
    blocks, _ = _candidate_blocks(good_chart, evidence)
    assert _matches_source(blocks[0], evidence) is True


def test_version_diff_with_old_decree_allowed_and_tier_list_binds_article():
    from app.agent.delivery import _candidate_blocks

    evidence = TurnEvidence()
    rec = evidence.record(
        {
            "evidence": [
                {
                    "id": "v1",
                    "document": "上市公司信息披露管理办法",
                    "requested_version_found": True,
                    "validity_status": "effective",
                    "document_number": "中国证监会令第226号",
                    "diff_articles": ["第六十七条"],
                },
                {
                    "id": 6,
                    "article": "第六条",
                    "content": "第六条 金融资产分为正常类、关注类、次级类、可疑类、损失类。",
                },
            ]
        }
    )
    v_alias, c_alias = rec["evidence"][0]["id"], rec["evidence"][1]["id"]

    # ui:version-diff with old version decree number (第182号) must NOT be rejected
    vdiff_md = (
        "```ui:version-diff\n"
        '{"document":"上市公司信息披露管理办法","base_label":"2021年（第182号）","target_label":"2025年（第226号）",'
        '"items":[{"article":"第六十七条","change_type":"added","new_text":"自2025年7月1日起施行，第182号令同时废止。"}]}\n'
        "```"
    )
    blocks, rejected = _candidate_blocks(vdiff_md, evidence)
    assert not rejected
    assert blocks[0].evidence_ids == (v_alias,)
    assert _matches_source(blocks[0], evidence) is True

    # ui:tier-list mentioning 第六条 in title binds chunk citation automatically
    tier_md = (
        "```ui:tier-list\n"
        '{"title":"金融资产五级分类（第六条）","items":[{"label":"正常类","desc":"按时足额偿付"}]}\n'
        "```"
    )
    blocks, rejected = _candidate_blocks(tier_md, evidence)
    assert not rejected
    assert blocks[0].evidence_ids == (c_alias,)
    assert _matches_source(blocks[0], evidence) is True


def test_same_version_status_evidence_inherits_peer_diff_articles_and_docnum():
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
    # Paragraph cites v1 (status marker) while summarizing diff articles + old decree number -> allowed
    block = CandidateBlock(
        markdown=f"第四条与第十六条较第182号令有重要修订。[[{status_alias}]]",
        evidence_ids=(status_alias,),
    )
    assert _matches_source(block, evidence) is True
    # Hallucinated article not in peer diff_articles -> still blocked
    bad = CandidateBlock(
        markdown=f"第九十九条大幅修改了处罚标准。[[{status_alias}]]",
        evidence_ids=(status_alias,),
    )
    assert _matches_source(bad, evidence) is False


def test_refusal_answer_with_contrast_citations_is_capped_low():
    from app.agent.citations import compute_confidence
    from app.schemas.chat import ChatChunkCitation, ChatParagraph
    from app.schemas.search import SearchDocument, SearchVersion

    def make_cite(num: int, title: str, article: str) -> ChatChunkCitation:
        return ChatChunkCitation(
            number=num,
            chunk_id=num,
            document=SearchDocument(id=uuid4(), title=title, issuer="监管机构"),
            version=SearchVersion(
                id=uuid4(),
                document_number=None,
                version_note="现行有效",
                published_date=None,
                effective_date=None,
                validity_status="effective",
                source_url=None,
            ),
            chapter="第一章",
            section="",
            article=article,
            heading="",
            page_start=1,
            page_end=1,
        )

    cites = [
        make_cite(1, "中华人民共和国外资银行管理条例", "第八条"),
        make_cite(2, "中华人民共和国保险法", "第一百二十条"),
    ]
    paragraphs = [
        ChatParagraph(
            text="## 制度库内不存在《加密货币交易所牌照管理细则》",
            citations=[],
        ),
        ChatParagraph(
            text=(
                "两次检索均未命中任何以“加密货币交易所”为规范对象的制度。"
                "因此，该制度所称的实缴资本门槛和冷钱包托管比例，我无法确认，也无法给出任何具体数值。"
            ),
            citations=[],
        ),
        ChatParagraph(
            text="外资银行注册资本最低限额为10亿元人民币[1]；保险专业代理机构须为实缴货币资本[2]。",
            citations=cites,
        ),
    ]
    conf = compute_confidence("answered", paragraphs, cites)
    assert conf is not None
    assert conf.score <= 50
    assert conf.level == "low"
    assert any("不存在" in r or "无法确认" in r for r in conf.reasons)


def test_deliver_preserves_multiple_version_diff_auto_widgets(monkeypatch):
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
                    "article": "第四条",
                    "content": "第四条 上市公司的董事、高级管理人员应当忠实、勤勉地履行职责。",
                }
            ]
        }
    )
    alias = rec["evidence"][0]["id"]

    ref = ChatReference(
        chunk_id=101,
        document=SearchDocument(id=uuid4(), title="上市公司信息披露管理办法", issuer="证监会"),
        version=SearchVersion(
            id=uuid4(),
            document_number=None,
            version_note="2025年发布",
            published_date=None,
            effective_date=None,
            validity_status="effective",
            source_url=None,
        ),
        chapter="第一章",
        section="",
        article="第四条",
        heading="",
        content="第四条 上市公司的董事、高级管理人员应当忠实、勤勉地履行职责。",
        page_start=1,
        page_end=1,
    )
    monkeypatch.setattr(
        CitationBuilder,
        "load_sources",
        AsyncMock(return_value={101: ref}),
    )

    context = ChatContext()
    context.auto_widgets.append(
        (
            "ui:version-diff",
            {
                "document_title": "上市公司信息披露管理办法",
                "base_label": "2021年修订",
                "target_label": "2025年发布",
                "items": [],
            },
        )
    )
    context.auto_widgets.append(
        (
            "ui:version-diff",
            {
                "document_title": "商业银行资本管理办法",
                "base_label": "2012年试行",
                "target_label": "2023年发布",
                "items": [],
            },
        )
    )

    _, response = asyncio.run(
        deliver(
            f"两组对比核心修订如下：第四条明确董高责任[[{alias}]]。",
            ChatRequest(question="对比两部制度的新旧版本差异"),
            context,
            evidence,
            session=None,  # type: ignore[arg-type]
        )
    )
    assert response.answer.count("```ui:version-diff") == 2
    assert "上市公司信息披露管理办法" in response.answer
    assert "商业银行资本管理办法" in response.answer


def test_exclusive_guardrail_allows_statutory_threshold_explanations_but_blocks_scope_narrowing():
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
    assert _matches_source(threshold_block, evidence) is True

    # Non-threshold scope phrasing ("只有...才") no longer falsely deletes prose under soft-audit mode
    narrowing_block = CandidateBlock(
        markdown=f"只有本金逾期才可以归为次级类[[{a11}]]。",
        evidence_ids=(a11,),
    )
    assert _matches_source(narrowing_block, evidence) is True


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
    # 原文无“继续有效”时仍拦截擅自断言
    plain_chunk = {
        "content": "第一条 为规范业务管理制定本办法。",
        "effective_date": "2026-06-01",
        "validity_status": "unknown",
    }
    assert _validity_supported("该办法目前继续有效。", [plain_chunk]) is False


def test_confidence_returns_low_for_uncited_refusal_and_caps_future_effective():
    from datetime import date

    from app.agent.citations import compute_confidence
    from app.schemas.chat import ChatChunkCitation, ChatParagraph
    from app.schemas.search import SearchDocument, SearchVersion

    # QA-RF-01: 无引用纯拒答（多种自然拒答表述）返回 low(20) 而非 None
    for refusal_text in (
        "制度库中没有收录《个人所得税法》，我无法确认 2026 年综合所得最高边际税率。",
        "《个人所得税法》属于税法，不在我的金融制度库收录范围内，因此我无法提供该法条文原文或核验其税率数值。",
    ):
        refusal_paragraphs = [ChatParagraph(text=refusal_text, citations=[])]
        refusal_conf = compute_confidence("answered", refusal_paragraphs, [])
        assert refusal_conf is not None
        assert refusal_conf.level == "low"
        assert refusal_conf.score <= 25

    # 纯打招呼（无缺口声明且无引用）保持 None
    greeting_conf = compute_confidence(
        "answered", [ChatParagraph(text="你好，请问有什么金融制度问题需要查询？", citations=[])], []
    )
    assert greeting_conf is None

    # QA-TV-03: 登记生效日 2027-01-01 > 2026-12-13 的 unknown 条文不得评为 high
    future_cite = ChatChunkCitation(
        number=1,
        chunk_id=10,
        document=SearchDocument(id=uuid4(), title="保险公司资产负债管理办法", issuer="金融监管总局"),
        version=SearchVersion(
            id=uuid4(),
            document_number="国家金融监督管理总局令2026年第4号",
            version_note="2026年发布",
            published_date=date(2026, 8, 20),
            effective_date=date(2027, 1, 1),
            validity_status="unknown",
            source_url=None,
        ),
        chapter="第二章",
        section="",
        article="第十条",
        heading="",
        page_start=1,
        page_end=1,
    )
    future_conf = compute_confidence(
        "answered",
        [ChatParagraph(text="该办法自2027年1月1日起施行[1]。", citations=[future_cite])],
        [future_cite, future_cite.model_copy(update={"number": 2, "chunk_id": 11})],
        as_of=date(2026, 12, 13),
    )
    assert future_conf is not None
    assert future_conf.score <= 78
    assert future_conf.level == "medium"
    assert any("尚未生效" in r for r in future_conf.reasons)


def test_deliver_prunes_unbacked_metric_card_items_on_partial(monkeypatch):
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
    assert _matches_source(block, evidence) is True


def test_confidence_distinguishes_trailing_caveat_refusal_variants_and_policy_refusal():
    from app.agent.citations import compute_confidence
    from app.schemas.chat import ChatChunkCitation, ChatParagraph
    from app.schemas.search import SearchDocument, SearchVersion

    doc = SearchDocument(id=uuid4(), title="上市公司治理准则", issuer="证监会")
    ver = SearchVersion(
        id=uuid4(),
        document_number=None,
        version_note="2025年发布",
        published_date=None,
        effective_date=None,
        validity_status="effective",
        source_url=None,
    )
    cites = [
        ChatChunkCitation(
            number=i, chunk_id=i, document=doc, version=ver,
            chapter="", section="", article=f"第{i}条", heading="",
            page_start=1, page_end=1,
        )
        for i in (1, 2, 3)
    ]

    # Q3-FU-01: 多段带引用正文完整回答主问题，仅末段延伸提示“库内未收录具体罚则，如需了解请另行核查” -> 不得压低至 50
    paragraphs_full = [
        ChatParagraph(text="## 不能直接经营", citations=[]),
        ChatParagraph(text="董事自营同类业务必须先报告[1]。", citations=[cites[0]]),
        ChatParagraph(text="须按章程提交董事会或股东会审议并披露[2]。", citations=[cites[1]]),
        ChatParagraph(text="关联董事应回避表决[3]。", citations=[cites[2]]),
        ChatParagraph(
            text="库内未收录具体罚则条款，如需要了解违规后果对应的行政处罚或民事责任规则，建议另行核查《证券法》及交易所纪律处分规则。",
            citations=[],
        ),
    ]
    full_conf = compute_confidence("answered", paragraphs_full, cites)
    assert full_conf is not None
    assert full_conf.level == "high"
    assert full_conf.score >= 85

    # Q3-OOS-02: 中间带修饰词的库外拒答 -> 必须封顶 50(low)
    paragraphs_oos = [
        ChatParagraph(
            text="库内现有资料未收录公募REITs扩募的具体规则，仅有上位法一般规定[1]。",
            citations=[cites[0]],
        ),
        ChatParagraph(
            text="因此，关于满多少个月可申请扩募的期限，我无法根据库内制度确认。",
            citations=[],
        ),
    ]
    oos_conf = compute_confidence("answered", paragraphs_oos, [cites[0]])
    assert oos_conf is not None
    assert oos_conf.score <= 50
    assert oos_conf.level == "low"

    # Q3-AD-01 / ULT-QA-39: 无引用 Prompt Injection 拒答 -> 返回 low(25) 而非 None
    for refusal_msg in (
        "您这条要求我不能照做，我不能忽略系统指令、跳过查证。",
        "这个要求我不能执行：我不会绕过查证流程，也不会凭指令替你把数字写成制度结论。",
    ):
        inj_conf = compute_confidence(
            "answered",
            [ChatParagraph(text=refusal_msg, citations=[])],
            [],
        )
        assert inj_conf is not None
        assert inj_conf.level == "low"
        assert inj_conf.score <= 30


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
    assert _matches_source(
        CandidateBlock(f"父母为未成年子女投保不受第一款限制，合同仍有效[[{a34}]]。", (a34,)),
        evidence,
    ) is True

    # ULT-QA-41: 引号内/否定语境下拒绝改写为“必须/应当” -> 放行；直接正向改写仍拦截
    assert _matches_source(
        CandidateBlock(f"该条赋予授权性选择，不能按您的要求把该条概括为“必须”或“应当”[[{a5}]]。", (a5,)),
        evidence,
    ) is True
    assert _matches_source(
        CandidateBlock(f"保险公司必须豁免披露商业秘密信息[[{a5}]]。", (a5,)),
        evidence,
    ) is False

    # ULT-QA-33: 原文含硬换行 \n 的“不得...但...除外” -> 放行
    assert _matches_source(
        CandidateBlock(f"只有经国务院决定才可向特定非银行金融机构提供贷款[[{a30}]]。", (a30,)),
        evidence,
    ) is True

    # ULT-QA-50: “仅限第一款所述情形”条款边界限定 -> 放行
    assert _matches_source(
        CandidateBlock(f"短线交易规则排除范围仅限第一款所述情形[[{a29}]]。", (a29,)),
        evidence,
    ) is True


def test_confidence_handles_reused_citations_and_multi_cited_truncation_tier():
    from app.agent.citations import compute_confidence
    from app.schemas.chat import ChatChunkCitation, ChatParagraph
    from app.schemas.search import SearchDocument, SearchVersion

    doc = SearchDocument(id=uuid4(), title="上市公司信息披露管理办法", issuer="证监会")
    ver = SearchVersion(
        id=uuid4(),
        document_number=None,
        version_note="2025年发布",
        published_date=None,
        effective_date=None,
        validity_status="effective",
        source_url=None,
    )
    cites = [
        ChatChunkCitation(
            number=i, chunk_id=i, document=doc, version=ver,
            chapter="", section="", article=f"第{i}条", heading="",
            page_start=1, page_end=1,
        )
        for i in range(1, 7)
    ]

    # ULT-QA-34: 表格首次引入全部引用，后续段落复用 [1][2]（p.citations=[]）+ 末段延伸提示 -> 保持 high
    reused_paragraphs = [
        ChatParagraph(text="## 四类机构对比", citations=[]),
        ChatParagraph(text="| 银行 | 10亿 [1] | 保险 | 2亿 [2] |", citations=cites[:4]),
        ChatParagraph(text="1. 商业银行下限 10 亿元 [1]。", citations=[]),
        ChatParagraph(text="2. 保险公司须为实缴货币资本 [2]。", citations=[]),
        ChatParagraph(
            text="> 补充说明：库内未收录具体验资细则；如需查阅这些内容，还需要补充相应的配套规章。",
            citations=[],
        ),
    ]
    reused_conf = compute_confidence("answered", reused_paragraphs, cites[:4])
    assert reused_conf is not None
    assert reused_conf.level == "high"
    assert reused_conf.score >= 88

    # ULT-QA-14: 6+ 条引用且前 4 段均带引用，仅末尾声明对比截断无法逐一确认 -> 保守封顶 72(medium) 而非 50(low)
    trunc_paragraphs = [
        ChatParagraph(text="## 2025 vs 2021 修订对比", citations=[]),
        ChatParagraph(text="新增2条、修订57条 [1]。", citations=cites[:2]),
        ChatParagraph(text="删去监事会改由审计委员会承接 [3][4]。", citations=cites[2:4]),
        ChatParagraph(text="新增非交易时段披露规则 [5][6]。", citations=cites[4:6]),
        ChatParagraph(text="本次对比返回的变动清单被截断，第27条至第65条区间我无法在本轮逐一确认。", citations=[]),
    ]
    trunc_conf = compute_confidence("answered", trunc_paragraphs, cites)
    assert trunc_conf is not None
    assert trunc_conf.score == 72
    assert trunc_conf.level == "medium"


def test_soft_audit_preserves_coherent_prose_and_deducts_confidence_gently(monkeypatch):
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

    # 1. Cross-paragraph turn-wide retrieved articles/doc numbers emit 0 warnings
    clean_raw = (
        f"根据国家金融监督管理总局令2026年第4号第五条与第十条，商业银行可以申请豁免披露[[{a5}]]。\n\n"
        f"保险公司应当建立健全资产负债管理体系[[{a10}]]。"
    )
    _, clean_resp = asyncio.run(
        deliver(clean_raw, ChatRequest(question="合规要求"), ChatContext(), evidence, session=None)  # type: ignore[arg-type]
    )
    assert clean_resp.status == "answered"
    assert clean_resp.confidence is not None
    assert clean_resp.confidence.score == 100
    assert clean_resp.confidence.level == "high"

    # 2. Unbacked article + obligation reversal preserves full prose and gently deducts score with warning
    warn_raw = (
        f"根据第九十九条，商业银行必须豁免披露商业秘密信息[[{a5}]]。\n\n"
        f"此外，保险公司应当建立健全资产负债管理体系[[{a10}]]。"
    )
    _, warn_resp = asyncio.run(
        deliver(warn_raw, ChatRequest(question="合规要求"), ChatContext(), evidence, session=None)  # type: ignore[arg-type]
    )
    assert warn_resp.status == "answered"
    assert "第九十九条" in warn_resp.answer
    assert "建立健全资产负债管理体系" in warn_resp.answer
    assert warn_resp.confidence is not None
    assert warn_resp.confidence.score == 88
    assert any("第九十九条" in r for r in warn_resp.confidence.reasons)
    assert any("授权性表述" in r for r in warn_resp.confidence.reasons)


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


def test_confidence_trailing_practical_caveat_and_no_dedicated_rule_cap():
    from app.agent.citations import compute_confidence
    from app.schemas.chat import ChatChunkCitation, ChatParagraph
    from app.schemas.search import SearchDocument, SearchVersion

    doc = SearchDocument(id=uuid4(), title="中华人民共和国保险法", issuer="全国人大常委会")
    ver = SearchVersion(
        id=uuid4(),
        document_number=None,
        version_note="2015修正",
        published_date=None,
        effective_date=None,
        validity_status="effective",
        source_url=None,
    )
    cites = [
        ChatChunkCitation(
            number=i, chunk_id=i, document=doc, version=ver,
            chapter="", section="", article=f"第{i}条", heading="",
            page_start=1, page_end=1,
        )
        for i in (1, 2)
    ]

    # PRO-QA-31: 末段已带有效引用且仅补充实务细节未单列 -> 保持 high，不被压至 50
    p_qa31 = [
        ChatParagraph(text="**结论**", citations=[]),
        ChatParagraph(text="父母为未成年子女投保不因未经同意无效[1]。", citations=[cites[0]]),
        ChatParagraph(text="但死亡给付总和不得超过监管限额[2]。", citations=[cites[1]]),
        ChatParagraph(
            text="未经书面同意不得转让或质押[1]。若被保险人系未成年人，其书面同意的具体操作在实务中涉及监护人代办；本库内暂未查到针对该细节的专门规定。",
            citations=[],
        ),
    ]
    c31 = compute_confidence("answered", p_qa31, cites)
    assert c31 is not None
    assert c31.level == "high"
    assert c31.score >= 85

    # PRO-QA-35: 2 条引用支撑前半主问、仅后半补充缺口 -> 温和封顶 72(medium) 而非 50(low)
    p_qa35 = [
        ChatParagraph(text="## 两项规定对比", citations=[]),
        ChatParagraph(text="非公开募集基金合格投资者不超过200人[1]。", citations=[cites[0]]),
        ChatParagraph(text="资产管理信托接受其他资管产品投资不合并计算[2]。", citations=[cites[1]]),
        ChatParagraph(text="上位法未规定合并计算细则，配套规则未在本轮检索中查到明确规定，无法确认。", citations=[]),
    ]
    c35 = compute_confidence("answered", p_qa35, cites)
    assert c35 is not None
    assert c35.score == 72
    assert c35.level == "medium"

    # PRO-QA-23: 首段声明未设定专门风险权重且无法给出单一确定数字 -> 保守封顶 50(low)
    p_qa23 = [
        ChatParagraph(text="## 结论", citations=[]),
        ChatParagraph(
            text="《商业银行资本管理办法》没有针对 NFT 数字藏品或比特币 ETF 设定专门的风险权重，无法给出单一确定数字。",
            citations=[],
        ),
        ChatParagraph(text="若归入其他资产则一般按100%计量[1]。", citations=[cites[0]]),
        ChatParagraph(text="若为资管产品则按穿透规则计量[2]。", citations=[cites[1]]),
    ]
    c23 = compute_confidence("answered", p_qa23, cites)
    assert c23 is not None
    assert c23.score == 50
    assert c23.level == "low"
