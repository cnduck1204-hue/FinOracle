"""制度关系复核（管理员）的请求与响应结构。"""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.models.graph import RelationMethod, RelationType, ReviewStatus
from app.schemas.ingestion import UtcDateTime


class AdminRelationSource(BaseModel):
    document_id: UUID
    title: str
    version_id: UUID
    # 来源版本当前是否已发布；未发布的版本发出的关系用户看不到
    published: bool


class AdminRelation(BaseModel):
    id: int
    relation_type: RelationType
    method: str
    review_status: ReviewStatus
    confidence: int
    mentions: int
    article: str | None
    source: AdminRelationSource
    # 条文里写下的名称与文号，及解析到的库内制度
    target_title: str
    target_number: str | None
    target_document_id: UUID | None
    target_document_title: str | None
    target_published: bool
    excerpt: str
    chunk_id: int | None
    reviewed_at: UtcDateTime | None


class AdminRelationPage(BaseModel):
    items: list[AdminRelation]
    total: int
    page: int
    page_size: int


class RelationReview(BaseModel):
    """复核一条关系；至少提供一项。改动关系类型或目标时，未指定状态则视为确认。"""

    model_config = ConfigDict(extra="forbid")

    review_status: ReviewStatus | None = None
    relation_type: RelationType | None = None
    # 把关系改连到另一部库内制度（纠正解析错误）；传 null 表示解除连接
    target_document_id: UUID | None = None

    @model_validator(mode="after")
    def has_changes(self) -> "RelationReview":
        if not self.model_fields_set:
            raise ValueError("请提供复核状态、关系类型或目标制度")
        if self.relation_type is None and "relation_type" in self.model_fields_set:
            raise ValueError("关系类型不能为空")
        if self.review_status is None and "review_status" in self.model_fields_set:
            raise ValueError("复核状态不能为空")
        return self


class RelationCreate(BaseModel):
    """手工添加一条关系：来源制度须有已发布版本，目标须是库内制度。"""

    model_config = ConfigDict(extra="forbid")

    source_document_id: UUID
    target_document_id: UUID
    relation_type: RelationType


class GraphSummary(BaseModel):
    total: int
    by_review: dict[str, int] = Field(default_factory=dict)
    by_method: dict[str, int] = Field(default_factory=dict)
    by_type: dict[str, int] = Field(default_factory=dict)
    # 目标尚未解析到库内制度
    unresolved: int = 0
    # 自动生成、置信度低于 70、还没人复核的关系：建议优先看
    needs_attention: int = 0
    # 有几组同名的已发布制度（可能是同一份文件被导入了多次）
    duplicate_groups: int = 0


class DuplicateDocument(BaseModel):
    document_id: UUID
    title: str
    file_name: str
    chunk_count: int
    document_number: str | None
    published_at: UtcDateTime | None


class DuplicateGroup(BaseModel):
    # 规范化后相同的名称；组内每份文档登记的标题可能略有不同
    title: str
    documents: list[DuplicateDocument]


class DuplicateGroups(BaseModel):
    groups: list[DuplicateGroup]


class RelationBatchConfirm(BaseModel):
    """按筛选条件批量确认待复核（auto）关系；不传筛选条件时确认全部待复核关系。"""

    model_config = ConfigDict(extra="forbid")

    q: str | None = Field(default=None, max_length=255)
    relation_type: RelationType | None = None
    method: RelationMethod | None = None
    max_confidence: int | None = Field(default=None, ge=0, le=100)
    unresolved: bool | None = None


class RelationBatchConfirmResponse(BaseModel):
    confirmed_count: int


ReviewFilter = Literal["auto", "confirmed", "rejected"]
