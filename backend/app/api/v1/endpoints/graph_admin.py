"""制度关系复核接口（管理员）：确认、驳回、改类型或目标、手工添加与删除。"""

from typing import Annotated

from fastapi import APIRouter, Body, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import require_admin
from app.db.session import get_db
from app.models.graph import RelationMethod, RelationType, ReviewStatus
from app.models.user import User
from app.schemas.graph_admin import (
    AdminRelation,
    AdminRelationPage,
    DuplicateGroups,
    GraphSummary,
    RelationBatchConfirm,
    RelationBatchConfirmResponse,
    RelationCreate,
    RelationReview,
)
from app.services import graph_admin

router = APIRouter(dependencies=[Depends(require_admin)])


@router.get("/summary", response_model=GraphSummary, summary="关系数量与待复核情况")
async def graph_summary(
    response: Response, session: Annotated[AsyncSession, Depends(get_db)]
) -> GraphSummary:
    response.headers["Cache-Control"] = "no-store"
    return await graph_admin.summary(session)


@router.get(
    "/duplicates",
    response_model=DuplicateGroups,
    summary="同名的已发布制度",
    description="规范化后名称相同的已发布制度，多半是同一份文件被导入了多次。"
    "它们会让引用方无法确定指的是哪一份，也会让检索结果重复；只列出，由管理员决定保留哪一份。",
)
async def graph_duplicates(
    response: Response, session: Annotated[AsyncSession, Depends(get_db)]
) -> DuplicateGroups:
    response.headers["Cache-Control"] = "no-store"
    return await graph_admin.duplicates(session)


@router.get(
    "/relations",
    response_model=AdminRelationPage,
    summary="分页查看全部关系",
    description="含未发布版本发出的关系。自动生成、置信度低的关系排在前面，便于优先复核。",
)
async def list_relations(
    response: Response,
    session: Annotated[AsyncSession, Depends(get_db)],
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    q: Annotated[str | None, Query(min_length=1, max_length=255)] = None,
    relation_type: RelationType | None = None,
    method: RelationMethod | None = None,
    review_status: ReviewStatus | None = None,
    max_confidence: Annotated[int | None, Query(ge=0, le=100)] = None,
    unresolved: Annotated[
        bool | None, Query(description="只看目标未解析的关系")
    ] = None,
) -> AdminRelationPage:
    response.headers["Cache-Control"] = "no-store"
    return await graph_admin.list_relations(
        session,
        page=page,
        page_size=page_size,
        q=q,
        relation_type=relation_type,
        method=method,
        review_status=review_status,
        max_confidence=max_confidence,
        unresolved=unresolved,
    )


@router.post(
    "/relations/confirm-all",
    response_model=RelationBatchConfirmResponse,
    summary="一键确认全部待复核关系",
    description="按筛选条件批量将待复核（auto）关系标记为已确认；已驳回的关系不会被覆盖。",
)
async def confirm_all_relations(
    response: Response,
    user: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, Depends(get_db)],
    payload: Annotated[RelationBatchConfirm | None, Body()] = None,
) -> RelationBatchConfirmResponse:
    response.headers["Cache-Control"] = "no-store"
    return await graph_admin.confirm_all_relations(
        payload or RelationBatchConfirm(), user, session
    )


@router.patch(
    "/relations/{relation_id}",
    response_model=AdminRelation,
    summary="确认、驳回或修正一条关系",
    description="驳回的关系对用户不可见，且不会被下一次重建重新识别；确认的关系同样在重建后保留。",
)
async def review_relation(
    relation_id: int,
    payload: RelationReview,
    response: Response,
    user: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, Depends(get_db)],
) -> AdminRelation:
    response.headers["Cache-Control"] = "no-store"
    return await graph_admin.review_relation(relation_id, payload, user, session)


@router.post(
    "/relations",
    response_model=AdminRelation,
    status_code=status.HTTP_201_CREATED,
    summary="手工添加一条关系",
)
async def create_relation(
    payload: RelationCreate,
    response: Response,
    user: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, Depends(get_db)],
) -> AdminRelation:
    response.headers["Cache-Control"] = "no-store"
    return await graph_admin.create_relation(payload, user, session)


@router.delete(
    "/relations/{relation_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="删除手工添加的关系",
)
async def delete_relation(
    relation_id: int, session: Annotated[AsyncSession, Depends(get_db)]
) -> Response:
    await graph_admin.delete_relation(relation_id, session)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
