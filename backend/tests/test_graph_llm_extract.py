"""模型通读条文：核对原文、与规则合并，以及在解析入库和重建脚本里的接入。"""

import asyncio
import json
from dataclasses import replace

import httpx
import pytest
from pydantic import SecretStr

from app.core.config import GraphLlmSettings
from app.graph import ExtractedRelation, extract_relations
from app.graph.llm import RelationJudge
from app.graph.llm_extract import (
    LlmMention,
    LlmReference,
    batches,
    merge_mentions,
    verify,
    worth_asking,
)
from app.models import DocumentChunk, DocumentRelation, DocumentVersion
from app.services import graph_llm_extract
from app.services.graph_build import build_version_relations, rebuild_relations
from app.services.graph_llm_extract import create_judge, read_chunks
from tests.test_graph_build import (
    REGULATION,
    add_document,
    make_worker,
    relations_of,
)
from tests.worker_support import load, run_with_database, seed

OWN = "金融租赁公司监管评级办法"
OLD = "银团贷款暂行办法"
OLD_TEXT = f"第三条 原《{OLD}》自本办法施行之日起停止适用。"


def reference(chunk=0, title=OLD, **fields):
    values = {
        "chunk": chunk,
        "title": title,
        "number": None,
        "relation_type": "repeals",
        "quote": f"原《{OLD}》自本办法施行之日起停止适用",
        "certainty": "high",
    } | fields
    return LlmReference(**values)


def mention(index=0, title=OLD, **fields):
    values = {
        "chunk_index": index,
        "title": title,
        "number": None,
        "relation_type": "repeals",
        "quote": f"原《{OLD}》自本办法施行之日起停止适用",
        "certainty": "high",
    } | fields
    return LlmMention(**values)


def verified(ref, text=OLD_TEXT, **options):
    return verify(
        0,
        ref,
        text,
        own_keys=options.get("own_keys", frozenset({"金融租赁公司监管评级办法"})),
        own_numbers=options.get("own_numbers", frozenset()),
    )


# ---- 纯函数 -------------------------------------------------------------


def test_only_paragraphs_that_can_mention_another_regulation_are_asked_about():
    assert worth_asking("依照《某办法》执行")
    assert worth_asking("银监发〔2011〕85号文同时")
    assert worth_asking("该通知不再执行")
    assert not worth_asking("第一条 为了规范管理，制定本办法。")


def test_paragraphs_are_grouped_in_order_with_size_and_count_limits():
    texts = [
        "《甲》" + "字" * 10,
        "没有引用",
        "《乙》" + "字" * 10,
        "《丙》" + "字" * 10,
    ]
    # 没有引用的段落不问；字数放得下就同组，放不下另起一组
    assert batches(texts, limit=100) == [[0, 2, 3]]
    assert batches(texts, limit=30) == [[0, 2], [3]]
    assert batches(texts, limit=100, segments=2) == [[0, 2], [3]]
    assert batches(["没有引用"]) == []


def test_a_reference_must_be_backed_by_the_text():
    assert verified(reference()).title == OLD
    # 名称或原文片段不在这段原文里：整条丢弃，模型不能凭空添加
    assert verified(reference(title="凭空捏造的办法")) is None
    assert verified(reference(quote="完全不是原文里的句子")) is None
    # 把握不足的丢弃；本制度自己不算
    assert verified(reference(certainty="low")) is None
    own_text = "第三条 见《金融租赁公司监管评级办法》。"
    self_reference = reference(title=OWN, quote="见《金融租赁公司监管评级办法》")
    assert verified(self_reference, own_text) is None
    assert verified(reference(), own_keys=frozenset({"银团贷款暂行办法"})) is None


def test_the_number_is_kept_only_when_it_is_in_the_text_and_not_the_documents_own():
    text = f"第三条 原《{OLD}》（银监发〔2011〕85号）停止适用。"
    quote = f"原《{OLD}》（银监发〔2011〕85号）停止适用"
    found = verified(reference(number="银监发〔2011〕85号", quote=quote), text)
    assert found.number == "银监发(2011)85号"
    # 文号不在原文里：名称仍可用，文号丢弃
    other = verified(reference(number="银监发〔2012〕1号", quote=quote), text)
    assert other.number is None
    # 文号是本制度自己的：这是对自己的引用
    own = frozenset({"银监发(2011)85号"})
    assert (
        verified(
            reference(number="银监发〔2011〕85号", quote=quote), text, own_numbers=own
        )
        is None
    )


def rule_relations(text, title=OWN):
    from app.graph import ChunkText

    return extract_relations([ChunkText(11, text)], own_title=title)


def test_a_reference_the_rules_missed_is_added_as_a_model_relation():
    texts = [OLD_TEXT]
    assert rule_relations(texts[0])[0].relation_type == "cites"

    merged = merge_mentions([], [mention()], own_title=OWN, chunk_ids=[11], texts=texts)
    [added] = merged
    assert (added.relation_type, added.method, added.confidence) == (
        "repeals",
        "llm",
        80,
    )
    assert (added.target_title, added.chunk_id, added.mentions) == (OLD, 11, 1)
    assert added.regulation_like and OLD in added.excerpt
    assert [o.chunk_id for o in added.occurrences] == [11]
    # 需要推断的（medium）置信度低一些；写了文号加 5
    medium = merge_mentions(
        [],
        [mention(certainty="medium", number="银监发(2011)85号")],
        own_title=OWN,
        chunk_ids=[11],
        texts=texts,
    )[0]
    assert medium.confidence == 60 and medium.target_number == "银监发(2011)85号"


def test_the_rules_type_is_corrected_only_when_the_model_is_sure_and_reads_the_same_text():
    texts = [OLD_TEXT]
    [rule] = rule_relations(texts[0])
    assert rule.relation_type == "cites" and rule.method == "rule"

    # 模型高确信地认为是废止：以模型为准，证据换成模型引用的原文
    [fixed] = merge_mentions(
        [rule], [mention()], own_title=OWN, chunk_ids=[11], texts=texts
    )
    assert (fixed.relation_type, fixed.method, fixed.confidence) == (
        "repeals",
        "llm",
        80,
    )
    assert fixed.target_key == rule.target_key and fixed.chunk_id == 11
    # 把握只有“中”：不改写规则的结论
    [kept] = merge_mentions(
        [rule],
        [mention(certainty="medium")],
        own_title=OWN,
        chunk_ids=[11],
        texts=texts,
    )
    assert (kept.relation_type, kept.method) == ("cites", "rule")


def test_a_weaker_model_verdict_does_not_override_a_stronger_rule_on_another_chunk():
    strong = ExtractedRelation(
        relation_type="repeals",
        target_title=OLD,
        target_key="银团贷款暂行办法",
        target_number=None,
        article=None,
        chunk_id=11,
        excerpt="…",
        mentions=1,
        confidence=90,
        regulation_like=True,
    )
    texts = ["第一条 参见《银团贷款暂行办法》。", OLD_TEXT]
    weaker = mention(index=0, relation_type="cites", quote="参见《银团贷款暂行办法》")
    # 模型读的是第 0 段，规则的证据在别处（chunk 11 ≠ 22）：不能用较弱的结论推翻规则
    [result] = merge_mentions(
        [strong], [weaker], own_title=OWN, chunk_ids=[22, 33], texts=texts
    )
    assert (result.relation_type, result.method) == ("repeals", "rule")
    # 模型读的就是规则依据的那一段，并且判断为只是引用：以模型为准
    [result] = merge_mentions(
        [strong], [weaker], own_title=OWN, chunk_ids=[11, 33], texts=texts
    )
    assert (result.relation_type, result.method) == ("cites", "llm")


def test_a_decision_that_quotes_other_regulations_never_repeals_them():
    decision = "国家金融监督管理总局关于修改部分规章的决定"
    texts = [OLD_TEXT]
    [added] = merge_mentions(
        [], [mention()], own_title=decision, chunk_ids=[1], texts=texts
    )
    assert added.relation_type == "cites"
    assert [o.relation_type for o in added.occurrences] == ["cites"]
    [rule] = rule_relations(texts[0], decision)
    [existing] = merge_mentions(
        [rule], [mention()], own_title=decision, chunk_ids=[11], texts=texts
    )
    assert existing.relation_type == "cites"


def test_mentions_that_no_longer_match_the_stored_text_are_ignored():
    # 重新解析后切片变了：模型读到的片段不再存在，也没有这个位置
    assert (
        merge_mentions(
            [], [mention()], own_title=OWN, chunk_ids=[1], texts=["别的内容"]
        )
        == []
    )
    assert (
        merge_mentions(
            [], [mention(index=3)], own_title=OWN, chunk_ids=[1], texts=[OLD_TEXT]
        )
        == []
    )


def test_a_reference_is_matched_to_a_rule_relation_by_number_too():
    text = "第三条 原《旧的银团指引》（银监发〔2011〕85号）停止适用。"
    quote = "原《旧的银团指引》（银监发〔2011〕85号）停止适用"
    [rule] = rule_relations(text)
    assert rule.target_number == "银监发(2011)85号"
    found = mention(title="银团贷款指引（旧）", number="银监发(2011)85号", quote=quote)
    # 名称写法不同但文号相同：是同一个目标，不新增一条
    [merged] = merge_mentions(
        [rule], [found], own_title=OWN, chunk_ids=[11], texts=[text]
    )
    assert merged.relation_type == "repeals" and merged.target_key == rule.target_key


# ---- 调用模型 -------------------------------------------------------------


def judge_with(handler, **settings):
    values = {"deepseek_api_key": SecretStr("test-key"), **settings}
    return RelationJudge(
        GraphLlmSettings(_env_file=None, **values),
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )


def reply(content) -> httpx.Response:
    return httpx.Response(
        200, json={"choices": [{"message": {"content": json.dumps(content)}}]}
    )


def test_the_judge_sends_numbered_segments_and_parses_the_references():
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return reply(
            {
                "references": [
                    {
                        "chunk": 1,
                        "title": OLD,
                        "relation_type": "repeals",
                        "quote": "停止适用",
                        "certainty": "high",
                    },
                    {"chunk": "x", "title": "坏条目"},
                ]
            }
        )

    async def scenario():
        judge = judge_with(handler)
        found = await judge.extract_references(
            source_title=OWN, segments=["第一段", "第二段"]
        )
        await judge.aclose()
        return found

    found = asyncio.run(scenario())
    # 个别条目格式不对只丢弃该条
    assert [(r.chunk, r.title, r.number) for r in found] == [(1, OLD, None)]
    body = json.loads(seen[0]["messages"][1]["content"])
    assert body == {
        "来源制度": OWN,
        "原文": [{"序号": 0, "文本": "第一段"}, {"序号": 1, "文本": "第二段"}],
    }
    assert seen[0]["temperature"] == 0
    assert seen[0]["response_format"] == {"type": "json_object"}


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500),
        httpx.Response(200, json={"choices": []}),
        reply({"references": "不是列表"}),
        reply(["不是对象"]),
    ],
)
def test_the_judge_reports_no_answer_for_anything_unusable(response):
    async def scenario():
        judge = judge_with(lambda request: response)
        found = await judge.extract_references(source_title=OWN, segments=["第一段"])
        await judge.aclose()
        return found

    assert asyncio.run(scenario()) is None


def test_a_rejected_key_or_empty_balance_pauses_requests_until_the_cooldown_ends():
    now = [0.0]
    hits = []

    def handler(request):
        hits.append(1)
        return httpx.Response(402, json={"error": {"message": "Insufficient Balance"}})

    judge = RelationJudge(
        GraphLlmSettings(_env_file=None, deepseek_api_key=SecretStr("test-key")),
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        clock=lambda: now[0],
    )

    async def ask():
        return await judge.extract_references(source_title=OWN, segments=["第一段"])

    async def scenario():
        assert judge.unavailable is None
        assert await ask() is None
        assert judge.unavailable == "HTTP 402"
        # 暂停期内不再发请求，避免对着一个必定失败的接口重复调用
        assert await ask() is None and len(hits) == 1
        now[0] = 601.0
        assert judge.unavailable is None
        assert await ask() is None and len(hits) == 2
        await judge.aclose()

    asyncio.run(scenario())


def test_an_ordinary_server_error_does_not_pause_requests():
    judge = judge_with(lambda request: httpx.Response(500))

    async def scenario():
        assert await judge.extract_references(source_title=OWN, segments=["段"]) is None
        assert judge.unavailable is None
        await judge.aclose()

    asyncio.run(scenario())


def test_the_model_is_used_only_when_configured_and_not_switched_off():
    assert create_judge(GraphLlmSettings(_env_file=None, deepseek_api_key=None)) is None
    off = GraphLlmSettings(
        _env_file=None, deepseek_api_key=SecretStr("k"), graph_llm_enabled=False
    )
    assert create_judge(off) is None
    on = GraphLlmSettings(_env_file=None, deepseek_api_key=SecretStr("k"))
    assert isinstance(create_judge(on), RelationJudge)


# ---- 通读一个版本 -----------------------------------------------------------


class Reader:
    """按设定回答的假模型，并记录每次读了哪些段。"""

    def __init__(self, answer, delay=0.0):
        self.answer = answer
        self.delay = delay
        self.segments = []

    async def extract_references(self, *, source_title, segments):
        self.segments.append(list(segments))
        if self.delay:
            await asyncio.sleep(self.delay)
        result = self.answer(segments)
        if isinstance(result, Exception):
            raise result
        return result


def by_text(segments):
    """哪一段含“停止适用”，就对那一段给出废止引用。"""
    return [
        reference(chunk=position)
        for position, text in enumerate(segments)
        if "停止适用" in text
    ]


def test_reading_a_version_checks_every_answer_against_the_text():
    texts = [
        "第一条 本办法适用于金融机构。",
        OLD_TEXT,
        "第四条 见《银团贷款业务指引》。",
    ]

    def answer(segments):
        return [
            *by_text(segments),
            reference(chunk=0, title="不存在的办法"),  # 名称不在原文里
            reference(chunk=9),  # 段号超出范围
        ]

    reader = Reader(answer)
    result = asyncio.run(read_chunks(reader, source_title=OWN, texts=texts))
    # 第 0 段没有引用，不发给模型；其余两段在同一次请求里
    assert reader.segments == [[texts[1], texts[2]]]
    assert (result.asked, result.failed) == (1, 0)
    assert [(m.chunk_index, m.title, m.relation_type) for m in result.mentions] == [
        (1, OLD, "repeals")
    ]


def test_failed_requests_are_counted_and_the_rest_are_kept(monkeypatch):
    texts = [OLD_TEXT, "第二条 见《甲办法》。", OLD_TEXT]
    # 每个段落单独成组，才能让三次请求各得到一种结果
    monkeypatch.setattr(
        graph_llm_extract, "batches", lambda items: [[i] for i in range(len(items))]
    )
    outcomes = iter([None, RuntimeError("意外"), by_text([OLD_TEXT])])
    reader = Reader(lambda segments: next(outcomes))
    result = asyncio.run(
        read_chunks(reader, source_title=OWN, texts=texts, concurrency=1)
    )
    assert (result.asked, result.failed) == (3, 2)
    assert [m.chunk_index for m in result.mentions] == [2]


def test_reading_gives_up_after_the_deadline_and_keeps_what_was_read():
    texts = [OLD_TEXT]
    slow = Reader(lambda segments: by_text(segments), delay=1.0)
    result = asyncio.run(read_chunks(slow, source_title=OWN, texts=texts, seconds=0.05))
    assert (result.asked, result.failed, result.mentions) == (1, 1, [])


def test_a_notice_that_lists_repealed_documents_is_not_read_by_the_model():
    reader = Reader(lambda segments: [])
    result = asyncio.run(
        read_chunks(
            reader,
            source_title="国家金融监督管理总局关于部分规范性文件废止和宣布失效的通知",
            texts=[OLD_TEXT],
        )
    )
    assert (reader.segments, result.asked) == ([], 0)


def test_identical_references_from_overlapping_answers_are_counted_once():
    texts = [OLD_TEXT]
    result = asyncio.run(
        read_chunks(
            Reader(lambda segments: [reference(), reference()]),
            source_title=OWN,
            texts=texts,
        )
    )
    assert len(result.mentions) == 1


# ---- 入库与重建 -------------------------------------------------------------


def test_building_a_version_merges_what_the_model_read(tmp_path):
    chunks = [
        "第一条 依照《乙管理办法》执行。",
        OLD_TEXT,
        "第四条 按照商业银行信息披露办法的规定披露。",
    ]
    mentions = [
        mention(index=1),
        mention(
            index=2,
            title="商业银行信息披露办法",
            relation_type="cites",
            quote="按照商业银行信息披露办法的规定披露",
        ),
    ]

    async def scenario(env):
        async with env.sessions() as session, session.begin():
            _, version = await add_document(session, OWN, chunks=chunks)
            await build_version_relations(session, version.id, llm=mentions)
        found = await relations_of(env, version.id)
        assert {k: (r.relation_type, r.method) for k, r in found.items()} == {
            "乙管理办法": ("cites", "rule"),
            OLD: ("repeals", "llm"),
            "商业银行信息披露办法": ("cites", "llm"),
        }
        assert found[OLD].confidence == 80
        async with env.sessions() as session:
            chunk = await session.get(DocumentChunk, found[OLD].evidence_chunk_id)
            assert chunk.ordinal == 2

        # 重建时模型的关系和规则的一样被替换，不会越积越多
        async with env.sessions() as session, session.begin():
            await build_version_relations(session, version.id)
        found = await relations_of(env, version.id)
        assert {k: (r.relation_type, r.method) for k, r in found.items()} == {
            "乙管理办法": ("cites", "rule"),
            OLD: ("cites", "rule"),
        }

    run_with_database(tmp_path, scenario)


def test_an_administrators_verdict_survives_the_model_rebuilding(tmp_path):
    async def scenario(env):
        async with env.sessions() as session, session.begin():
            _, version = await add_document(session, OWN, chunks=[OLD_TEXT])
            await build_version_relations(session, version.id, llm=[mention()])
        row_id = (await relations_of(env, version.id))[OLD].id
        async with env.sessions() as session, session.begin():
            row = await session.get(DocumentRelation, row_id)
            row.review_status = "rejected"
        async with env.sessions() as session, session.begin():
            await build_version_relations(session, version.id, llm=[mention()])
        found = await relations_of(env, version.id)
        assert found[OLD].review_status == "rejected"

    run_with_database(tmp_path, scenario)


def test_rebuilding_lets_the_model_read_each_version(tmp_path):
    async def scenario(env):
        async with env.sessions() as session, session.begin():
            _, version = await add_document(
                session, OWN, chunks=["第一条 本办法适用于金融机构。", OLD_TEXT]
            )
        reader = Reader(by_text)
        result = await rebuild_relations(env.sessions, judge=reader)
        assert (result.llm_asked, result.llm_failed, result.llm_mentions) == (1, 0, 1)
        found = await relations_of(env, version.id)
        assert (found[OLD].relation_type, found[OLD].method) == ("repeals", "llm")

        # 模型没读全时保留这个版本原有的关系：不能用不完整的结果替换，否则此前模型补出的会丢
        progress = []
        broken = Reader(lambda segments: None)
        result = await rebuild_relations(
            env.sessions,
            judge=broken,
            on_progress=lambda *args: progress.append(args[3]),
        )
        assert (result.llm_asked, result.llm_failed, result.llm_kept) == (1, 1, 1)
        assert (result.versions, progress) == (0, [-1])
        found = await relations_of(env, version.id)
        assert (found[OLD].relation_type, found[OLD].method) == ("repeals", "llm")

        # 不用模型（--no-llm）时规则照常重建，模型补出的关系随之被规则的结果替换
        result = await rebuild_relations(env.sessions)
        assert result.versions == 1
        found = await relations_of(env, version.id)
        assert (found[OLD].relation_type, found[OLD].method) == ("cites", "rule")

    run_with_database(tmp_path, scenario)


def test_a_short_name_for_a_known_regulation_does_not_add_a_second_relation():
    full = "银行保险机构公司治理准则"
    text = f"第一条 依照《{full}》执行。本通知可以不适用公司治理准则第二条。"
    [rule] = rule_relations(text)
    assert rule.target_key == full
    short = mention(
        title="公司治理准则",
        relation_type="amends",
        quote="可以不适用公司治理准则第二条",
    )
    # 简称与全称是同一部制度：并入已有关系，类型按模型高确信的结论改正
    [merged] = merge_mentions(
        [rule], [short], own_title=OWN, chunk_ids=[11], texts=[text]
    )
    assert (merged.target_key, merged.relation_type, merged.method) == (
        full,
        "amends",
        "llm",
    )

    # 有两部以“关联交易管理办法”结尾的制度时，简称指哪一部说不清：不合并
    other = "商业银行与内部人关联交易管理办法"
    first = replace(rule, target_key="银行保险机构关联交易管理办法")
    second = replace(rule, target_key=other)
    ambiguous = mention(
        title="关联交易管理办法",
        relation_type="cites",
        quote="可以不适用公司治理准则",
    )
    merged = merge_mentions(
        [first, second], [ambiguous], own_title=OWN, chunk_ids=[11], texts=[text]
    )
    assert {item.target_key for item in merged} == {
        first.target_key,
        other,
        "关联交易管理办法",
    }


def test_parsing_lets_the_model_read_before_saving(tmp_path):
    content = REGULATION + f"\n\n{OLD_TEXT}\n".encode()

    async def scenario(env):
        ids = await seed(env, content=content)
        reader = Reader(by_text)
        assert await make_worker(env, graph_judge=reader).run_once()

        found = await relations_of(env, ids.version_id)
        assert (found[OLD].relation_type, found[OLD].method) == ("repeals", "llm")
        assert found["银团贷款业务指引"].method == "rule"
        version = await load(env, DocumentVersion, ids.version_id)
        assert version.status == "parsed"

    run_with_database(tmp_path, scenario)


def test_a_model_failure_never_fails_the_parse(tmp_path):
    content = REGULATION + f"\n\n{OLD_TEXT}\n".encode()

    async def scenario(env):
        ids = await seed(env, content=content)
        reader = Reader(lambda segments: RuntimeError("接口异常"))
        assert await make_worker(env, graph_judge=reader).run_once()

        found = await relations_of(env, ids.version_id)
        assert (found[OLD].relation_type, found[OLD].method) == ("cites", "rule")
        version = await load(env, DocumentVersion, ids.version_id)
        assert version.status == "parsed"

    run_with_database(tmp_path, scenario)
