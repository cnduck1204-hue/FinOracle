"""关系抽取与目标解析的规则测试。用例句子取自真实的监管文件，覆盖语料审读中遇到的写法。"""

from uuid import uuid4

import pytest

from app.graph import (
    AMENDS,
    BASED_ON,
    CITES,
    REPEALS,
    ChunkText,
    TitleIndex,
    canonical_key,
    extract_number,
    extract_relations,
    is_generic,
)

BANK_TITLE = "国家金融监督管理总局关于印发银团贷款业务管理办法的通知"


def extract(text: str, title: str = "测试办法", numbers=()):
    return extract_relations(
        [ChunkText(1, text)], own_title=title, own_numbers=list(numbers)
    )


def by_key(relations):
    return {relation.target_key: relation for relation in relations}


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("银监发〔2011〕85号", "银监发(2011)85号"),
        ("银监发[2011]85号", "银监发(2011)85号"),
        ("银保监办发（2022）118号", "银保监办发(2022)118号"),
        ("国家金融监督管理总局令[2024]7号", "国家金融监督管理总局令(2024)7号"),
        ("国家金融监督管理总局令2023年第4号", "国家金融监督管理总局令(2023)4号"),
        (
            "中国银行业监督管理委员会令2005年第1号",
            "中国银行业监督管理委员会令(2005)1号",
        ),
        ("银监发〔2011〕085号", "银监发(2011)85号"),
        ("没有文号的文字", None),
    ],
)
def test_numbers_are_normalized_across_bracket_styles(raw, expected):
    assert extract_number(raw) == expected


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("银团贷款业务指引", "银团贷款业务指引"),
        # 通知外壳：同一份文件的各种写法归到内层名称
        (BANK_TITLE, "银团贷款业务管理办法"),
        (
            "国家金融监督管理总局关于印发《银团贷款业务管理办法》的通知",
            "银团贷款业务管理办法",
        ),
        (
            "中国保监会关于试行〈保险资产风险五级分类指引〉的通知",
            "保险资产风险五级分类指引",
        ),
        ("中华人民共和国保险法", "保险法"),
        # 发文机关常被省略
        (
            "国家金融监督管理总局办公厅关于加强应用程序管理的通知",
            "关于加强应用程序管理的通知",
        ),
        ("关于加强应用程序管理的通知", "关于加强应用程序管理的通知"),
        # 末尾括注是文号时去掉，是标题的一部分时保留
        ("金融资产管理办法（银保监发〔2019〕1号）", "金融资产管理办法"),
        ("应用指引（第4号—第6号）", "应用指引第4号第6号"),
    ],
)
def test_canonical_key_unifies_ways_of_writing_a_title(title, expected):
    assert canonical_key(title) == expected


def test_generic_names_are_not_titles():
    assert is_generic("办法") and is_generic("指导意见") and is_generic("法")
    assert not is_generic("保险法")


def test_repeal_with_number_ignores_page_footer_link_to_itself():
    text = (
        "第六十一条本办法自2024年11月1日起实施。"
        "《银团贷款业务指引》（银监发〔2011〕85号）同时废止。"
        "附：国家金融监督管理总局发布《银团贷款业务管理办法》"
        "https://www.nfra.gov.cn/cn/view/pages/ItemDetail.html?docId=1181784"
    )
    [relation] = extract(text, BANK_TITLE)
    assert (relation.relation_type, relation.target_title) == (
        REPEALS,
        "银团贷款业务指引",
    )
    assert relation.target_number == "银监发(2011)85号"
    assert relation.confidence == 95
    assert "同时废止" in relation.excerpt


def test_repealing_several_documents_in_one_sentence():
    text = (
        "《商业银行合规风险管理指引》（银监发〔2006〕76号）、"
        "《保险公司合规管理办法》（保监发〔2016〕116号）、"
        "《中国保监会关于进一步加强保险公司合规管理工作有关问题的通知》"
        "（保监发〔2016〕38号）同时废止。其他规章与本办法不一致的，以本办法为准。"
    )
    relations = extract(text, "金融机构合规管理办法")
    assert [r.relation_type for r in relations] == [REPEALS] * 3
    assert {r.target_number for r in relations} == {
        "银监发(2006)76号",
        "保监发(2016)116号",
        "保监发(2016)38号",
    }


def test_repeal_in_either_word_order():
    relations = extract("本办法施行后，废止《旧办法》。")
    assert [(r.relation_type, r.target_title) for r in relations] == [
        (REPEALS, "旧办法")
    ]


def test_partial_repeal_of_an_article_is_not_a_repeal():
    [relation] = extract("《旧管理办法》第三条同时废止。")
    assert relation.relation_type == CITES
    assert relation.article == "第三条"


def test_laws_listed_after_according_to_are_the_legal_basis():
    text = (
        "第一条为促进银团贷款业务，根据《中华人民共和国银行业监督管理法》"
        "《中华人民共和国商业银行法》《中华人民共和国民法典》等法律法规，制定本办法。"
    )
    relations = extract(text, BANK_TITLE)
    assert {r.target_key: r.relation_type for r in relations} == {
        "银行业监督管理法": BASED_ON,
        "商业银行法": BASED_ON,
        "民法典": BASED_ON,
    }
    assert all(r.regulation_like for r in relations)


def test_basis_clause_with_a_name_and_a_number_between_enumerated_titles():
    text = (
        "根据《中华人民共和国中国人民银行法》、《国务院关于实施银行卡清算机构"
        "准入管理的决定》（国发〔2015〕22号），制定本办法。"
    )
    relations = by_key(extract(text, "银行卡清算机构管理办法"))
    # 发文机关“国务院”不进入比较键
    decision = relations["关于实施银行卡清算机构准入管理的决定"]
    assert decision.relation_type == BASED_ON
    assert decision.target_number == "国发(2015)22号"
    assert relations["中国人民银行法"].relation_type == BASED_ON


def test_penalty_clause_citing_an_article_is_a_citation_not_a_basis():
    text = "可依照《中华人民共和国银行业监督管理法》第四十六条规定给予处罚，并制定整改方案。"
    [relation] = extract(text)
    assert (relation.relation_type, relation.article) == (CITES, "第四十六条")
    assert relation.confidence == 65


def test_amending_articles_of_other_regulations():
    text = (
        "国家金融监督管理总局决定对部分规章进行修改：一、在《信托公司管理办法》"
        "第四十三条增加一款，作为第二款。二、在《信托公司股权管理暂行办法》"
        "第五十七条增加一款。"
    )
    relations = extract(text, "关于修改部分规章的决定")
    assert {(r.target_key, r.relation_type, r.article) for r in relations} == {
        ("信托公司管理办法", AMENDS, "第四十三条"),
        ("信托公司股权管理暂行办法", AMENDS, "第五十七条"),
    }


def test_revising_a_named_document_and_issuing_the_revised_one():
    text = (
        "财政部、金融监管总局对《会计师事务所职业责任保险暂行办法》"
        "（财会〔2015〕13号）进行了修订，形成《会计师事务所职业责任保险实施办法》。"
    )
    relations = extract(
        text, "财政部金融监管总局关于印发《会计师事务所职业责任保险实施办法》的通知"
    )
    [relation] = relations
    assert (relation.relation_type, relation.target_number) == (
        AMENDS,
        "财会(2015)13号",
    )


def test_quoted_text_of_amended_regulations_does_not_become_a_repeal():
    text = "本办法自2022年3月1日起施行。《旧的关联交易管理办法》（银保监发〔2019〕35号）同时废止。"
    [relation] = extract(text, "国家金融监督管理总局关于修改部分规章的决定")
    assert relation.relation_type == CITES


def test_one_relation_per_target_keeps_the_strongest_type_and_counts_mentions():
    text = (
        "参见《保险资金运用管理办法》。本办法依据《保险资金运用管理办法》制定。"
        "《保险资金运用管理办法》（保监发〔2018〕1号）同时废止。"
    )
    [relation] = extract(text)
    assert relation.relation_type == REPEALS
    assert relation.mentions == 3
    assert relation.target_number == "保监发(2018)1号"


def test_abbreviations_defined_in_the_text_count_as_the_full_title():
    text = (
        "可以按照本通知要求调整适用《银行保险机构公司治理准则》"
        "（银保监发〔2021〕14号，以下简称《公司治理准则》）。"
        "不适用《公司治理准则》第三十四条的规定。"
    )
    [relation] = extract(text, "关于部分非银机构差异化适用监管规定的通知")
    assert relation.target_key == "银行保险机构公司治理准则"
    assert relation.target_number == "银保监发(2021)14号"
    assert relation.mentions == 3
    # 同强度的多次提及合并时保留第一次的出处；一条边对应多个条号时显示哪个都不准确
    assert relation.article is None


def test_a_generic_abbreviation_without_a_definition_is_ignored():
    assert extract("本办法所称《办法》是指本规定。") == []


def test_mentions_of_the_document_itself_are_ignored_whatever_the_issuer_prefix():
    title = "国家金融监督管理总局办公厅关于促进设备更新和消费品以旧换新的通知"
    text = "附件：《关于促进设备更新和消费品以旧换新的通知》。参见《另一部办法》。"
    relations = extract(text, title)
    assert [r.target_key for r in relations] == ["另一部办法"]


def test_a_citation_of_its_own_number_is_a_self_reference():
    assert (
        extract("见《某办法》（金规〔2024〕14号）。", numbers=["金规(2024)14号"]) == []
    )


def test_titles_broken_across_lines_by_the_pdf_are_still_found():
    text = "《银团贷款\n业务指引》（银监发\n〔2011〕85号）同时\n废止。"
    [relation] = extract(text)
    assert relation.relation_type == REPEALS
    assert relation.target_number == "银监发(2011)85号"


def test_names_that_are_not_regulations_are_marked_so_they_can_be_dropped():
    text = "指标见《评价指标表》，格式见《中国人身保险业经验生命表（2025）》。"
    relations = extract(text)
    assert relations and not any(r.regulation_like for r in relations)


def test_relations_are_capped_and_strongest_first():
    cites = "".join(f"参见《第{i}号管理办法》。" for i in range(300))
    relations = extract(cites + "《某旧办法》同时废止。")
    assert len(relations) == 200
    assert relations[0].relation_type == REPEALS


def test_resolver_prefers_a_unique_number_then_a_unique_title():
    law, other, twin_a, twin_b = (uuid4() for _ in range(4))
    index = TitleIndex(
        [
            (law, "金融租赁公司管理办法", ["国家金融监督管理总局令〔2024〕6号"]),
            (other, "国家金融监督管理总局关于印发银团贷款业务管理办法的通知", []),
            (twin_a, "同名办法", []),
            (twin_b, "同名办法", []),
        ]
    )
    # 标题不同但文号相同：文号可靠
    assert index.resolve("金租办法", "国家金融监督管理总局令(2024)6号") == law
    assert index.resolve("金融租赁公司管理办法") == law
    # 通知外壳之内的名称能对上
    assert index.resolve("银团贷款业务管理办法") == other
    # 歧义与未收录都不乱连
    assert index.resolve("同名办法") is None
    assert index.resolve("从未入库的办法") is None
    assert index.resolve("办法") is None


def test_resolver_ignores_a_number_shared_by_several_documents():
    first, second = uuid4(), uuid4()
    index = TitleIndex(
        [
            (first, "甲办法", ["金规〔2024〕1号"]),
            (second, "乙办法", ["金规〔2024〕1号"]),
        ]
    )
    assert index.resolve("丙办法", "金规(2024)1号") is None
    assert index.resolve("甲办法", "金规(2024)1号") == first
