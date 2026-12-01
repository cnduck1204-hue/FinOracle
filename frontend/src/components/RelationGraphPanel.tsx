import { useId, useState } from 'react'
import { ChevronDown, Network } from 'lucide-react'
import { useAuth } from '../auth/AuthProvider'
import { errorMessage } from '../lib/api'
import { useResource } from '../lib/useResource'
import { GraphExplorer } from './GraphExplorer'
import { Notice } from './Notice'
import { useGraphExpansion } from './useGraphExpansion'

/**
 * 问答下方的关系图：被引用的制度及其直接相连的制度。默认折叠，展开时才请求数据，
 * 所以长会话里不会因为每条回答都多一次请求。
 */
export function RelationGraphPanel({ documentIds }: { documentIds: readonly string[] }) {
  const { client } = useAuth()
  const bodyId = useId()
  const [open, setOpen] = useState(false)
  const [requested, setRequested] = useState(false)
  const key = documentIds.join(',')

  const loaded = useResource(
    () => (requested ? client.getGraphSubgraph(documentIds) : Promise.resolve(null)),
    [client, key, requested],
  )
  const { graph, expand, expandingId, error: expandError } = useGraphExpansion(loaded.data)

  function toggle() {
    setRequested(true)
    setOpen((value) => !value)
  }

  return (
    <section className="kg-chat-panel" aria-label="引用制度的关系图">
      <button
        type="button"
        className="kg-chat-toggle"
        aria-expanded={open}
        aria-controls={bodyId}
        onClick={toggle}
      >
        <Network size={14} aria-hidden="true" />
        <span>关系图</span>
        <small>引用的制度与其他制度的引用、修订、废止关系</small>
        <ChevronDown size={14} className="kg-chevron" aria-hidden="true" />
      </button>
      {open && (
        <div className="kg-chat-body" id={bodyId}>
          {loaded.loading && (
            <p className="chat-source-meta" role="status">
              正在读取关系…
            </p>
          )}
          {Boolean(loaded.error) && (
            <Notice kind="error" error={loaded.error}>
              {errorMessage(loaded.error)}
            </Notice>
          )}
          {Boolean(expandError) && (
            <Notice kind="error" error={expandError}>
              {errorMessage(expandError)}
            </Notice>
          )}
          {graph &&
            (graph.edges.length === 0 ? (
              <p className="chat-source-meta">
                暂未识别到这些制度的引用、修订或废止关系。关系由系统从条文中识别，识别不到不代表没有关系。
              </p>
            ) : (
              <GraphExplorer
                graph={graph}
                label={`引用制度的关系图：${graph.nodes.length} 部制度，${graph.edges.length} 条关系。完整内容见图下方的关系列表。`}
                height={340}
                stacked
                onExpand={(id) => void expand(id)}
                expandingId={expandingId}
                onChanged={loaded.reload}
              />
            ))}
        </div>
      )}
    </section>
  )
}
