import { useCallback, useEffect, useMemo, useState } from 'react'
import { useAuth } from '../auth/AuthProvider'
import { mergeGraphs, type GraphResponse } from '../lib/graph'

/**
 * 在基础图之上叠加“展开邻居”取得的子图。基础图变化（筛选条件改变、重新加载）时丢弃展开的部分，
 * 避免旧筛选下的节点留在新图里。
 */
export function useGraphExpansion(base: GraphResponse | null) {
  const { client } = useAuth()
  const [extra, setExtra] = useState<GraphResponse | null>(null)
  const [expandingId, setExpandingId] = useState<string | null>(null)
  const [error, setError] = useState<unknown>(null)

  useEffect(() => {
    setExtra(null)
    setError(null)
  }, [base])

  const graph = useMemo(() => (base && extra ? mergeGraphs(base, extra) : base), [base, extra])

  const expand = useCallback(
    async (documentId: string) => {
      setExpandingId(documentId)
      setError(null)
      try {
        const neighborhood = await client.getGraphNeighborhood(documentId, 1)
        // 被展开的制度不算“关注对象”，否则每展开一次就多一个高亮节点
        const plain = {
          ...neighborhood,
          nodes: neighborhood.nodes.map((node) => ({ ...node, focus: false })),
        }
        setExtra((current) => (current ? mergeGraphs(current, plain) : plain))
      } catch (caught) {
        setError(caught)
      } finally {
        setExpandingId(null)
      }
    },
    [client],
  )

  return { graph, expand, expandingId, error }
}
