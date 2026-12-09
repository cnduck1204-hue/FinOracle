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
