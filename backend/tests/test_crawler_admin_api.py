"""增量采集管理端 API 单元测试：权限控制、数据源 CRUD、手动触发与 409 防重入。"""

from __future__ import annotations

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.api.dependencies import require_current_user
from app.main import app
from tests.test_ingestion_api import make_user
from tests.test_search_api import search as search  # noqa: F401  (fixture)

BASE = "/api/v1/admin/crawler"


@pytest.fixture
def admin(search):  # noqa: F811
    user = make_user("admin")
    with search.db() as db:
        db.add(user)
        db.commit()

    async def identity():
        return user

    app.dependency_overrides[require_current_user] = identity
    search.admin = user
    return search


def _sample_payload(**overrides):
    data = {
        "name": "深交所行政法规",
        "adapter": "szse",
        "enabled": True,
        "allowed_hosts": ["investor.szse.cn"],
        "seeds": ["https://investor.szse.cn/lawrules/rules/regu/index.html"],
        "link_pattern": r"^https://investor\.szse\.cn/lawrules/rules/.*\.pdf(?:\?|$)",
        "max_depth": 1,
        "max_tasks": 20,
        "interval_seconds": 2.0,
        "timeout_seconds": 25,
        "respect_robots": True,
        "default_issuer": "深圳证券交易所",
        "default_category": "证券法规",
        "default_tags": ["深交所"],
        "schedule_interval_minutes": 1440,
    }
    data.update(overrides)
    return data


def test_crawler_endpoints_require_admin(search):  # noqa: F811
    for method, path in (
        ("get", f"{BASE}/sources"),
        ("post", f"{BASE}/sources"),
        ("get", f"{BASE}/runs"),
        ("get", f"{BASE}/runs/{uuid4()}"),
    ):
        response = getattr(search.client, method)(path)
        assert (response.status_code, response.json()["code"]) == (
            403,
            "ADMIN_REQUIRED",
        )
    anonymous = TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.pop(require_current_user)
    assert anonymous.get(f"{BASE}/sources").status_code == 401


def test_source_crud_and_validation(admin):
    # 创建数据源
    created = admin.client.post(f"{BASE}/sources", json=_sample_payload())
    assert created.status_code == 201
    body = created.json()
    source_id = body["id"]
    assert body["name"] == "深交所行政法规"
    assert body["next_run_at"] is not None

    # 重名返回 409
    dup = admin.client.post(f"{BASE}/sources", json=_sample_payload())
    assert dup.status_code == 409
    assert dup.json()["code"] == "CRAWL_SOURCE_EXISTS"

    # 种子不在允许域名返回 422
    bad_seed = admin.client.post(
        f"{BASE}/sources",
        json=_sample_payload(
            name="非法种子源",
            seeds=["https://other.example.com/index.html"],
        ),
    )
    assert bad_seed.status_code == 422
    assert bad_seed.json()["code"] == "INVALID_CRAWL_CONFIG"

    # 列表查询
    listed = admin.client.get(f"{BASE}/sources")
    assert listed.status_code == 200
    assert len(listed.json()) == 1

    # 更新为停用
    updated = admin.client.patch(
        f"{BASE}/sources/{source_id}",
        json={"enabled": False, "schedule_interval_minutes": None},
    )
    assert updated.status_code == 200
    assert updated.json()["enabled"] is False
    assert updated.json()["next_run_at"] is None

    # 删除
    deleted = admin.client.delete(f"{BASE}/sources/{source_id}")
    assert deleted.status_code == 204
    assert admin.client.get(f"{BASE}/sources").json() == []


def test_trigger_run_prevents_concurrent_duplicate_and_lists_detail(admin):
    source_id = admin.client.post(f"{BASE}/sources", json=_sample_payload()).json()[
        "id"
    ]

    # 首次手动触发成功（202 Accepted）
    triggered = admin.client.post(f"{BASE}/sources/{source_id}/run")
    assert triggered.status_code == 202
    run = triggered.json()
    assert run["status"] == "queued"
    assert run["trigger"] == "manual"
    assert run["source_name"] == "深交所行政法规"

    # 再次触发同一活跃源返回 409
    second = admin.client.post(f"{BASE}/sources/{source_id}/run")
    assert second.status_code == 409
    assert second.json()["code"] == "CRAWL_IN_PROGRESS"

    # 删除活跃源也返回 409
    delete_active = admin.client.delete(f"{BASE}/sources/{source_id}")
    assert delete_active.status_code == 409

    # 运行历史列表与详情
    runs_page = admin.client.get(f"{BASE}/runs", params={"source_id": source_id})
    assert runs_page.status_code == 200
    assert runs_page.json()["total"] == 1

    detail = admin.client.get(f"{BASE}/runs/{run['id']}")
    assert detail.status_code == 200
    assert detail.json()["id"] == run["id"]
    assert detail.json()["items"] == []
