import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { Network, Plus } from 'lucide-react'
import { useAuth } from '../auth/AuthProvider'
import { errorMessage } from '../lib/api'
import { missingDocuments } from '../lib/graph'
import type { ValidityStatus } from '../lib/types'
import { useResource } from '../lib/useResource'
import { GraphExplorer } from './GraphExplorer'
import { LoadFailure, LoadingState } from './IngestionUi'
import { Notice } from './Notice'
import { useGraphExpansion } from './useGraphExpansion'

export interface LibraryGraphFilters {
  q: string
  category: string
  tag: string
  validity: ValidityStatus | ''
  hideRepealed: boolean
}

const MISSING_PREVIEW = 8
const HUB_PREVIEW = 8

/** 文库的关系图视图：与列表共用同一组筛选条件，所以两处看到的是同一批制度。 */
export function LibraryGraphView({ filters }: { filters: LibraryGraphFilters }) {
  const { client, user } = useAuth()
  const isAdmin = user?.role === 'admin'
  const [external, setExternal] = useState(true)
  const [showAllMissing, setShowAllMissing] = useState(false)

  const overview = useResource(
    () =>
      client.getGraphOverview({
        q: filters.q || undefined,
        category: filters.category || undefined,
        tag: filters.tag || undefined,
        validity_status: filters.validity || undefined,
        include_repealed: !filters.hideRepealed,
        external,
      }),
    [
      client,
      filters.q,
      filters.category,
      filters.tag,
      filters.validity,
      filters.hideRepealed,
      external,
    ],
  )
  const { graph, expand, expandingId, error: expandError } = useGraphExpansion(overview.data)
  const missing = useMemo(() => (graph ? missingDocuments(graph) : []), [graph])
  const documents = graph?.nodes.filter((node) => node.kind === 'document').length ?? 0
  // 关系最多的几部制度：新来的人从这里读起，最快知道这批制度的骨架
  const hubs = useMemo(
    () =>
      (graph?.nodes ?? [])
        .filter((node) => node.kind === 'document' && node.degree > 0)
        .sort((a, b) => b.degree - a.degree || a.title.localeCompare(b.title, 'zh-CN'))
        .slice(0, HUB_PREVIEW),
    [graph],
  )

  return (
    <section className="lib-list-section kg-library" aria-label="制度关系图">
      <div className="kg-panel">
        <div className="kg-library-bar">
          <p className="kg-summary">
            {graph
              ? `${documents} 部制度 · ${graph.edges.length} 条关系${graph.truncated ? '（仅显示关联最多的一部分）' : ''}`
              : '正在统计关系…'}
          </p>
          <label className="lib-toggle">
            <input
              type="checkbox"
              className="ui-checkbox"
              checked={external}
              onChange={(event) => setExternal(event.target.checked)}
            />
            <span>显示未收录的制度</span>
          </label>
        </div>

        {overview.loading && !graph && <LoadingState>正在加载关系图…</LoadingState>}
        {Boolean(overview.error) && (
          <LoadFailure error={overview.error} onRetry={overview.reload} />
        )}
        {Boolean(expandError) && (
          <Notice kind="error" error={expandError}>
            {errorMessage(expandError)}
          </Notice>
        )}

        {graph && graph.edges.length === 0 && (
          <div className="fav-empty">
            <div className="empty-symbol">
              <Network size={22} strokeWidth={1.6} aria-hidden="true" />
            </div>
            <h3>当前范围内没有识别到制度之间的关系</h3>
            <p>
              关系由系统在解析条文时识别（引用、依据、修订、废止）。可以放宽筛选条件，
              {isAdmin
                ? '已入库的制度需要运行一次关系重建脚本才会出现在这里。'
                : '或稍后再来查看。'}
            </p>
          </div>
        )}

        {graph && graph.edges.length > 0 && (
          <GraphExplorer
            graph={graph}
            label={`制度关系图：${documents} 部制度，${graph.edges.length} 条关系。完整内容见图下方的关系列表。`}
            height={520}
            onExpand={(id) => void expand(id)}
            expandingId={expandingId}
            onChanged={overview.reload}
          />
        )}
      </div>

      {hubs.length > 0 && (
        <div className="kg-missing">
          <div className="kg-missing-head">
            <h3>关系最多的制度</h3>
          </div>
          <ol>
            {hubs.map((node) => (
              <li key={node.id}>
                <Link to={`/library?q=${encodeURIComponent(node.title)}`}>{node.title}</Link>
                <small>{node.degree} 条关系</small>
              </li>
            ))}
          </ol>
        </div>
      )}

      {missing.length > 0 && (
        <div className="kg-missing">
          <div className="kg-missing-head">
            <h3>条文引用、但制度库没有的制度</h3>
            {isAdmin && (
              <Link className="btn btn-sm" to="/admin/imports/new">
                <Plus size={13} aria-hidden="true" />
                导入文档
              </Link>
            )}
          </div>
          <ol>
            {(showAllMissing ? missing : missing.slice(0, MISSING_PREVIEW)).map((node) => (
              <li key={node.id}>
                <span>{node.title}</span>
                <small>被 {node.degree} 部制度引用</small>
              </li>
            ))}
          </ol>
          {missing.length > MISSING_PREVIEW && (
            <button
              type="button"
              className="text-button"
              onClick={() => setShowAllMissing((value) => !value)}
            >
              {showAllMissing ? '收起' : `显示全部 ${missing.length} 部`}
            </button>
          )}
        </div>
      )}
    </section>
  )
}
