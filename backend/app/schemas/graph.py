"""制度关系图接口的响应结构。节点与边的形状可直接交给前端图组件。"""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel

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
