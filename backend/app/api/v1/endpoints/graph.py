"""面向登录用户的制度关系图接口。可见范围与制度库一致：只含已发布制度。"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import require_current_user
from app.db.session import get_db
from app.models.graph import RelationType
from app.schemas.graph import (
    DocumentClauses,
    GraphEdgeEvidence,
    GraphResponse,
    IncomingCitations,
)
from app.schemas.ingestion import ValidityStatus
from app.services import knowledge_graph

router = APIRouter(dependencies=[Depends(require_current_user)])

RelationTypes = Annotated[
    list[RelationType] | None,
    Query(description="只返回这些关系类型；省略时返回全部"),
]
NodeLimit = Annotated[int, Query(ge=10, le=300, description="节点数上限")]


@router.get(
    "/overview",
    response_model=GraphResponse,
    summary="按制度库筛选条件查看制度之间的关系",
)
async def graph_overview(
    response: Response,
    session: Annotated[AsyncSession, Depends(get_db)],
    q: Annotated[str | None, Query(min_length=1, max_length=255)] = None,
    category: Annotated[str | None, Query(min_length=1, max_length=64)] = None,
    tag: Annotated[str | None, Query(min_length=1, max_length=32)] = None,
    validity_status: ValidityStatus | None = None,
    include_repealed: bool = True,
    external: Annotated[
        bool, Query(description="是否包含条文引用但库内没有的制度")
    ] = True,
    types: RelationTypes = None,
    limit: NodeLimit = 120,
) -> GraphResponse:
    response.headers["Cache-Control"] = "no-store"
    return await knowledge_graph.overview(
        session,
        q=q,
        category=category,
        tag=tag,
        validity_status=validity_status,
        include_repealed=include_repealed,
        include_external=external,
        types=types,
        limit=limit,
    )


@router.get(
    "/subgraph",
    response_model=GraphResponse,
    summary="一组制度及其直接相连的制度",
)
async def graph_subgraph(
    response: Response,
    session: Annotated[AsyncSession, Depends(get_db)],
    document_ids: Annotated[list[UUID], Query(min_length=1, max_length=50)],
    types: RelationTypes = None,
    limit: NodeLimit = 80,
) -> GraphResponse:
    response.headers["Cache-Control"] = "no-store"
    return await knowledge_graph.subgraph(
        list(dict.fromkeys(document_ids)), session, types=types, limit=limit
    )


@router.get(
    "/documents/{document_id}",
    response_model=GraphResponse,
    summary="以某部制度为中心的关系邻域",
)
async def graph_document(
    document_id: UUID,
    response: Response,
    session: Annotated[AsyncSession, Depends(get_db)],
    depth: Annotated[int, Query(ge=1, le=knowledge_graph.MAX_DEPTH)] = 1,
    types: RelationTypes = None,
    limit: NodeLimit = 80,
) -> GraphResponse:
    response.headers["Cache-Control"] = "no-store"
    return await knowledge_graph.document_neighborhood(
        document_id, session, depth=depth, types=types, limit=limit
    )


@router.get(
    "/documents/{document_id}/clauses",
    response_model=DocumentClauses,
    summary="一部制度各条文的关系",
    description="每个切片里引用了哪些制度，以及每一条被其他制度引用的次数。",
)
async def graph_clauses(
    document_id: UUID,
    response: Response,
    session: Annotated[AsyncSession, Depends(get_db)],
) -> DocumentClauses:
    response.headers["Cache-Control"] = "no-store"
    return await knowledge_graph.document_clauses(document_id, session)


@router.get(
    "/documents/{document_id}/citations",
    response_model=IncomingCitations,
    summary="其他制度的哪些条文引用了这部制度的某一条",
)
async def graph_citations(
    document_id: UUID,
    response: Response,
    session: Annotated[AsyncSession, Depends(get_db)],
    article: Annotated[
        str, Query(min_length=1, max_length=64, description="如“第四十六条”")
    ],
) -> IncomingCitations:
    response.headers["Cache-Control"] = "no-store"
    return await knowledge_graph.article_citations(document_id, article, session)


@router.get(
    "/edges/{edge_id}",
    response_model=GraphEdgeEvidence,
    summary="查看一条关系的原文依据",
)
async def graph_edge(
    edge_id: int,
    response: Response,
    session: Annotated[AsyncSession, Depends(get_db)],
) -> GraphEdgeEvidence:
    response.headers["Cache-Control"] = "no-store"
    return await knowledge_graph.edge_evidence(edge_id, session)
