import type { ChatCitation, ValidityStatus } from './types'

// 关系方向为 source → target：“A 废止 B”表示 A 的条文废止了 B。
export type RelationType = 'cites' | 'based_on' | 'amends' | 'repeals' | 'related'

// 由强到弱：废止与修订直接影响制度是否有效。
export const RELATION_TYPES: readonly RelationType[] = [
  'repeals',
  'amends',
  'based_on',
  'cites',
  'related',
]

export const RELATION_LABELS: Record<RelationType, string> = {
  repeals: '废止',
  amends: '修订',
  based_on: '依据',
  cites: '引用',
  related: '相关',
}

export const RELATION_HINTS: Record<RelationType, string> = {
  repeals: '条文写明废止对方',
  amends: '条文修订了对方',
  based_on: '依据对方制定',
  cites: '条文引用了对方',
  related: '内容相近（推断）',
}

// auto 自动生成、未经复核；confirmed 管理员确认；rejected 管理员驳回（用户不可见）
export type ReviewStatus = 'auto' | 'confirmed' | 'rejected'

export const REVIEW_LABELS: Record<ReviewStatus, string> = {
  auto: '待复核',
  confirmed: '已确认',
  rejected: '已驳回',
}

export const METHOD_LABELS: Record<GraphEdge['method'], string> = {
  rule: '规则识别',
  semantic: '语义相近',
  llm: '模型复核',
  manual: '手工添加',
}

export type GraphNodeKind = 'document' | 'external'

export interface GraphNode {
  // 制度节点为制度 ID；未收录的制度为 "ext:" 加规范化标题
  id: string
  kind: GraphNodeKind
  title: string
  category: string | null
  issuer: string | null
  validity_status: ValidityStatus | null
  document_number: string | null
  degree: number
  focus: boolean
}

export interface GraphEdge {
  id: number
  source: string
  target: string
  relation_type: RelationType
  confidence: number
  mentions: number
  article: string | null
  // rule 规则识别；semantic 语义相近（推断）；llm 模型复核；manual 管理员添加
  method: 'rule' | 'semantic' | 'llm' | 'manual'
  // 管理员已确认
  confirmed: boolean
}

export interface GraphResponse {
  nodes: GraphNode[]
  edges: GraphEdge[]
  truncated: boolean
  center: string | null
}

export interface GraphEdgeEvidence {
  id: number
  relation_type: RelationType
  method: GraphEdge['method']
  confirmed: boolean
  confidence: number
  mentions: number
  article: string | null
  document: { id: string; title: string; issuer: string | null }
  version: {
    id: string
    document_number: string | null
    version_note: string | null
    validity_status: ValidityStatus
    source_url: string | null
  }
  chunk_id: number | null
  excerpt: string
  target_title: string
  target_number: string | null
  target_document_id: string | null
  // 这条关系在条文里的全部提及，按条文顺序
  occurrences: EdgeOccurrence[]
}

export interface ClauseLocation {
  article: string
  chapter: string
  heading: string
}

export interface EdgeOccurrence {
  chunk_id: number | null
  relation_type: RelationType
  // 这一处引用了对方的哪一条
  cited_article: string | null
  excerpt: string
  location: ClauseLocation | null
}

export interface ClauseRelation {
  relation_id: number
  relation_type: RelationType
  target_title: string
  // 对方是库内已发布制度时有值
  target_document_id: string | null
  cited_article: string | null
}

export interface DocumentClauses {
  // 切片 ID → 该切片里的提及
  outgoing: Record<string, ClauseRelation[]>
  // 被引用的条号（如“第四十六条”）→ 被其他制度引用的次数
  incoming: Record<string, number>
}

export interface IncomingCitation {
  relation_id: number
  relation_type: RelationType
  source: { id: string; title: string; issuer: string | null }
  chunk_id: number | null
  location: ClauseLocation | null
  cited_article: string | null
  excerpt: string
}

export interface IncomingCitations {
  items: IncomingCitation[]
  total: number
}

/** “第四十六条第二款”归到“第四十六条”：被引用次数按条统计。 */
export function articleHead(article: string | null | undefined): string | null {
  return article?.replace(/\s+/g, '').match(/^第[^条]+条/)?.[0] ?? null
}

export interface GraphOverviewQuery {
  q?: string
  category?: string
  tag?: string
  validity_status?: ValidityStatus
  include_repealed?: boolean
  external?: boolean
  limit?: number
}

export const EMPTY_GRAPH: GraphResponse = { nodes: [], edges: [], truncated: false, center: null }

export const isExternal = (node: Pick<GraphNode, 'kind'>) => node.kind === 'external'

function withDegrees(nodes: Iterable<GraphNode>, edges: readonly GraphEdge[]): GraphNode[] {
  const degree = new Map<string, number>()
  for (const edge of edges) {
    degree.set(edge.source, (degree.get(edge.source) ?? 0) + 1)
    degree.set(edge.target, (degree.get(edge.target) ?? 0) + 1)
  }
  return [...nodes].map((node) => ({ ...node, degree: degree.get(node.id) ?? 0 }))
}

/** 把新取得的子图并入当前图：节点和边按 ID 去重，已有节点保留其 focus。 */
export function mergeGraphs(base: GraphResponse, extra: GraphResponse): GraphResponse {
  const nodes = new Map(base.nodes.map((node) => [node.id, node]))
  for (const node of extra.nodes) {
    const current = nodes.get(node.id)
    nodes.set(node.id, current ? { ...node, focus: current.focus || node.focus } : node)
  }
  const edges = new Map(base.edges.map((edge) => [edge.id, edge]))
  for (const edge of extra.edges) edges.set(edge.id, edge)
  const merged = [...edges.values()].sort((a, b) => a.id - b.id)
  return {
    nodes: withDegrees(nodes.values(), merged),
    edges: merged,
    truncated: base.truncated || extra.truncated,
    center: base.center ?? extra.center,
  }
}

/** 隐藏指定类型的关系；因此没有任何关系、也不是关注对象的节点一并隐藏。 */
export function filterGraph(
  graph: GraphResponse,
  hidden: ReadonlySet<RelationType>,
): GraphResponse {
  if (hidden.size === 0) return graph
  const edges = graph.edges.filter((edge) => !hidden.has(edge.relation_type))
  const connected = new Set(edges.flatMap((edge) => [edge.source, edge.target]))
  const nodes = graph.nodes.filter((node) => node.focus || connected.has(node.id))
  return { ...graph, nodes: withDegrees(nodes, edges), edges }
}

export function relationCounts(graph: GraphResponse): Record<RelationType, number> {
  const counts: Record<RelationType, number> = {
    repeals: 0,
    amends: 0,
    based_on: 0,
    cites: 0,
    related: 0,
  }
  for (const edge of graph.edges) counts[edge.relation_type] += 1
  return counts
}

/** 问答引用涉及的制度（去重、保持引用顺序）。 */
export function citedDocumentIds(citations: readonly ChatCitation[]): string[] {
  return [...new Set(citations.map((citation) => citation.document.id))]
}

/** 条文引用、但库内没有的制度，按被提及的广度排序；供管理员决定补充导入什么。 */
export function missingDocuments(graph: GraphResponse): GraphNode[] {
  return graph.nodes
    .filter(isExternal)
    .sort((a, b) => b.degree - a.degree || a.title.localeCompare(b.title, 'zh-CN'))
}

const STATUS_SUFFIX: Partial<Record<ValidityStatus, string>> = {
  repealed: '已废止',
  amended: '已修订',
  not_yet_effective: '尚未生效',
}

/** 节点的说明文字：状态写在文字里，不只靠边框样式表达。 */
export function nodeCaption(node: GraphNode, maxLength = 16): string {
  const title = node.title.length > maxLength ? `${node.title.slice(0, maxLength)}…` : node.title
  const suffix = isExternal(node)
    ? '未收录'
    : node.validity_status
      ? STATUS_SUFFIX[node.validity_status]
      : undefined
  return suffix ? `${title}（${suffix}）` : title
}

export interface EdgeDescription {
  source: GraphNode | undefined
  target: GraphNode | undefined
  label: string
}

export function describeEdge(graph: GraphResponse, edge: GraphEdge): EdgeDescription {
  const byId = new Map(graph.nodes.map((node) => [node.id, node]))
  return {
    source: byId.get(edge.source),
    target: byId.get(edge.target),
    label: RELATION_LABELS[edge.relation_type],
  }
}

export interface ElementData {
  data: Record<string, string | number | boolean | null>
}

// 节点大小随连接数增长但有上下限，避免枢纽节点压住其他节点。
export const nodeSize = (degree: number) =>
  Math.round(Math.min(44, Math.max(15, 11 + 5.4 * Math.sqrt(degree))))

// 提及越多线越粗，上限 3；废止始终足够醒目。
export const edgeWidth = (edge: Pick<GraphEdge, 'mentions' | 'relation_type'>) =>
  Math.max(
    edge.relation_type === 'repeals' ? 2.4 : 1.1,
    Math.min(3, 1 + Math.log2(Math.max(1, edge.mentions))),
  )

export interface LabelCandidate {
  id: string
  // 屏幕坐标与节点半径（像素）
  x: number
  y: number
  radius: number
  // 越大越重要；重要的先占位置
  rank: number
  text: string
  // 一定显示（关注的制度、选中的节点）
  must?: boolean
}

interface Box {
  left: number
  top: number
  right: number
  bottom: number
}

const overlaps = (a: Box, b: Box) =>
  a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top

/**
 * 挑出能显示的标签：按重要程度依次放，与已放的标签相碰就不显示，所以密集处只剩枢纽的名字，
 * 放大后空间够了才出现其余。这是 Gephi “标签避让”与 Obsidian 缩放显示标签的做法，
 * 避免几十个名字叠成一片；limit 再限制总数。标签在节点下方，字号按屏幕像素算。
 */
export function pickLabels(
  items: readonly LabelCandidate[],
  { fontSize = 11, maxWidth = 112, gap = 4, limit = Infinity } = {},
): Set<string> {
  const ordered = [...items].sort(
    (a, b) =>
      Number(b.must ?? false) - Number(a.must ?? false) ||
      b.rank - a.rank ||
      a.id.localeCompare(b.id),
  )
  const placed: Box[] = []
  const shown = new Set<string>()
  for (const item of ordered) {
    const length = [...item.text].length * fontSize * 1.06
    const width = Math.min(maxWidth, length)
    const lines = Math.min(2, Math.ceil(length / maxWidth))
    // 四周留一点余量，名字之间不贴在一起
    const box: Box = {
      left: item.x - width / 2 - 4,
      right: item.x + width / 2 + 4,
      top: item.y + item.radius + gap,
      bottom: item.y + item.radius + gap + lines * (fontSize + 3) + 2,
    }
    // 只避让别的标签；标签压在节点或线上没关系（文字带描边，仍然读得清）
    if (item.must || (shown.size < limit && !placed.some((other) => overlaps(box, other)))) {
      shown.add(item.id)
      placed.push(box)
    }
  }
  return shown
}

// 连了这么多条的节点是枢纽（多半是被众多制度引用的法律）；通向它们的普通引用线数量太多，
// 画得很淡，悬停或选中时才清晰，否则一个枢纽就能把画面涂成一片。废止与修订不淡化。
export const HUB_DEGREE = 12

export function toElements(graph: GraphResponse): { nodes: ElementData[]; edges: ElementData[] } {
  const degree = new Map(graph.nodes.map((node) => [node.id, node.degree]))
  return {
    nodes: graph.nodes.map((node) => ({
      data: {
        id: node.id,
        kind: node.kind,
        label: nodeCaption(node),
        validity: node.validity_status,
        focus: node.focus,
        degree: node.degree,
        size: nodeSize(node.degree),
        // 悬停时节点“鼓”一下
        hoverSize: Math.round(nodeSize(node.degree) * 1.22),
      },
    })),
    edges: graph.edges.map((edge) => ({
      data: {
        id: `edge:${edge.id}`,
        edgeId: edge.id,
        source: edge.source,
        target: edge.target,
        type: edge.relation_type,
        label: RELATION_LABELS[edge.relation_type],
        width: edgeWidth(edge),
        // 高亮（悬停、选中）时比平时粗一点
        boldWidth: edgeWidth(edge) + 1,
        faded:
          edge.relation_type !== 'repeals' &&
          edge.relation_type !== 'amends' &&
          Math.max(degree.get(edge.source) ?? 0, degree.get(edge.target) ?? 0) >= HUB_DEGREE,
      },
    })),
  }
}

// —— 管理员复核 ——

export interface AdminRelation {
  id: number
  relation_type: RelationType
  method: GraphEdge['method']
  review_status: ReviewStatus
  confidence: number
  mentions: number
  article: string | null
  source: { document_id: string; title: string; version_id: string; published: boolean }
  // 条文里写下的名称与文号，及解析到的库内制度
  target_title: string
  target_number: string | null
  target_document_id: string | null
  target_document_title: string | null
  target_published: boolean
  excerpt: string
  chunk_id: number | null
  reviewed_at: string | null
}

export interface GraphSummary {
  total: number
  by_review: Partial<Record<ReviewStatus, number>>
  by_method: Partial<Record<GraphEdge['method'], number>>
  by_type: Partial<Record<RelationType, number>>
  // 目标尚未解析到库内制度
  unresolved: number
  // 自动生成、置信度低于 70、还没人复核的关系
  needs_attention: number
  // 有几组同名的已发布制度（可能是同一份文件被导入了多次）
  duplicate_groups: number
}

export interface DuplicateDocument {
  document_id: string
  title: string
  file_name: string
  chunk_count: number
  document_number: string | null
  published_at: string | null
}

export interface DuplicateGroup {
  title: string
  documents: DuplicateDocument[]
}

export interface GraphRelationQuery {
  page?: number
  page_size?: number
  q?: string
  relation_type?: RelationType
  method?: GraphEdge['method']
  review_status?: ReviewStatus
  max_confidence?: number
  unresolved?: boolean
}

export interface RelationReviewInput {
  review_status?: ReviewStatus
  relation_type?: RelationType
  // 改连到另一部库内制度；null 表示解除连接
  target_document_id?: string | null
}

export interface RelationCreateInput {
  source_document_id: string
  target_document_id: string
  relation_type: RelationType
}

export interface RelationBatchConfirmInput {
  q?: string
  relation_type?: RelationType
  method?: GraphEdge['method']
  max_confidence?: number
  unresolved?: boolean
}

export interface RelationBatchConfirmResult {
  confirmed_count: number
}
