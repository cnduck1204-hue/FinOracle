"""检索接口的请求与响应。"""

from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.schemas.ingestion import ValidityStatus

QueryText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)
]


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: QueryText = Field(description="检索问题或关键词")
    document_ids: list[UUID] | None = Field(
        default=None,
        max_length=200,
        description="只在这些制度的已发布版本中检索；不填则检索全部已发布制度",
    )
    top_k: int = Field(default=8, ge=1, le=20, description="返回的条文数")
    pipeline: str | None = Field(
        default=None, max_length=64, description="检索方案；不填使用默认方案"
    )
    include_repealed: bool = Field(
        default=False,
        description="是否包含已废止的制度条文；默认过滤已废止信息并优先返回现行有效条文",
    )
    include_not_yet_effective: bool = Field(
        default=True,
        description="是否包含尚未生效的新规条文；查询当前现行有效规定时设为 false 可显式过滤",
    )
    validity_status: ValidityStatus | None = Field(
        default=None,
        description="限定单一时效状态；填写时覆盖 include_repealed 与 include_not_yet_effective",
    )
    temporal_mode: Literal["current", "historical", "upcoming", "all"] | None = Field(
        default=None,
        description="统一时效策略模式；未指定时沿用 include_repealed / include_not_yet_effective",
    )
    as_of: date | None = Field(
        default=None,
        description="可选：指定时效核验基准日；省略时默认取 Asia/Shanghai 当前业务日",
    )
    rerank: bool | None = Field(
        default=None,
        description="是否启用条文级 Cross-Encoder 精排；不填时按检索方案或系统配置决定",
    )


class SearchDocument(BaseModel):
    id: UUID
    title: str
    issuer: str | None


class SearchVersion(BaseModel):
    id: UUID
    document_number: str | None
    version_note: str | None
    published_date: date | None
    effective_date: date | None
    expiry_date: date | None = None
    # 未核实时为 unknown，不能显示为现行有效
    validity_status: ValidityStatus
    source_url: str | None


SearchConfidenceLevel = Literal["high", "medium", "low"]


class SearchConfidence(BaseModel):
    score: int = Field(ge=0, le=100, description="单条查询匹配度；不是概率或法律效力")
    level: SearchConfidenceLevel = Field(description="匹配度分段：high / medium / low")
    reasons: list[str] = Field(default_factory=list, description="匹配原因与局限")


class SearchCoverage(BaseModel):
    as_of: date
    document_count: int = Field(ge=0)
    version_count: int = Field(ge=0)
    unique_hit_count: int = Field(
        ge=0, description="返回结果按版本、条号去重，无条号按片段去重"
    )
    gaps: list[str] = Field(
        default_factory=list, description="从返回材料可观察到的缺口；未列出不代表完整"
    )


class SearchResult(BaseModel):
    chunk_id: int
    # 保留原排序分（融合或精排后时效加权）；不可直接解释为匹配度
    score: float
    # 两路检索各自的名次与原始分数；未进入该路候选时为 null
    dense_rank: int | None
    dense_score: float | None
    keyword_rank: int | None
    keyword_score: float | None
    visual_rank: int | None = None
    visual_score: float | None = None
    graph_rank: int | None = None
    graph_score: float | None = None
    rerank_rank: int | None = None
    rerank_score: float | None = None
    rerank_score_domain: Literal["probability", "logit", "unknown"] = "unknown"
    retrieval_source: str | None = None
    relation_type: str | None = None
    seed_chunk_id: int | None = None
    document: SearchDocument
    version: SearchVersion
    ordinal: int
    chapter: str
    section: str
    article: str
    heading: str
    content: str
    # PDF 物理页序号；无分页格式为 null
    page_start: int | None
    page_end: int | None
    # 页面上的位置 [x0, y0, x1, y1]（PDF 点）；方案不提供时为 null
    bbox: list[float] | None = None
    # text / table / page；方案不提供时为 null
    modality: str | None = None
    # 结果是页面图片，用 GET /search/images/{chunk_id} 读取；此时 content 为空
    has_image: bool = False
    temporal_note: str | None = None
    # 沿用旧字段名，表达单条与本次查询的匹配程度
    confidence: SearchConfidence | None = None


class SearchResponse(BaseModel):
    query: str
    pipeline: str
    results: list[SearchResult]
    coverage: SearchCoverage | None = None
    # 仅供反序列化旧缓存，新响应不再给整次检索打分
    confidence: SearchConfidence | None = None
