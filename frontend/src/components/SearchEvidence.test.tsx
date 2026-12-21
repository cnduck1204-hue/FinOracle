import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import type { SearchHit, SearchOutcome } from '../lib/types'
import { MatchDetails, MatchScore, SearchScope } from './SearchEvidence'

const scope: SearchOutcome = {
  query: '示例',
  pipeline: 'structured-hybrid',
  results: [],
  coverage: {
    as_of: '2026-01-02',
    document_count: 1,
    version_count: 2,
    unique_hit_count: 3,
    gaps: [],
  },
}

describe('full-text matching vs ranking', () => {
  it('keeps numbers on each result and quotes the backend explanation verbatim', () => {
    const confidence = {
      score: 96,
      level: 'high' as const,
      reasons: ['制度名称、条号均匹配', '缺少逐路匹配信号'],
    }
    const pill = renderToStaticMarkup(
      <MatchScore confidence={confidence} expanded={false} onToggle={() => {}} />,
    )
    expect(pill).toContain('匹配度 96 · 高')
    expect(pill).toContain('aria-expanded="false"')
    const details = renderToStaticMarkup(<MatchDetails confidence={confidence} />)
    for (const line of [...confidence.reasons, '不是答案正确率', '不决定排序'])
      expect(details).toContain(line)
  })
  it('reports the deduplicated scope, not completeness or a legacy overall score', () => {
    const old = { ...scope, confidence: { score: 99, level: 'high' as const, reasons: ['旧总分'] } }
    const html = renderToStaticMarkup(<SearchScope outcome={old} />)
    for (const text of [
      '2026-01-02',
      '1 部制度',
      '2 个版本',
      '去重后 3 处',
      '语义和关键词',
      '不代表已覆盖',
    ])
      expect(html).toContain(text)
    expect(html).not.toMatch(/精排|图谱|99|旧总分/)
    const legacy = renderToStaticMarkup(<SearchScope outcome={{ ...old, coverage: undefined }} />)
    expect(legacy).toContain('未提供核对日期')
    expect(legacy).not.toContain('99')
  })
  it('distinguishes requested reranking from actual results and exposes missing evidence', () => {
    const a = {
      ...scope,
      pipeline: 'graph-hybrid-rerank',
      coverage: { ...scope.coverage!, gaps: ['未定位到附件二'] },
    }
    const html = renderToStaticMarkup(<SearchScope outcome={a} />)
    expect(html).toContain('图谱')
    expect(html).not.toContain('使用了精排')
    expect(html.indexOf('未定位到附件二')).toBeGreaterThan(html.indexOf('</details>'))
    const withRank = { ...a, results: [{ rerank_rank: 1 } as SearchHit] }
    expect(renderToStaticMarkup(<SearchScope outcome={withRank} />)).toContain('使用了精排')
  })
})
