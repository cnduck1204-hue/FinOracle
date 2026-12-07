from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Query, Response, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import require_admin
from app.db.session import get_db
from app.models.user import User
from app.rag.indexing import VectorStore, get_vector_store
from app.rag.parsing.parameters import ParseOptionsInput
from app.rag.pipelines import PipelineRegistry, get_pipeline_registry
from app.schemas.ingestion import (
    BatchPublishResponse,
    ChunkPage,
    ChunkResponse,
    ChunkUpdate,
    JobResponse,
    VersionResponse,
    VersionUpdate,
)
from app.schemas.pipeline import VersionPipelineResponse
from app.services import (
    document_imports,
    document_library,
    document_publishing,
    pipelines,
)
from app.storage import ObjectStorage, get_storage

router = APIRouter(dependencies=[Depends(require_admin)])


@router.post(
    "/publish-all",
    response_model=BatchPublishResponse,
    summary="一键发布全部待发布版本",
    description="发布当前全部处于待发布（ready）且无进行中任务的版本；同一制度有多个待发布版本时仅发布最新一个。",
)
async def publish_all_versions(
    response: Response,
    user: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, Depends(get_db)],
    store: Annotated[VectorStore, Depends(get_vector_store)],
) -> BatchPublishResponse:
    response.headers["Cache-Control"] = "no-store"
    return await document_publishing.publish_all_ready(user, session, store)


@router.get("/{version_id}", response_model=VersionResponse, summary="版本详情")
async def read_version(
    version_id: UUID,
    response: Response,
    session: Annotated[AsyncSession, Depends(get_db)],
) -> VersionResponse:
    response.headers["Cache-Control"] = "no-store"
    return await document_library.get_version(version_id, session)


@router.patch(
    "/{version_id}",
    response_model=VersionResponse,
    summary="修改版本登记信息",
    description="只修改文号、日期、时效与来源等信息，不影响切片；可为空的字段传 null 清除。",
)
async def update_version(
    version_id: UUID,
    payload: VersionUpdate,
    response: Response,
    session: Annotated[AsyncSession, Depends(get_db)],
) -> VersionResponse:
    response.headers["Cache-Control"] = "no-store"
    return await document_library.update_version(version_id, payload, session)


@router.get(
    "/{version_id}/chunks", response_model=ChunkPage, summary="版本切片（按顺序分页）"
)
async def list_chunks(
    version_id: UUID,
    response: Response,
    session: Annotated[AsyncSession, Depends(get_db)],
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> ChunkPage:
    response.headers["Cache-Control"] = "no-store"
    return await document_library.list_chunks(
        version_id, session, page=page, page_size=page_size
    )


@router.patch(
    "/{version_id}/chunks/{chunk_id}",
    response_model=ChunkResponse,
    summary="修订单个切片",
    description="支持在待批准或待发布状态下修改切片正文及条号；待发布版本修改后会回退到待批准，需重新向量化。",
)
async def update_chunk(
    version_id: UUID,
    chunk_id: int,
    payload: ChunkUpdate,
    response: Response,
    session: Annotated[AsyncSession, Depends(get_db)],
) -> ChunkResponse:
    response.headers["Cache-Control"] = "no-store"
    return await document_imports.update_chunk(version_id, chunk_id, payload, session)


@router.get(
    "/{version_id}/file",
    response_class=StreamingResponse,
    summary="读取原件或可预览的 PDF",
    description=(
        "variant=original 返回上传的原件；variant=pdf 返回 PDF（原件即 PDF，"
        "或 .doc 等转换后的 PDF），切片页码以它为准。PDF 与常见图片在浏览器中直接显示，"
        "其他格式以附件下载。"
    ),
)
async def read_file(
    version_id: UUID,
    session: Annotated[AsyncSession, Depends(get_db)],
    storage: Annotated[ObjectStorage, Depends(get_storage)],
    variant: Literal["original", "pdf"] = "original",
) -> StreamingResponse:
    download = await document_library.open_version_file(
        version_id, variant, session, storage
    )
    return StreamingResponse(
        download.chunks,
        # 直接写 Content-Type：Starlette 会给 text/* 补 charset=utf-8，而文本原件可能是 GB18030
        headers={
            "Content-Type": download.media_type,
            "Content-Length": str(download.size),
            "Content-Disposition": download.disposition,
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post(
    "/{version_id}/reparse",
    response_model=JobResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="重新解析版本",
    description="可选提交新的解析参数，不提交则沿用原参数；完成后替换原有切片。",
)
async def reparse_version(
    version_id: UUID,
    response: Response,
    user: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, Depends(get_db)],
    options: Annotated[ParseOptionsInput | None, Body()] = None,
) -> JobResponse:
    response.headers["Cache-Control"] = "no-store"
    return await document_imports.reparse_version(version_id, options, user, session)


@router.post(
    "/{version_id}/approve",
    response_model=JobResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="批准向量化",
    description=(
        "为已解析或已下架的版本创建索引任务，完成后版本进入 ready。默认配置下完整解析的版本"
        "会自动批准，需要人工批准的是含待 OCR 图片的版本和下架后要重新上线的版本。"
    ),
)
async def approve_version(
    version_id: UUID,
    response: Response,
    user: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, Depends(get_db)],
) -> JobResponse:
    response.headers["Cache-Control"] = "no-store"
    return await document_imports.approve_version(version_id, user, session)


@router.post(
    "/{version_id}/publish",
    response_model=VersionResponse,
    summary="发布版本",
    description="发布 ready 状态的版本；同一制度原来的发布版本自动归档，不再进入检索。",
)
async def publish_version(
    version_id: UUID,
    response: Response,
    user: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, Depends(get_db)],
    store: Annotated[VectorStore, Depends(get_vector_store)],
) -> VersionResponse:
    response.headers["Cache-Control"] = "no-store"
    return await document_publishing.publish_version(version_id, user, session, store)


@router.post(
    "/{version_id}/withdraw",
    response_model=VersionResponse,
    summary="下架版本",
    description="已发布版本改为归档，不再进入检索；切片与原件保留，可再次批准并发布。",
)
async def withdraw_version(
    version_id: UUID,
    response: Response,
    session: Annotated[AsyncSession, Depends(get_db)],
    store: Annotated[VectorStore, Depends(get_vector_store)],
) -> VersionResponse:
    response.headers["Cache-Control"] = "no-store"
    return await document_publishing.withdraw_version(version_id, session, store)


@router.get(
    "/{version_id}/pipelines",
    response_model=list[VersionPipelineResponse],
    summary="版本在各检索方案下的索引状态",
)
async def list_version_pipelines(
    version_id: UUID,
    response: Response,
    session: Annotated[AsyncSession, Depends(get_db)],
    registry: Annotated[PipelineRegistry, Depends(get_pipeline_registry)],
) -> list[VersionPipelineResponse]:
    response.headers["Cache-Control"] = "no-store"
    return await pipelines.list_for_version(version_id, session, registry)


@router.post(
    "/{version_id}/pipelines/{name}",
    response_model=JobResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="为版本建立指定方案的索引",
    description="默认方案随版本入库；其他方案在版本向量化完成后按需建立，可重复调用以重建。",
)
async def build_version_pipeline(
    version_id: UUID,
    name: str,
    response: Response,
    user: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, Depends(get_db)],
    registry: Annotated[PipelineRegistry, Depends(get_pipeline_registry)],
) -> JobResponse:
    response.headers["Cache-Control"] = "no-store"
    return await pipelines.build_index(version_id, name, user, session, registry)


@router.delete(
    "/{version_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="删除未发布的版本",
)
async def delete_version(
    version_id: UUID,
    session: Annotated[AsyncSession, Depends(get_db)],
    storage: Annotated[ObjectStorage, Depends(get_storage)],
    store: Annotated[VectorStore, Depends(get_vector_store)],
    registry: Annotated[PipelineRegistry, Depends(get_pipeline_registry)],
) -> Response:
    await document_imports.delete_version(version_id, session, storage, store, registry)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
