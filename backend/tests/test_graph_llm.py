"""大模型复核：客户端只接受格式正确的选择题回答，服务层只采纳高确信的结论。"""

import asyncio
import json

import httpx
import pytest
from sqlalchemy import select

from app.core.config import GraphLlmSettings
from app.graph.llm import RelationJudge, RelationVerdict, TargetVerdict
from app.graph.resolve import similar_keys
from app.models import DocumentRelation
from app.services.graph_build import build_version_relations
from app.services.graph_llm import refine_relations
from tests.test_graph_build import add_document, relations_of
from tests.worker_support import run_with_database

SETTINGS = GraphLlmSettings(_env_file=None, deepseek_api_key="test-key")


def reply(content) -> httpx.Response:
    text = (
        content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
    )
    return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})


def judge_with(handler) -> RelationJudge:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return RelationJudge(SETTINGS, client=client)


def ask(judge, **kwargs):
    defaults = {
        "source_title": "甲办法",
        "target_title": "乙办法",
        "excerpts": ["原文"],
    }
    return asyncio.run(judge.classify(**(defaults | kwargs)))


def test_a_judge_needs_an_api_key():
    with pytest.raises(ValueError, match="DEEPSEEK_API_KEY"):
        RelationJudge(GraphLlmSettings(_env_file=None, deepseek_api_key="  "))


def test_settings_validate_the_base_url_and_ignore_a_blank_key():
    assert GraphLlmSettings(
        _env_file=None, chat_base_url="https://x.test/"
    ).chat_base_url == ("https://x.test")
    assert (
        GraphLlmSettings(_env_file=None, deepseek_api_key="").deepseek_api_key is None
    )
    with pytest.raises(ValueError):
        GraphLlmSettings(_env_file=None, chat_base_url="ftp://x.test")


def test_a_question_is_sent_as_a_fixed_json_request_and_the_answer_is_parsed():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["Authorization"]
        seen["body"] = json.loads(request.content)
        return reply(
            {"relation_type": "amends", "certainty": "high", "reason": "原文写明修订"}
        )

    judge = judge_with(handler)
    verdict = ask(judge, excerpts=[f"摘录{n}" + "字" * 500 for n in range(5)])

    assert verdict == RelationVerdict(
        relation_type="amends", certainty="high", reason="原文写明修订"
    )
    assert seen["url"] == "https://api.deepseek.com/chat/completions"
    assert seen["auth"] == "Bearer test-key"
    body = seen["body"]
    assert (body["temperature"], body["response_format"]) == (
        0,
        {"type": "json_object"},
    )
    assert body["model"] == SETTINGS.chat_model
    # 只发标题与最多三段、每段至多 400 字的摘录
    user = json.loads(body["messages"][1]["content"])
    assert user["来源制度"] == "甲办法" and user["对方制度"] == "乙办法"
    assert len(user["原文"]) == 3 and all(len(text) <= 400 for text in user["原文"])
    assert judge.calls == 1


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500, text="oops"),
        httpx.Response(200, json={"unexpected": True}),
        reply("not json at all"),
        reply([1, 2, 3]),
        reply({"relation_type": "supersedes", "certainty": "high"}),
        reply({"relation_type": "amends", "certainty": "certain"}),
        reply({"relation_type": "amends"}),
    ],
)
def test_anything_but_a_well_formed_answer_counts_as_no_answer(response):
    assert ask(judge_with(lambda request: response)) is None


def test_a_network_failure_is_no_answer_rather_than_an_error():
    def handler(request):
        raise httpx.ConnectError("refused")

    assert ask(judge_with(handler)) is None


def test_the_chosen_candidate_must_be_one_that_was_offered():
    candidates = [{"标题": "甲", "文号": None}, {"标题": "乙", "文号": None}]

    def choose(content):
        judge = judge_with(lambda request: reply(content))
        return asyncio.run(
            judge.choose_target(
                source_title="丙",
                cited_title="某办法",
                cited_number=None,
                excerpt="摘录",
                candidates=candidates,
            )
        )

    assert choose({"choice": 1, "certainty": "high"}) == TargetVerdict(
        choice=1, certainty="high", reason=""
    )
    assert choose({"choice": None, "certainty": "high"}).choice is None
    # 序号超出给出的候选（或为负）：不是有效的回答
    assert choose({"choice": 2, "certainty": "high"}) is None
    assert choose({"choice": -1, "certainty": "high"}) is None


def test_similar_titles_are_ranked_by_shared_character_pairs():
    keys = [
        "商业银行资本管理办法实施细则",
        "保险公司偿付能力管理规定",
        "商业银行资本管理办法",
    ]
    assert similar_keys("商业银行资本管理实施细则", keys) == [
        "商业银行资本管理办法实施细则",
        "商业银行资本管理办法",
    ]
    assert similar_keys("完全无关的名字", keys) == []
    assert similar_keys("a", keys) == []


class FakeJudge:
    """按预设依次回答，并记录每次问了什么。"""

    def __init__(self, classify=(), target=()):
        self._classify = list(classify)
        self._target = list(target)
        self.classified = []
        self.chosen = []

    async def classify(self, **kwargs):
        self.classified.append(kwargs)
        return self._classify.pop(0)

    async def choose_target(self, **kwargs):
        self.chosen.append(kwargs)
        return self._target.pop(0)


def verdict(kind, certainty="high"):
    return RelationVerdict(relation_type=kind, certainty=certainty)


def seed_cues(env_chunks):
    async def seed(env):
        async with env.sessions() as session, session.begin():
            _, version = await add_document(session, "甲办法", chunks=env_chunks)
            await build_version_relations(session, version.id)
        return version.id

    return seed


def test_only_confident_verdicts_change_a_relation(tmp_path):
    chunks = [
        "第一条 本办法对《乙管理办法》的有关内容进行调整。",
        "第二条 参见《丙管理办法》，其中的修订事项另行规定。",
        "第三条 依照《丁管理办法》修改后的版本执行。",
        "第四条 《戊管理办法》的修订意见见附件。",
        "第五条 本办法没有任何特别的字眼，只提到《己管理办法》。",
    ]

    async def scenario(env):
        version_id = await seed_cues(chunks)(env)
        found = await relations_of(env, version_id)
        assert all(r.relation_type == "cites" for r in found.values())
        judge = FakeJudge(
            classify=[
                verdict("amends"),  # 乙：改正为修订
                verdict("amends", "medium"),  # 丙：把握不够，不采纳
                verdict("cites"),  # 丁：与规则一致
                verdict("none"),  # 戊：模型认为并不是对该制度的关系
            ]
        )
        result = await refine_relations(env.sessions, judge)

        assert (result.asked, result.reclassified, result.agreed, result.doubtful) == (
            4,
            1,
            1,
            1,
        )
        found = await relations_of(env, version_id)
        assert (found["乙管理办法"].relation_type, found["乙管理办法"].method) == (
            "amends",
            "llm",
        )
        assert found["乙管理办法"].confidence == 80
        assert (found["丙管理办法"].relation_type, found["丙管理办法"].method) == (
            "cites",
            "rule",
        )
        # 存疑的关系类型不变，但置信度被压低，进入待关注列表
        assert (found["戊管理办法"].relation_type, found["戊管理办法"].confidence) == (
            "cites",
            40,
        )
        # 摘录里没有废止、修订一类字眼的，根本不会拿去问模型
        assert len(judge.classified) == 4
        assert all(
            "己管理办法" not in call["target_title"] for call in judge.classified
        )

    run_with_database(tmp_path, scenario)


def test_reviewed_and_manual_relations_are_never_asked_about(tmp_path):
    async def scenario(env):
        version_id = await seed_cues(["第一条 本办法对《乙管理办法》的内容进行调整。"])(
            env
        )
        async with env.sessions() as session, session.begin():
            row = await session.scalar(select(DocumentRelation))
            row.review_status = "confirmed"

        judge = FakeJudge()
        result = await refine_relations(env.sessions, judge)
        assert (result.asked, judge.classified) == (0, [])
        assert (await relations_of(env, version_id))["乙管理办法"].method == "rule"

    run_with_database(tmp_path, scenario)


def test_an_amending_decision_is_not_asked_about_the_regulations_it_quotes(tmp_path):
    async def scenario(env):
        async with env.sessions() as session, session.begin():
            _, version = await add_document(
                session,
                "国家金融监督管理总局关于修改部分规章的决定",
                chunks=[
                    "第六十八条 本办法自印发之日起施行。《乙管理办法》同时废止。",
                ],
            )
            await build_version_relations(session, version.id)

        judge = FakeJudge(classify=[verdict("repeals")])
        result = await refine_relations(env.sessions, judge)
        # 决定正文附有被修改规章的全文，“同时废止”不是决定本身的废止：不问模型，类型保持规则的判断
        assert (result.asked, judge.classified) == (0, [])
        found = await relations_of(env, version.id)
        assert (found["乙管理办法"].relation_type, found["乙管理办法"].method) == (
            "cites",
            "rule",
        )

    run_with_database(tmp_path, scenario)


def test_the_number_of_questions_is_capped_and_failures_are_counted(tmp_path):
    chunks = [
        f"第{n}条 本办法对《第{n}号管理办法》的内容进行调整。" for n in range(1, 5)
    ]

    async def scenario(env):
        await seed_cues(chunks)(env)
        judge = FakeJudge(classify=[None, verdict("amends")])
        result = await refine_relations(env.sessions, judge, limit=2)
        assert (result.asked, result.no_answer, result.reclassified) == (2, 1, 1)

    run_with_database(tmp_path, scenario)


def test_an_unresolved_target_is_linked_only_to_an_offered_candidate(tmp_path):
    async def scenario(env):
        async with env.sessions() as session, session.begin():
            near, _ = await add_document(session, "商业银行资本管理办法实施细则")
            await add_document(session, "完全无关的另一部办法")
            _, version = await add_document(
                session,
                "甲办法",
                chunks=["第一条 依照《商业银行资本管理实施细则》执行。"],
            )
            await build_version_relations(session, version.id)
        before = (await relations_of(env, version.id))["商业银行资本管理实施细则"]
        assert before.target_document_id is None

        judge = FakeJudge(target=[TargetVerdict(choice=0, certainty="high")])
        result = await refine_relations(env.sessions, judge)

        assert (result.asked, result.relinked) == (1, 1)
        # 只把相近的制度作为候选交给模型，自己和无关的都不在其中
        [call] = judge.chosen
        assert [c["标题"] for c in call["candidates"]] == [
            "商业银行资本管理办法实施细则"
        ]
        after = (await relations_of(env, version.id))["商业银行资本管理实施细则"]
        assert after.target_document_id == near.id
        # 置信度只会被压到不超过 75，不会因为模型点头而升高：引用本来就是 60
        assert (after.method, after.confidence) == ("llm", 60)

    run_with_database(tmp_path, scenario)


def test_unsure_or_null_choices_leave_the_relation_unlinked(tmp_path):
    async def scenario(env):
        async with env.sessions() as session, session.begin():
            await add_document(session, "商业银行资本管理办法实施细则")
            _, version = await add_document(
                session,
                "甲办法",
                chunks=["第一条 依照《商业银行资本管理实施细则》执行。"],
            )
            await build_version_relations(session, version.id)
        for answer in (
            TargetVerdict(choice=0, certainty="medium"),
            TargetVerdict(choice=None, certainty="high"),
            None,
        ):
            await refine_relations(env.sessions, FakeJudge(target=[answer]))
        found = (await relations_of(env, version.id))["商业银行资本管理实施细则"]
        assert (found.target_document_id, found.method) == (None, "rule")

    run_with_database(tmp_path, scenario)


def test_documents_with_the_same_title_are_all_offered_with_their_numbers(tmp_path):
    async def scenario(env):
        async with env.sessions() as session, session.begin():
            first, _ = await add_document(
                session, "同名管理办法实施细则", number="金规〔2020〕1号"
            )
            second, _ = await add_document(
                session, "同名管理办法实施细则", number="金规〔2024〕9号"
            )
            _, version = await add_document(
                session, "甲办法", chunks=["第一条 依照《同名管理办法实施细则》执行。"]
            )
            await build_version_relations(session, version.id)
        judge = FakeJudge(target=[TargetVerdict(choice=1, certainty="high")])
        await refine_relations(env.sessions, judge)

        [call] = judge.chosen
        # 文号按登记的原样交给模型，便于它与条文里写的文号对照
        assert sorted(c["文号"] for c in call["candidates"]) == [
            "金规〔2020〕1号",
            "金规〔2024〕9号",
        ]
        linked = (await relations_of(env, version.id))["同名管理办法实施细则"]
        assert linked.target_document_id in {first.id, second.id}

    run_with_database(tmp_path, scenario)
