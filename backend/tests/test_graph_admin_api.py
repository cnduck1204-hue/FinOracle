from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api.dependencies import require_current_user
from app.main import app
from app.models import DocumentRelation
from tests.test_graph_api import add_published, relate
from tests.test_ingestion_api import make_user
from tests.test_search_api import search as search  # noqa: F401  (fixture)

ADMIN = "/api/v1/admin/graph"
PUBLIC = "/api/v1/graph"


@pytest.fixture
def admin(search):  # noqa: F811
    """以真实存在的管理员身份访问；复核人有外键约束，必须是数据库里的用户。"""
    user = make_user("admin")
    with search.db() as db:
        db.add(user)
        db.commit()

    async def identity():
        return user

    app.dependency_overrides[require_current_user] = identity
    search.admin = user
    return search


def row(search, relation_id: int) -> DocumentRelation:
    with search.db() as db:
        return db.scalar(
            select(DocumentRelation).where(DocumentRelation.id == relation_id)
        )


def test_review_endpoints_are_for_administrators_only(search):  # noqa: F811
    for method, path in (
        ("get", f"{ADMIN}/summary"),
        ("get", f"{ADMIN}/relations"),
        ("patch", f"{ADMIN}/relations/1"),
        ("delete", f"{ADMIN}/relations/1"),
    ):
        response = getattr(search.client, method)(path)
        assert (response.status_code, response.json()["code"]) == (
            403,
            "ADMIN_REQUIRED",
        )
    anonymous = TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.pop(require_current_user)
    assert anonymous.get(f"{ADMIN}/summary").status_code == 401


def test_the_list_puts_unreviewed_low_confidence_relations_first(admin):
    ids = admin.ids
    confirmed = relate(
        admin,
        ids.securities,
        "cites",
        "已确认的条例",
        confidence=30,
        review_status="confirmed",
    )
    sure = relate(admin, ids.securities, "repeals", "把握很大的条例", confidence=95)
    doubtful = relate(admin, ids.securities, "cites", "存疑的条例", confidence=45)
    rejected = relate(
        admin,
        ids.securities,
        "cites",
        "已驳回的条例",
        confidence=20,
        review_status="rejected",
    )

    body = admin.client.get(f"{ADMIN}/relations").json()
    assert [item["id"] for item in body["items"]] == [
        doubtful,
        sure,
        confirmed,
        rejected,
    ]
    assert body["total"] == 4
    first = body["items"][0]
    assert first["source"]["title"] == "证券公司风险处置条例"
    assert first["source"]["published"] is True
    assert first["target_document_id"] is None and first["target_published"] is False


def test_the_list_can_be_filtered_and_paged(admin):
    ids = admin.ids
    relate(admin, ids.securities, "repeals", "旧条例", confidence=90)
    relate(
        admin, ids.securities, "cites", "支付条例", target=ids.payment, confidence=50
    )
    relate(admin, ids.draft, "cites", "证券登记", confidence=60)

    def ids_of(**params):
        body = admin.client.get(f"{ADMIN}/relations", params=params).json()
        return [item["target_title"] for item in body["items"]]

    assert ids_of(relation_type="repeals") == ["旧条例"]
    assert ids_of(max_confidence=55) == ["支付条例"]
    assert ids_of(unresolved=True) == ["证券登记", "旧条例"]
    assert ids_of(unresolved=False) == ["支付条例"]
    # 按来源制度、对方名称或对方制度的标题搜索
    assert ids_of(q="非银行") == ["支付条例"]
    assert ids_of(q="旧条") == ["旧条例"]
    assert ids_of(method="semantic") == []
    page = admin.client.get(
        f"{ADMIN}/relations", params={"page": 2, "page_size": 2}
    ).json()
    assert (page["total"], len(page["items"]), page["page"]) == (3, 1, 2)
    # 未发布版本发出的关系管理员也能看到，并标明用户看不到
    mine = admin.client.get(f"{ADMIN}/relations", params={"q": "证券登记"}).json()[
        "items"
    ][0]
    assert mine["source"]["published"] is False
    assert (
        admin.client.get(
            f"{ADMIN}/relations", params={"review_status": "bogus"}
        ).status_code
        == 422
    )


def test_rejecting_hides_the_relation_from_users_and_restoring_brings_it_back(admin):
    ids = admin.ids
    edge = relate(admin, ids.securities, "cites", "待复核的条例")

    rejected = admin.client.patch(
        f"{ADMIN}/relations/{edge}", json={"review_status": "rejected"}
    )
    assert rejected.status_code == 200
    body = rejected.json()
    assert body["review_status"] == "rejected" and body["reviewed_at"]
    assert row(admin, edge).reviewed_by == admin.admin.id
    assert admin.client.get(f"{PUBLIC}/edges/{edge}").status_code == 404

    restored = admin.client.patch(
        f"{ADMIN}/relations/{edge}", json={"review_status": "auto"}
    )
    assert restored.json()["reviewed_at"] is None
    assert row(admin, edge).reviewed_by is None
    assert admin.client.get(f"{PUBLIC}/edges/{edge}").status_code == 200


def test_correcting_the_type_or_target_counts_as_a_confirmation(admin):
    ids = admin.ids
    edge = relate(admin, ids.securities, "cites", "支付条例", confidence=50)

    changed = admin.client.patch(
        f"{ADMIN}/relations/{edge}", json={"relation_type": "amends"}
    )
    assert (changed.json()["relation_type"], changed.json()["review_status"]) == (
        "amends",
        "confirmed",
    )

    linked = admin.client.patch(
        f"{ADMIN}/relations/{edge}", json={"target_document_id": str(ids.payment.id)}
    )
    body = linked.json()
    assert body["target_document_id"] == str(ids.payment.id)
    assert body["target_document_title"] == "非银行支付机构监督管理条例"
    assert body["target_published"] is True

    unlinked = admin.client.patch(
        f"{ADMIN}/relations/{edge}", json={"target_document_id": None}
    )
    assert unlinked.json()["target_document_id"] is None


def test_review_requests_are_validated(admin):
    ids = admin.ids
    edge = relate(admin, ids.securities, "cites", "某条例")
    url = f"{ADMIN}/relations/{edge}"

    assert admin.client.patch(url, json={}).status_code == 422
    assert admin.client.patch(url, json={"review_status": None}).status_code == 422
    assert admin.client.patch(url, json={"relation_type": "likes"}).status_code == 422
    assert admin.client.patch(url, json={"surprise": 1}).status_code == 422
    same = admin.client.patch(url, json={"target_document_id": str(ids.securities.id)})
    assert (same.status_code, same.json()["code"]) == (422, "RELATION_INVALID")
    unknown = admin.client.patch(url, json={"target_document_id": str(uuid4())})
    assert (unknown.status_code, unknown.json()["code"]) == (404, "DOCUMENT_NOT_FOUND")
    missing = admin.client.patch(
        f"{ADMIN}/relations/999999", json={"review_status": "confirmed"}
    )
    assert (missing.status_code, missing.json()["code"]) == (404, "RELATION_NOT_FOUND")


def test_an_administrator_can_add_a_relation_by_hand(admin):
    ids = admin.ids
    created = admin.client.post(
        f"{ADMIN}/relations",
        json={
            "source_document_id": str(ids.securities.id),
            "target_document_id": str(ids.payment.id),
            "relation_type": "amends",
        },
    )
    assert created.status_code == 201
    body = created.json()
    assert (body["method"], body["review_status"], body["confidence"]) == (
        "manual",
        "confirmed",
        100,
    )
    assert body["target_published"] is True
    # 用户立即可见
    public = admin.client.get(f"{PUBLIC}/documents/{ids.securities.id}").json()
    edge = next(edge for edge in public["edges"] if edge["id"] == body["id"])
    assert (edge["relation_type"], edge["method"], edge["confirmed"]) == (
        "amends",
        "manual",
        True,
    )


def test_adding_a_relation_is_checked(admin):
    ids = admin.ids
    payload = {
        "source_document_id": str(ids.securities.id),
        "target_document_id": str(ids.payment.id),
        "relation_type": "cites",
    }
    assert admin.client.post(f"{ADMIN}/relations", json=payload).status_code == 201
    duplicate = admin.client.post(f"{ADMIN}/relations", json=payload)
    assert (duplicate.status_code, duplicate.json()["code"]) == (409, "RELATION_EXISTS")

    same = admin.client.post(
        f"{ADMIN}/relations",
        json=payload | {"target_document_id": str(ids.securities.id)},
    )
    assert (same.status_code, same.json()["code"]) == (422, "RELATION_INVALID")
    unpublished = admin.client.post(
        f"{ADMIN}/relations", json=payload | {"source_document_id": str(ids.draft.id)}
    )
    assert (unpublished.status_code, unpublished.json()["code"]) == (
        409,
        "RELATION_SOURCE_NOT_PUBLISHED",
    )
    unknown = admin.client.post(
        f"{ADMIN}/relations", json=payload | {"target_document_id": str(uuid4())}
    )
    assert (unknown.status_code, unknown.json()["code"]) == (404, "DOCUMENT_NOT_FOUND")


def test_only_manual_relations_can_be_deleted(admin):
    ids = admin.ids
    automatic = relate(admin, ids.securities, "cites", "自动识别的条例")
    manual = admin.client.post(
        f"{ADMIN}/relations",
        json={
            "source_document_id": str(ids.securities.id),
            "target_document_id": str(ids.payment.id),
            "relation_type": "cites",
        },
    ).json()["id"]

    refused = admin.client.delete(f"{ADMIN}/relations/{automatic}")
    assert (refused.status_code, refused.json()["code"]) == (
        409,
        "RELATION_NOT_DELETABLE",
    )
    assert admin.client.delete(f"{ADMIN}/relations/{manual}").status_code == 204
    assert row(admin, manual) is None
    assert admin.client.delete(f"{ADMIN}/relations/{manual}").status_code == 404


def test_the_summary_counts_what_needs_attention(admin):
    ids = admin.ids
    relate(admin, ids.securities, "cites", "存疑的条例", confidence=45)
    relate(
        admin,
        ids.securities,
        "repeals",
        "把握很大的条例",
        confidence=95,
        target=ids.payment,
    )
    relate(
        admin,
        ids.securities,
        "amends",
        "已确认的条例",
        confidence=40,
        review_status="confirmed",
    )

    body = admin.client.get(f"{ADMIN}/summary").json()
    assert body["total"] == 3
    assert body["by_review"] == {"auto": 2, "confirmed": 1}
    assert body["by_type"] == {"cites": 1, "repeals": 1, "amends": 1}
    assert body["by_method"] == {"rule": 3}
    # 目标未解析的有两条；自动生成且置信度低于 70 的只有存疑的那条（已确认的不再算）
    assert (body["unresolved"], body["needs_attention"]) == (2, 1)


def test_documents_with_the_same_name_are_listed_for_the_administrator(admin):
    ids = admin.ids
    # 同一份文件导入了两次，另有一份“关于印发《X》的通知”与“X”规范化后同名
    twin = add_published(admin, ids.securities.title)
    notice = add_published(
        admin, f"国家金融监督管理总局关于印发《{ids.payment.title}》的通知"
    )

    body = admin.client.get(f"{ADMIN}/duplicates").json()
    assert len(body["groups"]) == 2
    securities = next(
        g
        for g in body["groups"]
        if ids.securities.title in {d["title"] for d in g["documents"]}
    )
    assert {d["document_id"] for d in securities["documents"]} == {
        str(ids.securities.id),
        str(twin.id),
    }
    payment = next(
        g
        for g in body["groups"]
        if ids.payment.title in {d["title"] for d in g["documents"]}
    )
    assert {d["document_id"] for d in payment["documents"]} == {
        str(ids.payment.id),
        str(notice.id),
    }
    assert all(
        set(d) >= {"file_name", "chunk_count", "published_at"}
        for d in payment["documents"]
    )
    assert admin.client.get(f"{ADMIN}/summary").json()["duplicate_groups"] == 2


def test_a_library_without_duplicates_reports_none(admin):
    assert admin.client.get(f"{ADMIN}/duplicates").json() == {"groups": []}
    assert admin.client.get(f"{ADMIN}/summary").json()["duplicate_groups"] == 0


def test_confirm_all_relations_respects_filters_and_preserves_rejected(admin):
    ids = admin.ids
    low = relate(admin, ids.securities, "cites", "低置信度制度", confidence=50)
    high = relate(
        admin,
        ids.securities,
        "based_on",
        "高置信度制度",
        confidence=92,
        target=ids.payment,
    )
    rejected = relate(
        admin,
        ids.securities,
        "amends",
        "已驳回制度",
        confidence=40,
        review_status="rejected",
    )

    # 先按筛选条件确认（低置信度）
    filtered = admin.client.post(
        f"{ADMIN}/relations/confirm-all", json={"max_confidence": 69}
    )
    assert filtered.status_code == 200
    assert filtered.json() == {"confirmed_count": 1}
    assert row(admin, low).review_status == "confirmed"
    assert row(admin, high).review_status == "auto"
    assert row(admin, rejected).review_status == "rejected"

    # 再无筛选一键确认全部剩余待复核
    all_res = admin.client.post(f"{ADMIN}/relations/confirm-all", json={})
    assert all_res.status_code == 200
    assert all_res.json() == {"confirmed_count": 1}
    assert row(admin, high).review_status == "confirmed"
    # 已驳回的永远不会被覆盖
    assert row(admin, rejected).review_status == "rejected"

    # 再次调用确认数为 0
    again = admin.client.post(f"{ADMIN}/relations/confirm-all")
    assert again.status_code == 200
    assert again.json() == {"confirmed_count": 0}

