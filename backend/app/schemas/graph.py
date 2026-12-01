"""制度关系图接口的响应结构。节点与边的形状可直接交给前端图组件。"""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.models.graph import RelationType
from app.schemas.ingestion import ValidityStatus
from app.schemas.search import SearchDocument, SearchVersion

# document：库内已发布的制度；external：条文引用了、但库内没有（或未发布）的制度
GraphNodeKind = Literal["document", "external"]


class GraphNode(BaseModel):
    # 制度节点为制度 ID；未收录节点为 "ext:" 加规范化标题
    id: str
    kind: GraphNodeKind
    title: str
    category: str | None = None
    issuer: str | None = None
    validity_status: ValidityStatus | None = None
    document_number: str | None = None
    # 图内相连的边数
    degree: int = 0
    # 请求所指定的制度（邻域的中心、问答引用的制度）
    focus: bool = False


class GraphEdge(BaseModel):
    id: int
    source: str
    target: str
    relation_type: RelationType
    confidence: int
    # 条文中提及的次数
    mentions: int
    article: str | None = None
    # rule 规则识别；semantic 语义相近（推断）；llm 模型复核；manual 管理员添加
    method: str = "rule"
    # 管理员已确认
    confirmed: bool = False


class GraphResponse(BaseModel):
    nodes: list[GraphNode]
    edges: list[GraphEdge]
    # 节点数超过上限时为真：返回的是最重要的一部分
    truncated: bool = False
    center: str | None = None


class ClauseLocation(BaseModel):
    """提及处所在的条文位置。"""

    article: str
    chapter: str
    heading: str


class EdgeOccurrence(BaseModel):
    # 提及所在切片；用引用接口可读取整条条文
    chunk_id: int | None
    relation_type: str
    # 这一处引用了对方的哪一条
    cited_article: str | None
    excerpt: str
    location: ClauseLocation | None


class GraphEdgeEvidence(BaseModel):
    id: int
    relation_type: RelationType
    method: str
    confirmed: bool = False
    confidence: int
    mentions: int
    article: str | None
    # 来源制度、版本与提及处的切片；chunk_id 可用引用接口读取原文
    document: SearchDocument
    version: SearchVersion
    chunk_id: int | None
    excerpt: str
    # 条文中写下的目标名称与文号，及解析到的库内制度（未收录时为空）
    target_title: str
    target_number: str | None
    target_document_id: UUID | None
    # 这条关系在条文里的全部提及，按条文顺序
    occurrences: list[EdgeOccurrence] = Field(default_factory=list)


class ClauseRelation(BaseModel):
    """一条条文里对另一部制度的提及。"""

    relation_id: int
    relation_type: str
    target_title: str
    # 对方是库内已发布制度时有值；否则对方显示为“未收录”
    target_document_id: UUID | None
    cited_article: str | None


class DocumentClauses(BaseModel):
    """一部制度各条文的关系：每个切片引用了谁，以及每一条被引用了几次。"""

    # 切片 ID（字符串）→ 该切片里的提及
    outgoing: dict[str, list[ClauseRelation]] = Field(default_factory=dict)
    # 被引用的条号（如“第四十六条”）→ 被其他制度引用的次数
    incoming: dict[str, int] = Field(default_factory=dict)


class IncomingCitation(BaseModel):
    relation_id: int
    relation_type: str
    source: SearchDocument
    chunk_id: int | None
    location: ClauseLocation | None
    cited_article: str | None
    excerpt: str


class IncomingCitations(BaseModel):
    items: list[IncomingCitation]
    total: int
