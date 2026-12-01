"""识别规则的补充：批量废止通知的清单，以及标题差一个字的 OCR 容错。"""

from uuid import uuid4

from app.graph import REPEALS, ChunkText, TitleIndex, extract_relations
from app.services.graph_build import build_version_relations
from tests.test_graph_build import add_document, relations_of
from tests.worker_support import run_with_database

NOTICE_TITLE = "国家金融监督管理总局关于部分规范性文件废止和宣布失效的通知"
# 取自真实通知的附件排版：序号、标题、文号各占一行；标题可能含空格，
# 页面分隔处会多出空行，个别文号行带多余的右括号
NOTICE = """国家金融监督管理总局关于部分规范性文件废止和宣布失效的通知
文号：金规[2025]26号
一、对32件规范性文件予以废止。（附件1）
附件1
国家金融监督管理总局决定废止的规范性文件
1
关于进一步加大对科技型中小企业信贷支持的指导意见
银监发〔2009〕37号
2
中国银监会 农业部 供销合作总社关于引导规范开展农村信用合作的通知
银监发〔2014〕43号
3
中国保险监督管理委员会关于印发《保险机构许可证编码方案》的通知
保监发〔2001〕81号
4
中国保险监督管理委员会 科学技术部关于进一步做好科技保险有关工作的通知

保监发〔2010〕31号
5
中国保监会关于开展首台（套）重大技术装备保险试点工作的指导意见
保监发〔2015〕15号）
6

中国保监会关于商业车险费率调整及管理等有关问题的通知
保监产险〔2017〕145号
"""


def test_a_bulk_repeal_notice_yields_one_repeal_per_listed_document():
    relations = extract_relations(
        [ChunkText(7, NOTICE)], own_title=NOTICE_TITLE, own_numbers=["金规(2025)26号"]
    )
    assert [r.relation_type for r in relations] == [REPEALS] * 6
    assert [r.target_number for r in relations] == [
        "银监发(2009)37号",
        "银监发(2014)43号",
        "保监发(2001)81号",
        "保监发(2010)31号",
        "保监发(2015)15号",
        "保监产险(2017)145号",
    ]
    # 空格被去掉；通知外壳里的书名号内容不会被当成另一条“引用”
    assert (
        relations[1].target_title
        == "中国银监会农业部供销合作总社关于引导规范开展农村信用合作的通知"
    )
    assert not [
        r
        for r in relations
        if r.target_key == "保险机构许可证编码方案" and r.relation_type != REPEALS
    ]
    # 折行和空行没有把标题和文号拆散
    assert relations[3].target_title.endswith("科技保险有关工作的通知")
    assert relations[5].target_title.startswith("中国保监会关于商业车险")
    assert all(r.occurrences[0].chunk_id == 7 for r in relations)


def test_repeal_effective_from_a_stated_date_is_still_a_repeal():
    for tail in ("自本办法施行之日起废止", "自印发之日起同时废止", "同时废止"):
        [relation] = extract_relations(
            [ChunkText(1, f"《旧管理办法》（银监发〔2011〕85号）{tail}。")],
            own_title="甲办法",
        )
        assert relation.relation_type == REPEALS, tail
    # 不是废止：只是自某日起适用
    [kept] = extract_relations(
        [ChunkText(1, "《旧管理办法》自本办法施行之日起继续适用。")], own_title="甲办法"
    )
    assert kept.relation_type != REPEALS


def test_a_title_that_mentions_repeal_but_has_no_list_is_read_normally():
    relations = extract_relations(
        [ChunkText(1, "《旧办法》（银监发〔2011〕85号）自本通知印发之日起废止。")],
        own_title="国家金融监督管理总局关于废止《旧办法》的通知",
    )
    assert [(r.relation_type, r.target_number) for r in relations] == [
        (REPEALS, "银监发(2011)85号")
    ]


def test_a_listed_document_that_is_the_notice_itself_is_skipped():
    text = "1\n国家金融监督管理总局关于部分规范性文件废止和宣布失效的通知\n金规〔2025〕26号\n"
    assert extract_relations([ChunkText(1, text)], own_title=NOTICE_TITLE) == []


def test_a_title_one_letter_off_resolves_only_when_it_is_long_and_unique():
    ids = {}
    index = TitleIndex(
        [
            (ids.setdefault("a", uuid4()), "商业银行资本管理办法实施细则", []),
            (ids.setdefault("b", uuid4()), "银行业金融机构数据治理指引第一号", []),
            (ids.setdefault("c", uuid4()), "保险公司偿付能力监管规则一二三", []),
            (ids.setdefault("d", uuid4()), "保险公司偿付能力监管规则一二四", []),
            (ids.setdefault("e", uuid4()), "金融租赁公司管理办法", []),
        ]
    )
    # OCR 把“理”识别成“埋”
    assert index.resolve("商业银行资本管埋办法实施细则") is None
    assert index.resolve_fuzzy("商业银行资本管埋办法实施细则") == ids["a"]
    # 数字不同是另一部制度，而不是识别错误
    assert index.resolve_fuzzy("银行业金融机构数据治理指引第二号") is None
    # 同样接近两部：不猜
    assert index.resolve_fuzzy("保险公司偿付能力监管规则一二五") is None
    # 太短：差一个字往往就是另一部制度
    assert index.resolve_fuzzy("金融租凭公司管理办法") is None
    # 多出“试行”这类版本标记不是单字替换
    assert index.resolve_fuzzy("商业银行资本管理办法实施细则试行") is None


def test_an_existing_title_is_never_second_guessed():
    twin_a, twin_b = uuid4(), uuid4()
    index = TitleIndex(
        [
            (twin_a, "商业银行资本管理办法实施细则", []),
            (twin_b, "商业银行资本管理办法实施细则", []),
        ]
    )
    # 库里有同名的两部（歧义）：引用没写错，只是无法分辨，不能退而求其次去猜
    assert index.resolve("商业银行资本管理办法实施细则") is None
    assert index.resolve_fuzzy("商业银行资本管理办法实施细则") is None


def test_a_fuzzy_target_is_linked_with_a_lower_confidence(tmp_path):
    async def scenario(env):
        async with env.sessions() as session, session.begin():
            target, _ = await add_document(session, "商业银行资本管理办法实施细则")
            _, version = await add_document(
                session,
                "甲办法",
                chunks=["第一条 依照《商业银行资本管埋办法实施细则》执行。"],
            )
            await build_version_relations(session, version.id)
        relation = (await relations_of(env, version.id))["商业银行资本管埋办法实施细则"]
        assert relation.target_document_id == target.id
        # 引用的基础置信度为 60，容错解析再降低 15
        assert relation.confidence == 45

    run_with_database(tmp_path, scenario)
