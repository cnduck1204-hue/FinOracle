import { Search } from 'lucide-react'
import type { SearchConfidence, SearchOutcome } from '../lib/types'

const levels = { high: '高', medium: '中', low: '低' } as const

export function MatchScore({
  confidence,
  expanded,
  onToggle,
}: {
  confidence: SearchConfidence
  expanded: boolean
  onToggle: () => void
}) {
  return (
    <button
      type="button"
      className={`confidence-pill confidence-${confidence.level}`}
      aria-expanded={expanded}
      onClick={onToggle}
      title="查看本条与查询的匹配依据，分数不代表答案正确率"
    >
      <Search size={12} aria-hidden="true" />
      <span>
        匹配度 {confidence.score} · {levels[confidence.level]}
      </span>
    </button>
  )
}

export function MatchDetails({ confidence }: { confidence: SearchConfidence }) {
  return (
    <div className="confidence-details" role="note" aria-label="条文匹配依据">
      <strong>匹配度 {confidence.score} / 100 · 不是答案正确率，也不决定排序</strong>
      {confidence.reasons?.length ? (
        <ul>
          {confidence.reasons.map((reason) => (
            <li key={reason}>{reason}</li>
          ))}
        </ul>
      ) : (
        '本条未提供评分依据。'
      )}
    </div>
  )
}

// Explain the actual response, not the currently selected (possibly edited) query settings.
export function SearchScope({ outcome }: { outcome: SearchOutcome }) {
  const { coverage, results, pipeline } = outcome
  const reranked = results.some((hit) => hit.rerank_rank != null)
  const graph = pipeline === 'graph-hybrid' || pipeline === 'graph-hybrid-rerank'
  const recall =
    pipeline === 'page-image-visual'
      ? '按页面图像检索。'
      : pipeline === 'pdf-block-visual'
        ? '综合语义、关键词和页面图像的命中名次。'
        : graph || pipeline === 'structured-hybrid'
          ? '综合语义和关键词的命中名次。'
          : ''
  return (
    <div className="search-coverage">
      <details>
        <summary>
          {coverage &&
            `${coverage.as_of} · ${coverage.document_count} 部制度 · ${coverage.version_count} 个版本 · 去重后 ${coverage.unique_hit_count} 处　`}
          排序与匹配度有何不同？
        </summary>
        <p>
          {recall}
          {graph && '图谱可补入关联条文。'}
          {reranked && '本次使用了精排。'}
          排序还考虑制度时效。匹配度单独衡量每个片段与查询的吻合程度，不是答案正确率。
        </p>
        <p>
          {coverage
            ? '按版本和条号去重，无条号时按片段计。未列出缺口不代表已覆盖全部问题。'
            : '本次结果未提供核对日期与覆盖范围。'}
        </p>
      </details>
      {coverage?.gaps?.map((gap) => (
        <p key={gap} className="search-gap">
          {gap}
        </p>
      ))}
    </div>
  )
}
