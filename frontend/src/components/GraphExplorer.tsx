import { lazy, Suspense, useEffect, useMemo, useState } from 'react'
import { ExternalLink, LoaderCircle, Network } from 'lucide-react'
import { Link } from 'react-router-dom'
import { useAuth } from '../auth/AuthProvider'
import { errorMessage } from '../lib/api'
import {
  METHOD_LABELS,
  RELATION_HINTS,
  RELATION_LABELS,
  RELATION_TYPES,
  describeEdge,
  filterGraph,
  isExternal,
  relationCounts,
  type EdgeOccurrence,
  type GraphEdge,
  type GraphNode,
  type GraphResponse,
  type RelationType,
} from '../lib/graph'
import { articlePath, pageLabel } from '../lib/ingestion'
import type { ChatReference } from '../lib/types'
import { useResource } from '../lib/useResource'
import type { GraphSelection } from './KnowledgeGraph'
import { ValidityTag } from './IngestionUi'
import { Notice } from './Notice'

// 图库较大，只在真正展示关系图时才下载。
const KnowledgeGraph = lazy(() => import('./KnowledgeGraph'))

export function RelationGlyph({ type }: { type: RelationType }) {
  return (
    <svg
      className={`kg-glyph kg-glyph-${type}`}
      width="38"
      height="12"
      viewBox="0 0 38 12"
      aria-hidden="true"
      focusable="false"
    >
      <line
        x1="1"
        y1="6"
        x2={type === 'related' ? 37 : 28}
        y2="6"
        stroke="currentColor"
        strokeWidth={type === 'repeals' ? 2.4 : type === 'cites' ? 1.2 : 1.8}
        strokeDasharray={type === 'amends' ? '5 3' : type === 'related' ? '1.5 3' : undefined}
      />
      {type === 'based_on' && <polygon points="27,1.5 37,6 27,10.5" fill="currentColor" />}
      {type === 'amends' && <polygon points="27,6 32,1.5 37,6 32,10.5" fill="currentColor" />}
      {type === 'repeals' && (
        <line x1="31" y1="0.5" x2="31" y2="11.5" stroke="currentColor" strokeWidth="2.4" />
      )}
      {type === 'cites' && (
        <path d="M28,1.5 L37,6 L28,10.5" fill="none" stroke="currentColor" strokeWidth="1.4" />
      )}
    </svg>
  )
}

function GraphLegend({
  counts,
  hidden,
  onToggle,
}: {
  counts: Record<RelationType, number>
  hidden: ReadonlySet<RelationType>
  onToggle: (type: RelationType) => void
}) {
  const present = RELATION_TYPES.filter((type) => counts[type] > 0)
  return (
    <div className="kg-legend">
      <div className="kg-legend-group" role="group" aria-label="按关系类型显示或隐藏">
        {present.map((type) => (
          <button
            key={type}
            type="button"
            className={`kg-legend-item kg-type-${type}${hidden.has(type) ? ' off' : ''}`}
            aria-pressed={!hidden.has(type)}
            title={`${RELATION_HINTS[type]}（箭头从发出关系的制度指向对方）`}
            onClick={() => onToggle(type)}
          >
            <RelationGlyph type={type} />
            {RELATION_LABELS[type]}
            <small>{counts[type]}</small>
          </button>
        ))}
      </div>
      <p className="kg-legend-nodes">
        <span className="kg-key kg-key-focus" aria-hidden="true" />
        关注的制度
        <span className="kg-key kg-key-doc" aria-hidden="true" />
        库内制度
        <span className="kg-key kg-key-external" aria-hidden="true" />
        未收录
        <span className="kg-legend-state">虚线边框＝已废止　双线边框＝已修订</span>
      </p>
    </div>
  )
}

function FullClause({ chunkId }: { chunkId: number }) {
  const { client } = useAuth()
  const { data, error, loading } = useResource<ChatReference>(
    () => client.getChatReference(chunkId),
    [client, chunkId],
  )
  return (
    <div className="kg-clause" aria-live="polite">
      {loading && <p className="chat-source-meta">正在读取条文…</p>}
      {Boolean(error) && (
        <Notice kind="error" error={error}>
          {errorMessage(error)}
        </Notice>
      )}
      {data && (
        <>
          <p className="chat-source-meta">
            {articlePath(data)} · {pageLabel(data.page_start, data.page_end)}
          </p>
          <blockquote>{data.content}</blockquote>
        </>
      )}
    </div>
  )
}

/** 条文级下钻：这条关系在哪几条条文里出现、各自引用了对方的哪一条。 */
function OccurrenceList({ occurrences }: { occurrences: EdgeOccurrence[] }) {
  const [open, setOpen] = useState<number | null>(null)
  return (
    <details className="kg-occurrences">
      <summary>全部 {occurrences.length} 处提及</summary>
      <ol>
        {occurrences.map((item, index) => (
          <li key={index}>
            <p className="kg-occurrence-head">
              <strong>{item.location?.article || (item.chunk_id ? '本制度' : '条文已更新')}</strong>
              <span className={`kg-type-${item.relation_type}`}>
                {RELATION_LABELS[item.relation_type]}
              </span>
              {item.cited_article && <span>引用对方{item.cited_article}</span>}
            </p>
            <blockquote>{item.excerpt}</blockquote>
            {item.chunk_id !== null && open !== index && (
              <button type="button" className="text-button" onClick={() => setOpen(index)}>
                查看所在条文
              </button>
            )}
            {item.chunk_id !== null && open === index && <FullClause chunkId={item.chunk_id} />}
          </li>
        ))}
      </ol>
    </details>
  )
}

/** 管理员在图里直接确认或驳回一条关系；结论保留，重建关系时不会被覆盖。 */
function ReviewActions({ edge, onChanged }: { edge: GraphEdge; onChanged?: () => void }) {
  const { client } = useAuth()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)

  async function review(status: 'confirmed' | 'rejected') {
    setBusy(true)
    setError(null)
    try {
      await client.reviewGraphRelation(edge.id, { review_status: status })
      onChanged?.()
    } catch (caught) {
      setError(caught)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="kg-review-inline">
      {Boolean(error) && (
        <Notice kind="error" error={error}>
          {errorMessage(error)}
        </Notice>
      )}
      <div className="kg-detail-actions">
        {!edge.confirmed && (
          <button
            type="button"
            className="btn btn-sm btn-primary"
            disabled={busy}
            onClick={() => void review('confirmed')}
          >
            确认这条关系
          </button>
        )}
        <button
          type="button"
          className="btn btn-sm"
          disabled={busy}
          onClick={() => void review('rejected')}
        >
          驳回
        </button>
      </div>
    </div>
  )
}

function EdgeDetail({
  edge,
  graph,
  onChanged,
}: {
  edge: GraphEdge
  graph: GraphResponse
  onChanged?: () => void
}) {
  const { client, user } = useAuth()
  const [showClause, setShowClause] = useState(false)
  const { data, error, loading } = useResource(
    () => client.getGraphEdge(edge.id),
    [client, edge.id],
  )
  const { source, target, label } = describeEdge(graph, edge)
  useEffect(() => setShowClause(false), [edge.id])

  return (
    <>
      <h4>
        <span>{source?.title ?? '制度'}</span>
        <span className={`kg-relation-pill kg-type-${edge.relation_type}`}>
          <RelationGlyph type={edge.relation_type} />
          {label}
        </span>
        <span>{target?.title ?? '制度'}</span>
      </h4>
      <p className="chat-source-meta">
        {RELATION_HINTS[edge.relation_type]} · 条文中提及 {edge.mentions} 次
        {edge.article ? ` · ${edge.article}` : ''}
        {target && isExternal(target) ? ' · 对方未收录' : ''}
      </p>
      {loading && <p className="chat-source-meta">正在读取原文依据…</p>}
      {Boolean(error) && (
        <Notice kind="error" error={error}>
          {errorMessage(error)}
        </Notice>
      )}
      {data && (
        <>
          <p className="chat-source-meta">
            出自《{data.document.title}》
            {data.version.document_number ? ` · ${data.version.document_number}` : ''}
          </p>
          <blockquote>{data.excerpt}</blockquote>
          {data.occurrences.length > 1 && <OccurrenceList occurrences={data.occurrences} />}
          <p className="chat-source-meta">
            {METHOD_LABELS[edge.method]}，置信度 {data.confidence}
            {edge.confirmed
              ? '，管理员已确认。'
              : edge.method === 'semantic'
                ? '；这是按内容相近推断的，条文里并没有写明这层关系。'
                : '；请以所在条文为准。'}
          </p>
          {data.chunk_id !== null && !showClause && (
            <button type="button" className="text-button" onClick={() => setShowClause(true)}>
              查看所在条文
            </button>
          )}
          {data.chunk_id !== null && showClause && <FullClause chunkId={data.chunk_id} />}
        </>
      )}
      {user?.role === 'admin' && <ReviewActions edge={edge} onChanged={onChanged} />}
    </>
  )
}

function NodeDetail({
  node,
  expanding,
  onExpand,
}: {
  node: GraphNode
  expanding: boolean
  onExpand?: (nodeId: string) => void
}) {
  return (
    <>
      <h4>{node.title}</h4>
      {isExternal(node) ? (
        <p className="chat-source-meta">
          条文引用了这部制度，但制度库中没有已发布的版本，被引用 {node.degree}{' '}
          次。导入并发布后，关系会自动连上。
        </p>
      ) : (
        <>
          <p className="chat-source-meta">
            {[node.category, node.issuer, node.document_number].filter(Boolean).join(' · ') ||
              '已发布制度'}
          </p>
          {node.validity_status && (
            <div>
              <ValidityTag status={node.validity_status} />
            </div>
          )}
          <div className="kg-detail-actions">
            {onExpand && (
              <button
                type="button"
                className="btn btn-sm"
                disabled={expanding}
                onClick={() => onExpand(node.id)}
              >
                {expanding ? (
                  <LoaderCircle size={13} className="spinner" aria-hidden="true" />
                ) : (
                  <Network size={13} aria-hidden="true" />
                )}
                展开关联制度
              </button>
            )}
            <Link className="chat-source-link" to={`/library?q=${encodeURIComponent(node.title)}`}>
              在制度库中查看 <ExternalLink size={12} aria-hidden="true" />
            </Link>
          </div>
        </>
      )}
    </>
  )
}

function RelationTable({
  graph,
  onSelect,
}: {
  graph: GraphResponse
  onSelect: (selection: GraphSelection) => void
}) {
  const [open, setOpen] = useState(false)
  const byId = useMemo(() => new Map(graph.nodes.map((node) => [node.id, node])), [graph.nodes])
  return (
    <details className="kg-table" onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>关系列表（{graph.edges.length} 条）</summary>
      {open && (
        <div className="kg-table-scroll">
          <table>
            <caption className="sr-only">制度之间的关系，箭头从发出关系的制度指向对方</caption>
            <thead>
              <tr>
                <th scope="col">制度</th>
                <th scope="col">关系</th>
                <th scope="col">对方</th>
                <th scope="col">提及</th>
              </tr>
            </thead>
            <tbody>
              {graph.edges.map((edge) => {
                const source = byId.get(edge.source)
                const target = byId.get(edge.target)
                return (
                  <tr key={edge.id}>
                    <td>
                      <button
                        type="button"
                        className="text-button"
                        onClick={() => onSelect({ type: 'node', id: edge.source })}
                      >
                        {source?.title ?? edge.source}
                      </button>
                    </td>
                    <td>
                      <button
                        type="button"
                        className={`text-button kg-type-${edge.relation_type}`}
                        onClick={() => onSelect({ type: 'edge', id: edge.id })}
                      >
                        {RELATION_LABELS[edge.relation_type]}
                      </button>
                    </td>
                    <td>
                      <button
                        type="button"
                        className="text-button"
                        onClick={() => onSelect({ type: 'node', id: edge.target })}
                      >
                        {target?.title ?? edge.target}
                        {target && isExternal(target) ? '（未收录）' : ''}
                      </button>
                    </td>
                    <td>{edge.mentions}</td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
    </details>
  )
}

export function GraphExplorer({
  graph,
  label,
  height,
  onExpand,
  expandingId = null,
  stacked = false,
  onChanged,
}: {
  graph: GraphResponse
  label: string
  height?: number
  onExpand?: (nodeId: string) => void
  expandingId?: string | null
  // 管理员确认或驳回关系之后，让上层重新取图
  onChanged?: () => void
  // 问答里空间有限：详情放在图下方而不是右侧
  stacked?: boolean
}) {
  const [hidden, setHidden] = useState<ReadonlySet<RelationType>>(new Set())
  const [selection, setSelection] = useState<GraphSelection | null>(null)
  const visible = useMemo(() => filterGraph(graph, hidden), [graph, hidden])
  const counts = useMemo(() => relationCounts(graph), [graph])

  const selectedNode =
    selection?.type === 'node' ? visible.nodes.find((node) => node.id === selection.id) : undefined
  const selectedEdge =
    selection?.type === 'edge' ? visible.edges.find((edge) => edge.id === selection.id) : undefined
  const hasSelection = Boolean(selectedNode || selectedEdge)

  function toggle(type: RelationType) {
    setHidden((current) => {
      const next = new Set(current)
      if (!next.delete(type)) next.add(type)
      return next
    })
  }

  return (
    <div className="kg-explorer">
      <GraphLegend counts={counts} hidden={hidden} onToggle={toggle} />
      <div className={`kg-stage${stacked ? '' : ' overlay'}`}>
        <Suspense
          fallback={
            <div className="admin-state" role="status">
              <LoaderCircle size={18} className="spinner" />
              正在加载关系图…
            </div>
          }
        >
          <KnowledgeGraph
            graph={visible}
            selected={hasSelection ? selection : null}
            onSelect={setSelection}
            onExpand={onExpand}
            label={label}
            height={height}
          />
        </Suspense>
        {hasSelection && (
          <aside className="chat-source kg-detail" aria-label="关系图详情">
            <div className="chat-source-header">
              <h3>
                {selectedEdge ? '关系依据' : isExternal(selectedNode!) ? '未收录制度' : '制度'}
              </h3>
              <button
                type="button"
                className="text-button text-button-muted"
                onClick={() => setSelection(null)}
              >
                关闭
              </button>
            </div>
            {selectedEdge ? (
              <EdgeDetail edge={selectedEdge} graph={graph} onChanged={onChanged} />
            ) : (
              <NodeDetail
                node={selectedNode!}
                expanding={expandingId === selectedNode!.id}
                onExpand={onExpand}
              />
            )}
          </aside>
        )}
      </div>
      <p className="kg-hint">
        单击查看详情{onExpand ? '，双击制度展开关联' : ''}；滚轮缩放，拖动画布平移。
        {graph.truncated && ' 节点较多，只显示了关联最多的一部分。'}
      </p>
      <RelationTable graph={visible} onSelect={setSelection} />
    </div>
  )
}
