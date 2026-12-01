from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.graph import canonical_key
from app.main import app
from app.models import Document, DocumentRelation, DocumentVersion
from tests.test_search_api import search as search  # noqa: F401  (fixture)

URL = "/api/v1/graph"
LAW = "中华人民共和国银行业监督管理法"


def relate(
    search, source, relation_type, title, *, target=None, number=None, **values
) -> int:
    """登记一条关系；来源取该制度已发布（或待发布）的版本。"""
    with search.db() as db:
        version = db.scalar(
            select(DocumentVersion).where(
                DocumentVersion.document_id == source.id,
                DocumentVersion.status.in_(("published", "ready")),
            )
        )
        row = DocumentRelation(
            source_version_id=version.id,
            source_document_id=source.id,
            target_document_id=target.id if target else None,
            target_title=title,
            target_key=canonical_key(title),
            target_number=number,
            relation_type=relation_type,
            confidence=values.pop("confidence", 60),
            mentions=values.pop("mentions", 1),
            excerpt=values.pop("excerpt", f"……参见《{title}》……"),
            **values,
        )
        db.add(row)
        db.commit()
        return row.id


def add_published(search, title, **document_values) -> Document:
    with search.db() as db:
        document = Document(title=title, issuer="金融监管总局", **document_values)
        db.add(document)
        db.flush()
        db.add(
            DocumentVersion(
                document_id=document.id,
                status="published",
                file_name="x.pdf",
                file_type="pdf",
                size_bytes=1,
                sha256=uuid4().hex * 2,
                object_key="k",
                parse_options={},
            )
        )
        db.commit()
        return document


def nodes_of(body):
    return {node["id"]: node for node in body["nodes"]}


def seed_relations(search):
    """A 依据一部未收录的法，引用已发布的 B，引用未发布的 C；B 也引用那部法；C 引用 A。"""
    ids = search.ids
    relate(search, ids.securities, "based_on", LAW)
    relate(
        search,
        ids.securities,
        "cites",
        "非银行支付机构监督管理条例",
        target=ids.payment,
    )
    relate(search, ids.securities, "cites", "证券登记结算办法", target=ids.draft)
    relate(search, ids.payment, "cites", LAW)
    # 来源是未发布的版本：对用户不可见
    relate(search, ids.draft, "cites", "证券公司风险处置条例", target=ids.securities)


def test_graph_requires_login():
    client = TestClient(app, raise_server_exceptions=False)
    for path in (
        "/overview",
        f"/subgraph?document_ids={uuid4()}",
        f"/documents/{uuid4()}",
        "/edges/1",
    ):
        response = client.get(URL + path)
        assert (response.status_code, response.json()["code"]) == (401, "AUTH_REQUIRED")


def test_neighborhood_links_published_documents_and_names_missing_ones(search):
    seed_relations(search)
    ids = search.ids
    response = search.client.get(f"{URL}/documents/{ids.securities.id}")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    nodes = nodes_of(body)
    assert body["center"] == str(ids.securities.id) and not body["truncated"]
    assert set(nodes) == {
        str(ids.securities.id),
        str(ids.payment.id),
        f"ext:{canonical_key(LAW)}",
        f"ext:{canonical_key('证券登记结算办法')}",
    }
    center = nodes[str(ids.securities.id)]
    assert (center["kind"], center["focus"], center["degree"]) == ("document", True, 3)
    # 未发布的制度只以条文里写下的名称出现，且标记为未收录
    law = nodes[f"ext:{canonical_key(LAW)}"]
    assert (law["kind"], law["title"], law["degree"]) == ("external", LAW, 2)
    assert nodes[f"ext:{canonical_key('证券登记结算办法')}"]["kind"] == "external"
    # 来源为未发布版本的关系不出现；B 对那部法的引用因两端都在图内而被补上
    assert len(body["edges"]) == 4
    assert {(edge["relation_type"]) for edge in body["edges"]} == {"based_on", "cites"}


def test_depth_two_reaches_other_documents_through_a_shared_external_law(search):
    seed_relations(search)
    other = add_published(search, "银行业监督管理办法")
    relate(search, other, "based_on", LAW)

    shallow = search.client.get(f"{URL}/documents/{search.ids.securities.id}").json()
    deep = search.client.get(
        f"{URL}/documents/{search.ids.securities.id}", params={"depth": 2}
    ).json()

    assert str(other.id) not in nodes_of(shallow)
    assert str(other.id) in nodes_of(deep)
    assert len(deep["edges"]) == len(shallow["edges"]) + 1
    assert (
        search.client.get(
            f"{URL}/documents/{search.ids.securities.id}", params={"depth": 3}
        ).status_code
        == 422
    )


def test_neighborhood_of_unpublished_or_unknown_document_is_not_found(search):
    seed_relations(search)
    for document_id in (search.ids.draft.id, uuid4()):
        response = search.client.get(f"{URL}/documents/{document_id}")
        assert (response.status_code, response.json()["code"]) == (
            404,
            "DOCUMENT_NOT_FOUND",
        )


def test_relation_types_can_be_filtered(search):
    seed_relations(search)
    relate(search, search.ids.securities, "repeals", "证券公司风险处置暂行办法")

    body = search.client.get(
        f"{URL}/documents/{search.ids.securities.id}", params={"types": ["repeals"]}
    ).json()
    assert [edge["relation_type"] for edge in body["edges"]] == ["repeals"]
    assert len(body["nodes"]) == 2
    assert (
        search.client.get(
            f"{URL}/documents/{search.ids.securities.id}", params={"types": ["likes"]}
        ).status_code
        == 422
    )


def test_node_limit_keeps_the_most_important_relations(search):
    for number in range(12):
        relate(search, search.ids.securities, "cites", f"第{number}号管理办法")
    relate(search, search.ids.securities, "repeals", "被废止的旧条例")

    body = search.client.get(
        f"{URL}/documents/{search.ids.securities.id}", params={"limit": 10}
    ).json()
    assert body["truncated"] and len(body["nodes"]) == 10
    # 废止比普通引用优先保留
    assert f"ext:{canonical_key('被废止的旧条例')}" in nodes_of(body)


def test_subgraph_covers_the_given_documents_and_their_neighbours(search):
    seed_relations(search)
    ids = search.ids
    response = search.client.get(
        URL + "/subgraph",
        params={"document_ids": [str(ids.securities.id), str(ids.securities.id)]},
    )
    body = response.json()
    nodes = nodes_of(body)
    assert response.status_code == 200 and body["center"] is None
    assert nodes[str(ids.securities.id)]["focus"] is True
    assert nodes[str(ids.payment.id)]["focus"] is False
    assert len(body["edges"]) == 4


def test_subgraph_ignores_unpublished_documents_and_validates_input(search):
    seed_relations(search)
    only_draft = search.client.get(
        URL + "/subgraph", params={"document_ids": [str(search.ids.draft.id)]}
    )
    assert only_draft.status_code == 200
    assert only_draft.json()["nodes"] == [] and only_draft.json()["edges"] == []

    assert search.client.get(URL + "/subgraph").status_code == 422
    too_many = [str(uuid4()) for _ in range(51)]
    assert (
        search.client.get(
            URL + "/subgraph", params={"document_ids": too_many}
        ).status_code
        == 422
    )


def test_withdrawn_documents_drop_out_of_the_graph(search):
    seed_relations(search)
    with search.db() as db:
        version = db.scalar(
            select(DocumentVersion).where(
                DocumentVersion.document_id == search.ids.securities.id,
                DocumentVersion.status == "published",
            )
        )
        version.status = "archived"
        db.commit()

    gone = search.client.get(f"{URL}/documents/{search.ids.securities.id}")
    assert gone.status_code == 404
    # B 仍可见，但 A 发出的关系随 A 下架而消失；A 也不再是 B 的已发布邻居
    body = search.client.get(f"{URL}/documents/{search.ids.payment.id}").json()
    assert str(search.ids.securities.id) not in nodes_of(body)
    assert len(body["edges"]) == 1


def test_overview_follows_the_library_filters(search):
    seed_relations(search)
    ids = search.ids
    with search.db() as db:
        db.get(Document, ids.securities.id).category = "证券监管"
        db.get(Document, ids.payment.id).category = "支付清算"
        db.commit()

    everything = search.client.get(URL + "/overview").json()
    assert len(everything["edges"]) == 4
    assert str(ids.payment.id) in nodes_of(everything)

    securities = search.client.get(
        URL + "/overview", params={"category": "证券监管"}
    ).json()
    nodes = nodes_of(securities)
    # B 被筛选条件排除，A 对 B 的关系不显示；未收录的制度仍显示
    assert str(ids.payment.id) not in nodes
    assert f"ext:{canonical_key(LAW)}" in nodes

    internal_only = search.client.get(
        URL + "/overview", params={"category": "证券监管", "external": False}
    ).json()
    assert internal_only["nodes"] == [] and internal_only["edges"] == []

    assert search.client.get(URL + "/overview", params={"limit": 5}).status_code == 422


def test_overview_hides_repealed_documents_like_the_library_does(search):
    seed_relations(search)
    with search.db() as db:
        for version in db.scalars(
            select(DocumentVersion).where(
                DocumentVersion.document_id == search.ids.securities.id,
                DocumentVersion.status == "published",
            )
        ):
            version.validity_status = "repealed"
        db.commit()

    shown = search.client.get(URL + "/overview").json()
    hidden = search.client.get(
        URL + "/overview", params={"include_repealed": False}
    ).json()
    assert str(search.ids.securities.id) in nodes_of(shown)
    assert str(search.ids.securities.id) not in nodes_of(hidden)


def test_overview_keeps_the_best_connected_nodes_when_over_the_limit(search):
    for number in range(14):
        relate(search, search.ids.securities, "cites", f"第{number}号管理办法")

    body = search.client.get(URL + "/overview", params={"limit": 10}).json()
    assert body["truncated"] and len(body["nodes"]) <= 10
    # 连接最多的制度一定保留
    assert str(search.ids.securities.id) in nodes_of(body)


def test_edge_evidence_points_back_to_the_source_text(search):
    ids = search.ids
    edge = relate(
        search,
        ids.securities,
        "repeals",
        "旧条例",
        number="银监发(2011)85号",
        article=None,
        mentions=2,
        confidence=95,
        evidence_chunk_id=ids.current_chunks[1],
        excerpt="……《旧条例》（银监发〔2011〕85号）同时废止……",
    )

    response = search.client.get(f"{URL}/edges/{edge}")
    assert response.status_code == 200
    body = response.json()
    assert body["relation_type"] == "repeals" and body["method"] == "rule"
    assert body["document"]["title"] == "证券公司风险处置条例"
    assert body["chunk_id"] == ids.current_chunks[1]
    assert "同时废止" in body["excerpt"]
    assert (body["target_title"], body["target_number"]) == (
        "旧条例",
        "银监发(2011)85号",
    )
    assert body["target_document_id"] is None and body["version"]["id"]


def test_rejected_relations_are_hidden_everywhere_and_confirmed_ones_are_marked(search):
    ids = search.ids
    rejected = relate(
        search, ids.securities, "cites", "被驳回的条例", review_status="rejected"
    )
    confirmed = relate(
        search, ids.securities, "amends", "被确认的条例", review_status="confirmed"
    )

    body = search.client.get(f"{URL}/documents/{ids.securities.id}").json()
    assert [edge["id"] for edge in body["edges"]] == [confirmed]
    assert body["edges"][0]["confirmed"] is True
    assert search.client.get(f"{URL}/edges/{rejected}").status_code == 404
    assert search.client.get(f"{URL}/edges/{confirmed}").json()["confirmed"] is True
    overview = search.client.get(URL + "/overview").json()
    assert rejected not in [edge["id"] for edge in overview["edges"]]


def test_semantic_relations_never_point_at_unpublished_documents(search):
    ids = search.ids
    near = relate(
        search,
        ids.securities,
        "related",
        "非银行支付机构监督管理条例",
        target=ids.payment,
        method="semantic",
    )
    relate(
        search,
        ids.securities,
        "related",
        "证券登记结算办法",
        target=ids.draft,
        method="semantic",
    )

    for body in (
        search.client.get(f"{URL}/documents/{ids.securities.id}").json(),
        search.client.get(URL + "/overview").json(),
    ):
        assert [edge["id"] for edge in body["edges"]] == [near]
        assert body["edges"][0]["method"] == "semantic"
        # 没发布的对方不会以“未收录制度”的面目出现
        assert not [node for node in body["nodes"] if node["kind"] == "external"]


def test_edge_from_an_unpublished_version_is_not_found(search):
    hidden = relate(
        search,
        search.ids.draft,
        "cites",
        "证券公司风险处置条例",
        target=search.ids.securities,
    )
    for edge in (hidden, 999999):
        response = search.client.get(f"{URL}/edges/{edge}")
        assert (response.status_code, response.json()["code"]) == (
            404,
            "RELATION_NOT_FOUND",
        )
