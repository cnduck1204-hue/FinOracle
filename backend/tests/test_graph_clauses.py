"""条文级下钻：一条关系在哪些条文里出现，每个切片引用了谁，每一条被引用了几次。"""

from uuid import uuid4

from app.models import RelationMention
from tests.test_graph_api import add_published, relate
from tests.test_search_api import search as search  # noqa: F401  (fixture)

URL = "/api/v1/graph"


def mention(
    search, relation_id, ordinal, chunk_id, cited=None, kind="cites", text="……"
):
    with search.db() as db:
        db.add(
            RelationMention(
                relation_id=relation_id,
                ordinal=ordinal,
                chunk_id=chunk_id,
                relation_type=kind,
                cited_article=cited,
                excerpt=text,
            )
        )
        db.commit()


def seed(search):
    """证券公司风险处置条例（A）的第一条、第六条引用了支付条例（B）的第一条。"""
    ids = search.ids
    first, sixth = ids.current_chunks
    edge = relate(
        search,
        ids.securities,
        "cites",
        "非银行支付机构监督管理条例",
        target=ids.payment,
    )
    mention(
        search,
        edge,
        0,
        first,
        "第一条",
        text="依照《非银行支付机构监督管理条例》第一条",
    )
    mention(search, edge, 1, sixth, "第一条第二款", text="另见该条例第一条第二款")
    mention(search, edge, 2, sixth, None, text="参见《非银行支付机构监督管理条例》")
    return edge


def test_an_edge_lists_every_mention_with_where_it_stands_and_what_it_cites(search):  # noqa: F811
    edge = seed(search)
    body = search.client.get(f"{URL}/edges/{edge}").json()

    assert [
        (o["chunk_id"], o["cited_article"], o["location"]["article"])
        for o in body["occurrences"]
    ] == [
        (search.ids.current_chunks[0], "第一条", "第一条"),
        (search.ids.current_chunks[1], "第一条第二款", "第六条"),
        (search.ids.current_chunks[1], None, "第六条"),
    ]
    assert body["occurrences"][0]["location"]["chapter"] == "第一章 总则"
    assert "第一条" in body["occurrences"][0]["excerpt"]


def test_a_mention_whose_chunk_was_replaced_has_no_location(search):  # noqa: F811
    edge = relate(search, search.ids.securities, "cites", "某条例")
    mention(search, edge, 0, 987654, None, text="旧切片里的提及")
    [only] = search.client.get(f"{URL}/edges/{edge}").json()["occurrences"]
    assert only["chunk_id"] is None and only["location"] is None
    assert only["excerpt"] == "旧切片里的提及"


def test_each_clause_lists_who_it_cites_and_each_article_counts_its_citations(search):  # noqa: F811
    ids = search.ids
    edge = seed(search)
    first, sixth = ids.current_chunks

    outgoing = search.client.get(f"{URL}/documents/{ids.securities.id}/clauses").json()
    assert set(outgoing["outgoing"]) == {str(first), str(sixth)}
    assert [
        (c["target_title"], c["cited_article"])
        for c in outgoing["outgoing"][str(sixth)]
    ] == [
        ("非银行支付机构监督管理条例", "第一条第二款"),
        ("非银行支付机构监督管理条例", None),
    ]
    only = outgoing["outgoing"][str(first)][0]
    assert only["relation_id"] == edge and only["target_document_id"] == str(
        ids.payment.id
    )
    assert outgoing["incoming"] == {}

    # 被引用的一方：第一条被引用了两次（第二款并入所在的条）
    incoming = search.client.get(f"{URL}/documents/{ids.payment.id}/clauses").json()
    assert incoming["incoming"] == {"第一条": 2}
    assert incoming["outgoing"] == {}


def test_a_target_that_is_not_in_the_library_stays_a_name_as_written(search):  # noqa: F811
    ids = search.ids
    edge = relate(search, ids.securities, "based_on", "中华人民共和国证券法")
    mention(search, edge, 0, ids.current_chunks[0], None, kind="based_on")
    [item] = search.client.get(f"{URL}/documents/{ids.securities.id}/clauses").json()[
        "outgoing"
    ][str(ids.current_chunks[0])]
    assert (item["target_title"], item["target_document_id"]) == (
        "中华人民共和国证券法",
        None,
    )


def test_citations_of_an_article_name_the_clauses_that_cite_it(search):  # noqa: F811
    ids = search.ids
    seed(search)
    for article in ("第一条", "第一条第二款"):
        body = search.client.get(
            f"{URL}/documents/{ids.payment.id}/citations", params={"article": article}
        ).json()
        assert body["total"] == 2
        assert {item["source"]["title"] for item in body["items"]} == {
            "证券公司风险处置条例"
        }
        assert [item["location"]["article"] for item in body["items"]] == [
            "第一条",
            "第六条",
        ]
        assert [item["cited_article"] for item in body["items"]] == [
            "第一条",
            "第一条第二款",
        ]

    other = search.client.get(
        f"{URL}/documents/{ids.payment.id}/citations", params={"article": "第九条"}
    ).json()
    assert other == {"items": [], "total": 0}


def test_only_visible_citations_are_counted(search):  # noqa: F811
    ids = search.ids
    seed(search)
    # 来源是未发布的版本、被驳回的关系、制度对自己的引用，都不算
    hidden = relate(
        search, ids.draft, "cites", "非银行支付机构监督管理条例", target=ids.payment
    )
    mention(search, hidden, 0, ids.draft_chunks[0], "第一条")
    other = add_published(search, "另一部办法")
    rejected = relate(
        search,
        other,
        "cites",
        "非银行支付机构监督管理条例",
        target=ids.payment,
        review_status="rejected",
    )
    mention(search, rejected, 0, None, "第一条")
    own = relate(search, ids.payment, "cites", "自引的条例", target=ids.payment)
    mention(search, own, 0, ids.payment_chunks[0], "第一条")

    body = search.client.get(f"{URL}/documents/{ids.payment.id}/clauses").json()
    assert body["incoming"] == {"第一条": 2}


def test_clause_endpoints_need_a_published_document_and_an_article(search):  # noqa: F811
    ids = search.ids
    for path in ("clauses", "citations"):
        for document_id in (ids.draft.id, uuid4()):
            response = search.client.get(
                f"{URL}/documents/{document_id}/{path}", params={"article": "第一条"}
            )
            assert (response.status_code, response.json()["code"]) == (
                404,
                "DOCUMENT_NOT_FOUND",
            )
    assert (
        search.client.get(f"{URL}/documents/{ids.payment.id}/citations").status_code
        == 422
    )
