"""增量采集管理端接口：数据源配置、手动触发同步与运行历史明细。"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import require_admin
from app.db.session import get_db
from app.models.crawler import CrawlRunStatus
from app.models.user import User
from app.schemas.crawler import (
    CrawlRunDetailResponse,
    CrawlRunPage,
    CrawlRunResponse,
    CrawlSourceCreate,
    CrawlSourceResponse,
    CrawlSourceUpdate,
)
from app.services import crawler_admin

router = APIRouter(dependencies=[Depends(require_admin)])


@router.get(
    "/sources",
    response_model=list[CrawlSourceResponse],
    summary="采集源列表",
)
async def list_sources(
    response: Response,
    session: Annotated[AsyncSession, Depends(get_db)],
) -> list[CrawlSourceResponse]:
    response.headers["Cache-Control"] = "no-store"
    return await crawler_admin.list_sources(session)


@router.post(
    "/sources",
    response_model=CrawlSourceResponse,
    status_code=status.HTTP_201_CREATED,
    summary="新建采集源",
)
async def create_source(
    payload: CrawlSourceCreate,
    response: Response,
    user: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, Depends(get_db)],
) -> CrawlSourceResponse:
    response.headers["Cache-Control"] = "no-store"
    return await crawler_admin.create_source(payload, user, session)


@router.patch(
    "/sources/{source_id}",
    response_model=CrawlSourceResponse,
    summary="编辑采集源配置或启停",
)
async def update_source(
    source_id: UUID,
    payload: CrawlSourceUpdate,
    response: Response,
    session: Annotated[AsyncSession, Depends(get_db)],
) -> CrawlSourceResponse:
    response.headers["Cache-Control"] = "no-store"
    return await crawler_admin.update_source(source_id, payload, session)


@router.delete(
    "/sources/{source_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="删除采集源（保留已入库制度）",
)
async def delete_source(
    source_id: UUID,
    session: Annotated[AsyncSession, Depends(get_db)],
) -> Response:
    await crawler_admin.delete_source(source_id, session)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/sources/{source_id}/run",
    response_model=CrawlRunResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="手动触发一次增量同步",
)
async def trigger_source_run(
    source_id: UUID,
    response: Response,
    user: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, Depends(get_db)],
) -> CrawlRunResponse:
    response.headers["Cache-Control"] = "no-store"
    return await crawler_admin.trigger_source_run(source_id, user, session)


@router.get(
    "/runs",
    response_model=CrawlRunPage,
    summary="分页查询同步运行历史",
)
async def list_runs(
    response: Response,
    session: Annotated[AsyncSession, Depends(get_db)],
    source_id: UUID | None = None,
    run_status: Annotated[CrawlRunStatus | None, Query(alias="status")] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> CrawlRunPage:
    response.headers["Cache-Control"] = "no-store"
    return await crawler_admin.list_runs(
        source_id=source_id,
        status=run_status,
        page=page,
        page_size=page_size,
        session=session,
    )


@router.get(
    "/runs/{run_id}",
    response_model=CrawlRunDetailResponse,
    summary="查询单次同步详情及明细条目",
)
async def get_run_detail(
    run_id: UUID,
    response: Response,
    session: Annotated[AsyncSession, Depends(get_db)],
    items_limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> CrawlRunDetailResponse:
    response.headers["Cache-Control"] = "no-store"
    return await crawler_admin.get_run_detail(
        run_id, session, items_limit=items_limit
    )
