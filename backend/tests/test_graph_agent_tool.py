"""问答 Agent 的 get_related_documents：只返回条文写明的关系，并给出可引用的证据。"""

from uuid import UUID

import pytest
from sqlalchemy import select

from app.agent.context import ChatContext
from app.agent.delivery import TurnEvidence
from app.agent.relations import MAX_RELATIONS, RelatedArguments, get_related_documents
from app.agent.tools import (
    RELATED_TOOL,
    TOOL_DEFINITIONS,
    ChatTools,
    parse_tool_arguments,
    tool_summary,
    tool_target,
)
from app.graph import canonical_key
from app.models import DocumentChunk, DocumentRelation
from app.schemas.chat import ChatRequest
from app.services.graph_build import build_version_relations
from tests.test_graph_build import add_document
from tests.worker_support import run_with_database

COMPLIANCE = "金融机构合规管理办法"
OLD_GUIDE = "商业银行合规风险管理指引"


async def seed(env):
    """合规办法废止了旧指引（旧指引在库内），某办法引用了合规办法。"""
    async with env.sessions() as session, session.begin():
        old, old_version = await add_document(
            session,
            OLD_GUIDE,
            number="银监发〔2006〕76号",
            chunks=["第一条 旧的合规风险管理要求。"],
        )
        main, main_version = await add_document(
            session,
            COMPLIANCE,
            chunks=[
                "第一条 为提高合规管理水平，根据《中华人民共和国银行业监督管理法》制定本办法。",
                "第七十条 本办法自2024年起施行。《商业银行合规风险管理指引》（银监发〔2006〕76号）同时废止。",
            ],
        )
        citing, citing_version = await add_document(
            session,
            "某监管办法",
            chunks=["第三条 依照《金融机构合规管理办法》第七十条执行。"],
        )
        for version in (old_version, main_version, citing_version):
            await build_version_relations(session, version.id)
    return old, main, citing


def tool(arguments):
    return RelatedArguments.model_validate(arguments)


def run(tmp_path, scenario):
    return run_with_database(tmp_path, scenario)


def test_a_document_reports_what_it_repeals_and_who_cites_it(tmp_path):
    async def scenario(env):
        old, main, citing = await seed(env)
        context = ChatContext()
        async with env.sessions() as session:
            result = await get_related_documents(
                tool({"document": COMPLIANCE}), None, session, context
            )

        assert result["document"]["title"] == COMPLIANCE
        by_relation = {item["relation"]: item for item in result["relations"]}
        repeals = by_relation["repeals"]
        assert repeals["direction"] == "outgoing"
        assert repeals["statement"] == f"《{COMPLIANCE}》废止《{OLD_GUIDE}》"
        assert repeals["counterpart"] == {
            "title": OLD_GUIDE,
            "document_id": str(old.id),
            "in_library": True,
            "validity_status": "unknown",
        }
        cites = by_relation["cites"]
        assert cites["direction"] == "incoming"
        assert cites["statement"] == f"《某监管办法》引用《{COMPLIANCE}》"
        assert cites["cited_article"] == "第七十条"
        # 废止排在引用之前；未收录的法律也如实列出
        assert [item["relation"] for item in result["relations"]][0] == "repeals"
        law = next(i for i in result["relations"] if i["relation"] == "based_on")
        assert law["counterpart"]["in_library"] is False
        assert law["counterpart"]["title"] == "中华人民共和国银行业监督管理法"
        assert (
            "没有记录不代表没有" in result["note"]
            or "识别不到不代表没有" in result["note"]
        )

        # 每条关系引用的证据，都在本轮发给模型的证据里
        evidence_ids = {item["id"] for item in result["evidence"]}
        assert evidence_ids == set(result["evidence_ids"])
        for item in result["relations"]:
            assert item["evidence_id"] in evidence_ids
        repeals_chunk = next(
            i for i in result["evidence"] if i["id"] == repeals["evidence_id"]
        )
        assert "同时废止" in repeals_chunk["content"]
        assert repeals_chunk["document"] == COMPLIANCE

    run(tmp_path, scenario)


def test_the_other_side_of_a_relation_sees_it_as_incoming(tmp_path):
    async def scenario(env):
        await seed(env)
        async with env.sessions() as session:
            result = await get_related_documents(
                tool({"document": OLD_GUIDE}), None, session, ChatContext()
            )
        [item] = result["relations"]
        assert (item["direction"], item["relation"]) == ("incoming", "repeals")
        assert item["statement"] == f"《{COMPLIANCE}》废止《{OLD_GUIDE}》"
        # 证据是做出废止的那一方的条文
        [source] = result["evidence"]
        assert source["document"] == COMPLIANCE and "同时废止" in source["content"]

    run(tmp_path, scenario)


def test_direction_and_relation_types_narrow_the_result(tmp_path):
    async def scenario(env):
        await seed(env)

        async def ask(**arguments):
            async with env.sessions() as session:
                result = await get_related_documents(
                    tool({"document": COMPLIANCE, **arguments}),
                    None,
                    session,
                    ChatContext(),
                )
            return {(i["direction"], i["relation"]) for i in result["relations"]}

        assert await ask(direction="incoming") == {("incoming", "cites")}
        assert await ask(direction="outgoing") == {
            ("outgoing", "repeals"),
            ("outgoing", "based_on"),
        }
        assert await ask(relation_types=["repeals"]) == {("outgoing", "repeals")}

    run(tmp_path, scenario)


def test_inferred_rejected_and_unpublished_relations_are_left_out(tmp_path):
    async def scenario(env):
        old, main, citing = await seed(env)
        async with env.sessions() as session, session.begin():
            version_id = await session.scalar(
                select(DocumentRelation.source_version_id).where(
                    DocumentRelation.source_document_id == main.id
                )
            )
            # 语义相近的关系是推断，不能当作答复的依据
            session.add(
                DocumentRelation(
                    source_version_id=version_id,
                    source_document_id=main.id,
                    target_document_id=citing.id,
                    target_title="某监管办法",
                    target_key=canonical_key("某监管办法"),
                    relation_type="related",
                    method="semantic",
                    confidence=90,
                )
            )
            # 被管理员驳回的关系
            rejected = await session.scalar(
                select(DocumentRelation).where(
                    DocumentRelation.source_document_id == main.id,
                    DocumentRelation.relation_type == "based_on",
                )
            )
            rejected.review_status = "rejected"
        async with env.sessions() as session:
            result = await get_related_documents(
                tool({"document": COMPLIANCE}), None, session, ChatContext()
            )
        assert {i["relation"] for i in result["relations"]} == {"repeals", "cites"}

    run(tmp_path, scenario)


def test_unknown_ambiguous_and_out_of_scope_documents_are_reported(tmp_path):
    async def scenario(env):
        old, main, _ = await seed(env)
        async with env.sessions() as session, session.begin():
            # 文号相同、名称不同的两部制度：要请模型指明是哪一部
            await add_document(session, "甲办法", number="某发〔2020〕1号")
            await add_document(session, "乙办法", number="某发〔2020〕1号")

        async def ask(document, scope=None):
            async with env.sessions() as session:
                return await get_related_documents(
                    tool({"document": document}), scope, session, ChatContext()
                )

        assert await ask("从未入库的办法") == {"error": "DOCUMENT_NOT_FOUND"}
        assert (await ask("某发〔2020〕1号"))["error"] == "DOCUMENT_AMBIGUOUS"
        # 用户把问答限定在别的制度里时，不会查到范围之外的制度
        assert await ask(COMPLIANCE, [old.id]) == {"error": "DOCUMENT_NOT_FOUND"}
        assert (await ask(COMPLIANCE, [main.id]))["relations"]

    run(tmp_path, scenario)


def test_copies_of_one_document_are_queried_together(tmp_path):
    """同一份文件被导入了两次（真实库里有 16 组）：关系按一部制度给出，不让模型在两份一样的制度里为难。"""

    async def scenario(env):
        old, main, citing = await seed(env)
        async with env.sessions() as session, session.begin():
            twin, twin_version = await add_document(
                session,
                COMPLIANCE,
                chunks=[
                    "第七十条 本办法自2024年起施行。《商业银行合规风险管理指引》（银监发〔2006〕76号）同时废止。",
                ],
            )
            await build_version_relations(session, twin_version.id)

        async def ask(document):
            async with env.sessions() as session:
                return await get_related_documents(
                    tool({"document": document}), None, session, ChatContext()
                )

        result = await ask(COMPLIANCE)
        assert "error" not in result
        statements = [item["statement"] for item in result["relations"]]
        # 两份各自识别出的“废止旧指引”只算一条
        assert statements.count(f"《{COMPLIANCE}》废止《{OLD_GUIDE}》") == 1
        assert f"《某监管办法》引用《{COMPLIANCE}》" in statements

        # 从被废止的一方看，两份的废止也只算一条
        incoming = await ask(OLD_GUIDE)
        assert [item["statement"] for item in incoming["relations"]] == [
            f"《{COMPLIANCE}》废止《{OLD_GUIDE}》"
        ]

    run(tmp_path, scenario)


def test_a_short_name_finds_a_document_registered_under_its_notice_title(tmp_path):
    """库里的登记标题多是“关于印发《X》的通知”，用户说的是 X；精确匹配落空时按规范化名称再找。"""

    async def scenario(env):
        async with env.sessions() as session, session.begin():
            registered, version = await add_document(
                session,
                "国家金融监督管理总局关于印发《乙管理办法》的通知",
                chunks=[
                    "第一条 为规范管理，根据《中华人民共和国商业银行法》制定本办法。"
                ],
            )
            await build_version_relations(session, version.id)

        async def ask(document, scope=None):
            async with env.sessions() as session:
                return await get_related_documents(
                    tool({"document": document}), scope, session, ChatContext()
                )

        result = await ask("《乙管理办法》")
        assert result["document"]["document_id"] == str(registered.id)
        assert [item["relation"] for item in result["relations"]] == ["based_on"]
        # 仍受问答范围限制，也不会匹配到名称不同的制度
        assert await ask("乙管理办法", [UUID(int=9)]) == {"error": "DOCUMENT_NOT_FOUND"}
        assert await ask("丙管理办法") == {"error": "DOCUMENT_NOT_FOUND"}

    run(tmp_path, scenario)


def test_a_document_without_relations_says_so(tmp_path):
    async def scenario(env):
        async with env.sessions() as session, session.begin():
            await add_document(session, "孤立的办法", chunks=["第一条 没有任何引用。"])
        async with env.sessions() as session:
            result = await get_related_documents(
                tool({"document": "孤立的办法"}), None, session, ChatContext()
            )
        assert result["relations"] == [] and result["evidence"] == []
        assert tool_summary(RELATED_TOOL, result) == "没有记录到相关关系"

    run(tmp_path, scenario)


def test_the_result_is_capped_and_marked_truncated(tmp_path):
    async def scenario(env):
        async with env.sessions() as session, session.begin():
            _, version = await add_document(
                session,
                "引用很多的办法",
                chunks=[
                    f"第{n}条 依照《第{n}号管理办法》执行。"
                    for n in range(1, MAX_RELATIONS + 4)
                ],
            )
            await build_version_relations(session, version.id)
        async with env.sessions() as session:
            result = await get_related_documents(
                tool({"document": "引用很多的办法"}), None, session, ChatContext()
            )
        assert len(result["relations"]) == MAX_RELATIONS and result["truncated"] is True
        assert tool_summary(RELATED_TOOL, result) == f"返回 {MAX_RELATIONS} 条关系"

    run(tmp_path, scenario)


def test_the_model_only_ever_sees_opaque_evidence_markers(tmp_path):
    async def scenario(env):
        await seed(env)
        context, evidence = ChatContext(), TurnEvidence()
        async with env.sessions() as session:
            result = await get_related_documents(
                tool({"document": COMPLIANCE}), None, session, context
            )
            raw = {i["evidence_id"] for i in result["relations"] if i["evidence_id"]}
            sent = evidence.record(result)

        markers = {item["id"] for item in sent["evidence"]}
        assert all(
            isinstance(marker, str) and marker.startswith("e") for marker in markers
        )
        # 关系条目引用的证据与证据列表用的是同一组标记，内部切片 ID 不会外露
        assert {
            i["evidence_id"] for i in sent["relations"] if i["evidence_id"]
        } <= markers
        assert not (raw & {i["evidence_id"] for i in sent["relations"]})
        assert set(sent["evidence_ids"]) == markers
        # 服务端能把标记还原成它代表的切片，用于交付前核对引用
        assert {evidence.by_alias[m] for m in markers} == {
            i["id"] for i in result["evidence"]
        }

    run(tmp_path, scenario)


def test_the_tool_is_offered_to_the_model_and_runs_through_the_executor(tmp_path):
    definition = next(
        item["function"]
        for item in TOOL_DEFINITIONS
        if item["function"]["name"] == RELATED_TOOL
    )
    schema = definition["parameters"]
    assert schema["additionalProperties"] is False and "document" in schema["required"]
    assert set(schema["properties"]) == {"document", "relation_types", "direction"}
    assert "没有记录不代表没有" in definition["description"]

    async def scenario(env):
        await seed(env)
        args = parse_tool_arguments(RELATED_TOOL, {"document": COMPLIANCE})
        assert tool_target(args) == COMPLIANCE
        assert (
            parse_tool_arguments(RELATED_TOOL, {"document": COMPLIANCE, "x": 1}) is None
        )
        assert (
            parse_tool_arguments(
                RELATED_TOOL, {"document": COMPLIANCE, "direction": "sideways"}
            )
            is None
        )

        async with env.sessions() as session:
            tools = ChatTools(
                ChatRequest(question="合规办法废止了什么？"), session, None, {}
            )
            result = await tools.execute(RELATED_TOOL, args, ChatContext())
            assert [i["relation"] for i in result["relations"]][0] == "repeals"
            assert tools.remaining_calls == 3
            # 同样的查询只算一次
            again = await tools.execute(RELATED_TOOL, args, ChatContext())
            assert again["error"] == "ALREADY_SEARCHED"

    run(tmp_path, scenario)


@pytest.mark.parametrize("missing", ["DOCUMENT_NOT_FOUND", "DOCUMENT_AMBIGUOUS"])
def test_errors_are_summarised_in_words(missing):
    assert tool_summary(RELATED_TOOL, {"error": missing}) in {
        "未找到已发布的制度",
        "匹配到多部制度或版本",
    }


def test_chunk_ids_in_results_are_real_chunks(tmp_path):
    async def scenario(env):
        await seed(env)
        context = ChatContext()
        async with env.sessions() as session:
            result = await get_related_documents(
                tool({"document": COMPLIANCE}), None, session, context
            )
            for chunk_id in result["evidence_ids"]:
                assert await session.get(DocumentChunk, chunk_id) is not None
        assert context.evidence_ids == set(result["evidence_ids"])

    run(tmp_path, scenario)
