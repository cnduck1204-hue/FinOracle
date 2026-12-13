"""TemporalPolicy 与 expiry_date 生效/失效双边界单元测试。"""

from datetime import date
from uuid import uuid4

from app.agent.citations import _version_statement, reference_from_version
from app.agent.context import ChatContext
from app.models.document import Document, DocumentVersion
from app.repositories.documents import DocumentVersionRepository
from app.schemas.search import SearchRequest
from app.services.temporal import TemporalPolicy
from tests.worker_support import run_with_database


def test_temporal_policy_modes_and_backward_compatibility():
    today = date(2026, 12, 6)

    p_current = TemporalPolicy.from_search_request(
        SearchRequest(query="资本充足率", temporal_mode="current"), as_of=today
    )
    assert p_current.mode == "current"
    assert p_current.include_repealed is False
    assert p_current.include_not_yet_effective is False
    assert p_current.effective_as_of == today

    p_upcoming = TemporalPolicy.from_search_request(
        SearchRequest(query="新规", temporal_mode="upcoming"), as_of=today
    )
    assert p_upcoming.mode == "upcoming"
    assert p_upcoming.explicit_validity_status == "not_yet_effective"
    assert p_upcoming.effective_as_of == today

    p_hist = TemporalPolicy.from_search_request(
        SearchRequest(query="旧规", temporal_mode="historical"), as_of=today
    )
    assert p_hist.mode == "historical"
    assert p_hist.include_repealed is True
    assert p_hist.include_not_yet_effective is False
    assert p_hist.effective_as_of == today

    p_all = TemporalPolicy.from_search_request(
        SearchRequest(query="沿革", temporal_mode="all"), as_of=today
    )
    assert p_all.mode == "all"
    assert p_all.include_repealed is True
    assert p_all.include_not_yet_effective is True
    assert p_all.effective_as_of is None

    # 兼容旧参数：默认 include_repealed=False, include_not_yet_effective=True
    p_legacy = TemporalPolicy.from_search_request(
        SearchRequest(query="默认检索"), as_of=today
    )
    assert p_legacy.mode == "current"
    assert p_legacy.effective_as_of == today


def test_published_ids_enforces_effective_and_expiry_dual_boundary(tmp_path):
    """验证 2026-12-06 口径下：A(已过期)被过滤、B(有效)保留、C(未生效)被过滤。"""

    async def scenario(env):
        doc_a, ver_a = uuid4(), uuid4()
        doc_b, ver_b = uuid4(), uuid4()
        doc_c, ver_c = uuid4(), uuid4()
        async with env.sessions() as session, session.begin():
            session.add_all(
                [
                    Document(id=doc_a, title="制度A_已过失效日"),
                    Document(id=doc_b, title="制度B_现行有效"),
                    Document(id=doc_c, title="制度C_尚未生效"),
                ]
            )
            await session.flush()
            session.add_all(
                [
                    DocumentVersion(
                        id=ver_a,
                        document_id=doc_a,
                        file_name="a.md",
                        file_type="md",
                        size_bytes=10,
                        sha256="a" * 64,
                        object_key="ka",
                        status="published",
                        # 即使管理员漏改 validity_status，expiry_date 硬边界也应拦截
                        validity_status="effective",
                        effective_date=date(2020, 1, 1),
                        expiry_date=date(2024, 1, 1),
                        parse_options={},
                    ),
                    DocumentVersion(
                        id=ver_b,
                        document_id=doc_b,
                        file_name="b.md",
                        file_type="md",
                        size_bytes=10,
                        sha256="b" * 64,
                        object_key="kb",
                        status="published",
                        validity_status="effective",
                        effective_date=date(2024, 1, 1),
                        expiry_date=None,
                        parse_options={},
                    ),
                    DocumentVersion(
                        id=ver_c,
                        document_id=doc_c,
                        file_name="c.md",
                        file_type="md",
                        size_bytes=10,
                        sha256="c" * 64,
                        object_key="kc",
                        status="published",
                        validity_status="effective",
                        effective_date=date(2027, 1, 1),
                        expiry_date=None,
                        parse_options={},
                    ),
                ]
            )

        as_of = date(2026, 12, 6)
        async with env.sessions() as session, session.begin():
            repo = DocumentVersionRepository(session)
            # current 口径：仅保留 B
            current_ids = await repo.published_ids(
                include_repealed=False,
                include_not_yet_effective=False,
                as_of=as_of,
            )
            assert set(current_ids) == {ver_b}

            # all 口径：A、B、C 全部可见
            all_ids = await repo.published_ids(
                include_repealed=True,
                include_not_yet_effective=True,
                as_of=None,
            )
            assert set(all_ids) == {ver_a, ver_b, ver_c}

            # 历史时间点 2022-06-01：A 尚未过期且已生效，B 尚未生效 -> 仅 A 有效
            hist_2022 = await repo.published_ids(
                include_repealed=False,
                include_not_yet_effective=False,
                as_of=date(2022, 6, 1),
            )
            assert set(hist_2022) == {ver_a}

    run_with_database(tmp_path, scenario)


def test_expired_version_emits_conflict_warning_and_statement():
    doc = Document(id=uuid4(), title="某暂行办法")
    ver = DocumentVersion(
        id=uuid4(),
        document_id=doc.id,
        file_name="x.md",
        file_type="md",
        size_bytes=10,
        sha256="x" * 64,
        object_key="kx",
        status="published",
        validity_status="effective",
        effective_date=date(2020, 1, 1),
        expiry_date=date(2024, 1, 1),
        parse_options={},
    )
    ref = reference_from_version(ver, doc)
    ctx = ChatContext(as_of=date(2026, 12, 6))
    ev = ctx.add_version_evidence(ref, requested_version_found=True)
    assert ev.get("date_status_conflict") is True
    assert "登记失效日期" in ev.get("validity_warning", "")

    stmt = _version_statement(ref, requested_version_found=True, as_of=date(2026, 12, 6))
    assert "登记失效日为 2024-01-01" in stmt
    assert "已届满" in stmt
