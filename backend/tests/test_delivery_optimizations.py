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
