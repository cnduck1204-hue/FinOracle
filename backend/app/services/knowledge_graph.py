"""制度关系图的查询：某制度的邻域、一组制度的子图、按文库筛选的总览，以及关系的原文依据。

可见性与文库一致：节点是有已发布版本的制度，边只采用来源为已发布版本的关系。目标不在库内或
未发布时显示为“未收录”节点，只暴露条文里本来就写着的名称。

邻域在应用层逐层扩展（至多两层）而不用递归 SQL，既能在 SQLite 上测试，也便于按重要性截断。
"""

import re
from collections import Counter
from collections.abc import Collection
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.document import Document, DocumentVersion
from app.models.graph import DocumentRelation
from app.rag.parsing.text_utils import compact
from app.repositories.documents import DocumentVersionRepository
from app.repositories.graph import GraphRepository
from app.schemas.graph import (
    ClauseLocation,
    ClauseRelation,
    DocumentClauses,
    EdgeOccurrence,
    GraphEdge,
    GraphEdgeEvidence,
    GraphNode,
    GraphResponse,
    IncomingCitation,
    IncomingCitations,
)
from app.schemas.ingestion import ValidityStatus
from app.schemas.search import SearchDocument, SearchVersion
from app.services.document_errors import document_not_found, relation_not_found
from app.services.document_library import filter_library_rows

MAX_DEPTH = 2
DEFAULT_LIMIT = 80
# 关系越“硬”越优先保留：废止与修订直接影响制度是否有效
_PRIORITY = {"repeals": 0, "amends": 1, "based_on": 2, "cites": 3, "related": 4}

Published = dict[UUID, tuple[Document, DocumentVersion]]


def ghost_id(key: str) -> str:
    return f"ext:{key}"


def _endpoints(relation: DocumentRelation, published: Published) -> tuple[str, str]:
    """(来源节点 ID, 目标节点 ID)；目标未发布或不在库内时是“未收录”节点。"""
    source = str(relation.source_document_id)
    target = relation.target_document_id
    if target is not None and target in published:
        return source, str(target)
    return source, ghost_id(relation.target_key)


def _hidden_semantic(relation: DocumentRelation, target_id: str) -> bool:
    """“未收录”只用于条文里写着的制度；语义相近的对方没发布时，这条边不显示。"""
    return relation.relation_type == "related" and target_id.startswith("ext:")


async def _load_endpoints(
    repository: GraphRepository,
    published: Published,
    relations: list[DocumentRelation],
) -> None:
    """把关系两端的制度读入缓存，端点类型的判断依赖它。"""
    wanted = {relation.source_document_id for relation in relations} | {
        relation.target_document_id
        for relation in relations
        if relation.target_document_id is not None
    }
    published.update(await repository.published_documents(wanted - published.keys()))


class _Graph:
    """累积节点与边；节点数达到上限后不再接纳新节点，只接纳两端已在图内的边。"""

    def __init__(self, limit: int, focus: Collection[UUID] = ()) -> None:
        self.limit = limit
        self.focus = {str(item) for item in focus}
        self.nodes: dict[str, GraphNode] = {}
        self.edges: dict[int, GraphEdge] = {}
        self.truncated = False
        self._ghost_titles: dict[str, Counter[str]] = {}

    def add_document(self, document: Document, version: DocumentVersion) -> bool:
        node_id = str(document.id)
        if node_id in self.nodes:
            return True
        if len(self.nodes) >= self.limit:
            self.truncated = True
            return False
        self.nodes[node_id] = GraphNode(
            id=node_id,
            kind="document",
            title=document.title,
            category=document.category,
            issuer=document.issuer,
            validity_status=version.validity_status,
            document_number=version.document_number,
            focus=node_id in self.focus,
        )
        return True

    def add_relation(
        self,
        relation: DocumentRelation,
        published: Published,
        *,
        internal_only: bool = False,
    ) -> bool:
        source_id, target_id = _endpoints(relation, published)
        if relation.id in self.edges:
            return True
        if _hidden_semantic(relation, target_id):
            return False
        missing = [node for node in (source_id, target_id) if node not in self.nodes]
        if missing and internal_only:
            return False
        if len(self.nodes) + len(missing) > self.limit:
            self.truncated = True
            return False
        for node_id in missing:
            if node_id.startswith("ext:"):
                self._ghost_titles.setdefault(node_id, Counter())
                self.nodes[node_id] = GraphNode(
                    id=node_id, kind="external", title=relation.target_title
                )
            else:
                document, version = published[UUID(node_id)]
                self.add_document(document, version)
        if target_id.startswith("ext:"):
            self._ghost_titles[target_id][relation.target_title] += 1
        self.edges[relation.id] = GraphEdge(
            id=relation.id,
            source=source_id,
            target=target_id,
            relation_type=relation.relation_type,
            confidence=relation.confidence,
            mentions=relation.mentions,
            article=relation.article,
            method=relation.method,
            confirmed=relation.review_status == "confirmed",
        )
        return True

    def response(self, center: str | None = None) -> GraphResponse:
        degree: Counter[str] = Counter()
        for edge in self.edges.values():
            degree[edge.source] += 1
            degree[edge.target] += 1
        for node_id, titles in self._ghost_titles.items():
            # 同一制度的不同写法取最常见的一种作为显示名
            self.nodes[node_id].title = titles.most_common(1)[0][0]
        nodes = [
            node.model_copy(update={"degree": degree[node.id]})
            for node in self.nodes.values()
        ]
        return GraphResponse(
            nodes=nodes,
            edges=sorted(self.edges.values(), key=lambda edge: edge.id),
            truncated=self.truncated,
            center=center,
        )


def _priority(relation: DocumentRelation, focus: set[UUID]):
    touches_focus = (
        relation.source_document_id in focus or relation.target_document_id in focus
    )
    return (
        0 if touches_focus else 1,
        _PRIORITY.get(relation.relation_type, 9),
        -relation.confidence,
        relation.id,
    )


async def _expand(
    graph: _Graph,
    repository: GraphRepository,
    centers: Collection[UUID],
    *,
    depth: int,
    types: Collection[str] | None,
) -> None:
    """从中心制度向外扩展 depth 层，再补上图内节点之间的其余关系。"""
    published = await repository.published_documents(centers)
    focus = {center for center in centers if center in published}
    for center in focus:
        graph.add_document(*published[center])

    seen_documents = set(focus)
    seen_ghosts: set[str] = set()
    frontier_documents = set(focus)
    frontier_ghosts: set[str] = set()
    for _ in range(depth):
        relations = await repository.visible_touching(
            frontier_documents, frontier_ghosts, types
        )
        if not relations:
            break
        await _load_endpoints(repository, published, relations)
        next_documents: set[UUID] = set()
        next_ghosts: set[str] = set()
        for relation in sorted(relations, key=lambda item: _priority(item, focus)):
            if not graph.add_relation(relation, published):
                continue
            _, target_id = _endpoints(relation, published)
            if relation.source_document_id not in seen_documents:
                next_documents.add(relation.source_document_id)
            if target_id.startswith("ext:"):
                if relation.target_key not in seen_ghosts:
                    next_ghosts.add(relation.target_key)
            elif UUID(target_id) not in seen_documents:
                next_documents.add(UUID(target_id))
        seen_documents |= next_documents
        seen_ghosts |= next_ghosts
        frontier_documents, frontier_ghosts = next_documents, next_ghosts
        if not frontier_documents and not frontier_ghosts:
            break

    # 补上已入图节点之间、因扩展顺序而尚未收录的关系
    included = {UUID(node) for node in graph.nodes if not node.startswith("ext:")}
    ghost_keys = {node[4:] for node in graph.nodes if node.startswith("ext:")}
    remaining = await repository.visible_touching(included, ghost_keys, types)
    await _load_endpoints(repository, published, remaining)
    for relation in remaining:
        graph.add_relation(relation, published, internal_only=True)


async def document_neighborhood(
    document_id: UUID,
    session: AsyncSession,
    *,
    depth: int = 1,
    types: Collection[str] | None = None,
    limit: int = DEFAULT_LIMIT,
) -> GraphResponse:
    async with session.begin():
        repository = GraphRepository(session)
        if document_id not in await repository.published_documents([document_id]):
            raise document_not_found()
        graph = _Graph(limit, [document_id])
        await _expand(
            graph, repository, [document_id], depth=min(depth, MAX_DEPTH), types=types
        )
        return graph.response(center=str(document_id))


async def subgraph(
    document_ids: Collection[UUID],
    session: AsyncSession,
    *,
    types: Collection[str] | None = None,
    limit: int = DEFAULT_LIMIT,
) -> GraphResponse:
    """一组制度及其一跳邻居，供问答把引用的制度放进关系图。未发布的制度被忽略。"""
    async with session.begin():
        graph = _Graph(limit, document_ids)
        await _expand(
            graph, GraphRepository(session), list(document_ids), depth=1, types=types
        )
        return graph.response()


async def overview(
    session: AsyncSession,
    *,
    q: str | None = None,
    category: str | None = None,
    tag: str | None = None,
    validity_status: ValidityStatus | None = None,
    include_repealed: bool = True,
    include_external: bool = True,
    types: Collection[str] | None = None,
    limit: int = 120,
) -> GraphResponse:
    """符合文库筛选条件的制度之间的关系；节点过多时保留连接最多的。"""
    async with session.begin():
        rows = await DocumentVersionRepository(session).list_published_with_documents()
        all_published = {document.id for document, _ in rows}
        selected = filter_library_rows(
            rows,
            q=q,
            category=category,
            tag=tag,
            validity_status=validity_status,
            include_repealed=include_repealed,
        )
        published: Published = {
            document.id: (document, version) for document, version in selected
        }
        relations = await GraphRepository(session).visible_from(published.keys(), types)

    degree: Counter[str] = Counter()
    candidates: list[DocumentRelation] = []
    for relation in relations:
        target = relation.target_document_id
        if target is not None and target in all_published and target not in published:
            continue  # 目标是库内制度，但被筛选条件排除在外
        if (target is None or target not in all_published) and not include_external:
            continue
        source_id, target_id = _endpoints(relation, published)
        if _hidden_semantic(relation, target_id):
            continue
        degree[source_id] += 1
        degree[target_id] += 1
        candidates.append(relation)

    ranked = sorted(degree, key=lambda node: (-degree[node], node))
    keep = set(ranked[:limit])
    graph = _Graph(limit=max(limit, 1))
    graph.truncated = len(ranked) > limit
    for relation in candidates:
        source_id, target_id = _endpoints(relation, published)
        if source_id in keep and target_id in keep:
            graph.add_relation(relation, published)
    return graph.response()


async def edge_evidence(relation_id: int, session: AsyncSession) -> GraphEdgeEvidence:
    async with session.begin():
        repository = GraphRepository(session)
        row = await repository.visible_relation(relation_id)
        if row is None:
            raise relation_not_found()
        relation, document, version = row
        return GraphEdgeEvidence(
            id=relation.id,
            relation_type=relation.relation_type,
            method=relation.method,
            confirmed=relation.review_status == "confirmed",
            confidence=relation.confidence,
            mentions=relation.mentions,
            article=relation.article,
            document=SearchDocument(
                id=document.id, title=document.title, issuer=document.issuer
            ),
            version=SearchVersion(
                id=version.id,
                document_number=version.document_number,
                version_note=version.version_note,
                published_date=version.published_date,
                effective_date=version.effective_date,
                validity_status=version.validity_status,
                source_url=version.source_url,
            ),
            chunk_id=relation.evidence_chunk_id,
            excerpt=relation.excerpt,
            target_title=relation.target_title,
            target_number=relation.target_number,
            target_document_id=relation.target_document_id,
            occurrences=[
                EdgeOccurrence(
                    chunk_id=chunk.id if chunk is not None else None,
                    relation_type=mention.relation_type,
                    cited_article=mention.cited_article,
                    excerpt=mention.excerpt,
                    location=_location(chunk),
                )
                for mention, chunk in await repository.mentions_of(relation.id)
            ],
        )


_ARTICLE_HEAD = re.compile(r"^第[^条]+条")
MAX_INCOMING = 50


def _article_head(article: str | None) -> str | None:
    """“第四十六条第二款”归到“第四十六条”：被引用次数按条统计。"""
    if not article:
        return None
    match = _ARTICLE_HEAD.match(compact(article))
    return match[0] if match else None


def _location(chunk) -> ClauseLocation | None:
    if chunk is None:
        return None
    return ClauseLocation(
        article=chunk.article, chapter=chunk.chapter, heading=chunk.heading
    )


async def _published_version(
    repository: GraphRepository, document_id: UUID
) -> DocumentVersion:
    published = await repository.published_documents([document_id])
    if document_id not in published:
        raise document_not_found()
    return published[document_id][1]


async def document_clauses(document_id: UUID, session: AsyncSession) -> DocumentClauses:
    """一部制度各条文的关系：每个切片里引用了哪些制度，以及每一条被引用的次数。"""
    async with session.begin():
        repository = GraphRepository(session)
        version = await _published_version(repository, document_id)
        rows = await repository.outgoing_mentions(version.id)
        published = await repository.published_documents(
            {
                relation.target_document_id
                for _, relation in rows
                if relation.target_document_id is not None
            }
        )
        outgoing: dict[str, list[ClauseRelation]] = {}
        seen: set[tuple[int, int, str | None]] = set()
        for mention, relation in rows:
            key = (mention.chunk_id, relation.id, mention.cited_article)
            if key in seen:
                continue
            seen.add(key)
            target = published.get(relation.target_document_id)
            outgoing.setdefault(str(mention.chunk_id), []).append(
                ClauseRelation(
                    relation_id=relation.id,
                    relation_type=mention.relation_type,
                    target_title=target[0].title if target else relation.target_title,
                    target_document_id=target[0].id if target else None,
                    cited_article=mention.cited_article,
                )
            )
        incoming = Counter(
            head
            for mention, *_ in await repository.incoming_mentions(document_id)
            if (head := _article_head(mention.cited_article))
        )
        return DocumentClauses(outgoing=outgoing, incoming=dict(incoming))


async def article_citations(
    document_id: UUID, article: str, session: AsyncSession
) -> IncomingCitations:
    """其他制度的哪些条文引用了这部制度的这一条。"""
    wanted = _article_head(article)
    async with session.begin():
        repository = GraphRepository(session)
        await _published_version(repository, document_id)
        items = [
            IncomingCitation(
                relation_id=relation.id,
                relation_type=mention.relation_type,
                source=SearchDocument(
                    id=source.id, title=source.title, issuer=source.issuer
                ),
                chunk_id=chunk.id if chunk is not None else None,
                location=_location(chunk),
                cited_article=mention.cited_article,
                excerpt=mention.excerpt,
            )
            for mention, relation, source, chunk in await repository.incoming_mentions(
                document_id
            )
            if wanted and _article_head(mention.cited_article) == wanted
        ]
        return IncomingCitations(items=items[:MAX_INCOMING], total=len(items))
