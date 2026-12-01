import { useState } from 'react'
import { ChevronDown } from 'lucide-react'
import { Link } from 'react-router-dom'
import { useAuth } from '../auth/AuthProvider'
import { errorMessage } from '../lib/api'
import {
  RELATION_LABELS,
  articleHead,
  type ClauseRelation,
  type DocumentClauses,
} from '../lib/graph'
import { useResource } from '../lib/useResource'
import { RelationGlyph } from './GraphExplorer'
import { Notice } from './Notice'

function IncomingList({ documentId, article }: { documentId: string; article: string }) {
  const { client } = useAuth()
  const { data, error, loading } = useResource(
    () => client.getGraphCitations(documentId, article),
    [client, documentId, article],
  )
  return (
    <div className="kg-incoming" aria-live="polite">
      {loading && <p className="chat-source-meta">正在读取引用情况…</p>}
      {Boolean(error) && (
        <Notice kind="error" error={error}>
          {errorMessage(error)}
        </Notice>
      )}
      {data && (
        <>
          <ol>
            {data.items.map((item, index) => (
              <li key={`${item.relation_id}-${index}`}>
                <p>
                  <Link to={`/library?q=${encodeURIComponent(item.source.title)}`}>
                    {item.source.title}
                  </Link>
                  {item.location?.article && <span>{item.location.article}</span>}
                  <span className={`kg-type-${item.relation_type}`}>
                    {RELATION_LABELS[item.relation_type]}
                    {item.cited_article ? `本制度${item.cited_article}` : ''}
                  </span>
                </p>
                {item.excerpt && <blockquote>{item.excerpt}</blockquote>}
              </li>
            ))}
          </ol>
          {data.total > data.items.length && (
            <p className="chat-source-meta">另有 {data.total - data.items.length} 处未列出。</p>
          )}
        </>
      )}
    </div>
  )
}

/**
 * 制度库阅读条文时附在每条条文下面：这一条引用了哪些制度，以及它被其他制度的几处条文引用。
 * 没有任何关系时什么也不显示。
 */
export function ClauseRelations({
  documentId,
  chunkId,
  article,
  part,
  clauses,
}: {
  documentId: string
  chunkId: number
  article: string
  // 一条条文被拆成几段时，被引用情况只显示在第一段
  part: number
  clauses: DocumentClauses | null
}) {
  const [open, setOpen] = useState(false)
  if (!clauses) return null

  const seen = new Set<string>()
  const outgoing: ClauseRelation[] = (clauses.outgoing[String(chunkId)] ?? []).filter((item) => {
    const key = `${item.relation_id}|${item.cited_article ?? ''}`
    if (seen.has(key)) return false
    seen.add(key)
    return true
  })
  const head = part <= 1 ? articleHead(article) : null
  const cited = head ? (clauses.incoming[head] ?? 0) : 0
  if (!outgoing.length && !cited) return null

  return (
    <div className="kg-clause-relations">
      {outgoing.length > 0 && (
        <ul className="kg-clause-chips" aria-label="本条引用的制度">
          {outgoing.map((item) => (
            <li key={`${item.relation_id}-${item.cited_article ?? ''}`}>
              <span className={`kg-clause-chip kg-type-${item.relation_type}`}>
                <RelationGlyph type={item.relation_type} />
                {RELATION_LABELS[item.relation_type]}
                {item.target_document_id ? (
                  <Link to={`/library?q=${encodeURIComponent(item.target_title)}`}>
                    《{item.target_title}》
                  </Link>
                ) : (
                  <span title="制度库中没有这部制度">《{item.target_title}》（未收录）</span>
                )}
                {item.cited_article}
              </span>
            </li>
          ))}
        </ul>
      )}
      {head && cited > 0 && (
        <div>
          <button
            type="button"
            className="kg-incoming-toggle"
            aria-expanded={open}
            onClick={() => setOpen((value) => !value)}
          >
            被其他制度引用 {cited} 处
            <ChevronDown size={13} className="kg-chevron" aria-hidden="true" />
          </button>
          {open && <IncomingList documentId={documentId} article={head} />}
        </div>
      )}
    </div>
  )
}
