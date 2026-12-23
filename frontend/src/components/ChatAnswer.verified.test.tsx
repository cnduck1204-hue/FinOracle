import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it, vi } from 'vitest'
import type { ChatOutcome } from '../lib/types'
import { ChatAnswer, buildVerificationRows } from './ChatAnswer'
import { stripWidgetBlocksForCopy } from './ChatWidgets'

vi.mock('./RelationGraphPanel', () => ({ RelationGraphPanel: () => null }))

const original =
  '《样本办法》第三条原文[1]\n\n> 第三条 各项指标的最低要求：\n> （一）甲项不得低于5.25%。\n> （二）乙项不得低于8%。'
function quote(): ChatOutcome {
  return {
    status: 'answered',
    answer: original,
    verified: {
      kind: 'article',
      title: '第三条',
      metrics: [
        ['甲项', '≥5.25%'],
        ['乙项', '≥8%'],
      ],
    },
    evidence_review: { state: 'linked', notes: [] },
    checks: [
      { subject: '第三条原文', state: 'verified', detail: '仅核对条号和引文。', citations: [1] },
    ],
    citations: [
      {
        kind: 'chunk',
        number: 1,
        chunk_id: 11,
        article: '第三条',
        chapter: '',
        heading: '',
        section: '',
        page_start: null,
        page_end: null,
        document: { id: 'doc', title: '样本办法', issuer: null },
        version: {
          id: 'v',
          document_number: null,
          published_date: null,
          version_note: '示例版',
          effective_date: '2025-01-01',
          validity_status: 'effective',
          source_url: null,
        },
      },
    ],
  }
}
function render(outcome: ChatOutcome, completed = true, live = false) {
  return renderToStaticMarkup(<ChatAnswer outcome={outcome} completed={completed} live={live} />)
}
it('presents exact verified floors once and keeps the source-bound copy and export text', () => {
  const result = quote()
  const html = render(result)
  expect(html).toContain('chat-widget-metrics')
  expect(html).toContain('查看完整原文')
  expect(html).toContain('《样本办法》第三条 · 示例版')
  expect(html).toContain('data-citation-number="1"')
  expect(html).toContain('各项指标的最低要求：')
  expect(html.match(/5\.25%/g)).toHaveLength(1)
  expect(html.match(/8%/g)).toHaveLength(1)
  expect(html).toContain('≥5.25%')
  expect(html).not.toContain('不得低于')
  expect(stripWidgetBlocksForCopy(result.answer)).toBe(original)
  expect(render(JSON.parse(JSON.stringify(result)))).toContain('chat-widget-metrics')
  for (const live of [false, true])
    expect(render(result, false, live)).not.toContain('chat-widget-metrics')
})
it('falls back to the full original for stale, inconsistent, mixed or unsupported data', () => {
  const changes: Array<(x: ChatOutcome) => void> = [
    (x) => (x.verified = undefined),
    (x) => x.verified!.metrics.reverse(),
    (x) => (x.verified!.metrics[0][1] = '≥5.2%'),
    (x) => (x.verified!.metrics[0][1] = '>5.25%'),
    (x) => x.verified!.metrics.pop(),
    (x) => (x.verified!.title = '第四条'),
    (x) => (x.verified!.kind = 'status'),
    (x) => (x.answer += '\n\n另有例外。'),
    (x) => (x.status = 'partial'),
    (x) => (x.checks![0].state = 'unchecked'),
    (x) => (x.checks![0].citations = [2]),
    (x) => x.citations.push({ ...x.citations[0], number: 2 }),
    (x) => (x.evidence_review!.state = 'needs_review'),
    (x) => x.evidence_review!.notes.push('版本冲突'),
    (x) => (x.citations[0].version.validity_status = 'unknown'),
    (x) => (x.citations[0].version.expiry_date = '2025-09-01'),
    (x) => (x.as_of = '2024-12-31'),
  ]
  for (const change of changes) {
    const result = quote()
    change(result)
    const html = render(result)
    expect(html).not.toContain('chat-widget-metrics')
    expect(html).toContain('甲项不得低于5.25%')
    expect(html).toContain('data-citation-number="1"')
  }
})
it('styles the original decision table without inserting the optional metric values or dropping scope', () => {
  const result = quote()
  result.verified = {
    kind: 'decision',
    title: '仅比较最低要求',
    metrics: [['甲项', '未用于表格的字段']],
  }
  result.answer =
    '**仅比较最低要求**\n\n| 指标 | 实际值 | 判断条件 | 结果 |\n| --- | ---: | ---: | --- |\n| 甲项 | 5.25% | ≥ 5.25% | 满足 |\n\n按题设；不代表整体达标。\n\n依据：《样本办法》（示例版）第三条[1]。'
  const html = render(result)
  expect(html).toContain('chat-decision')
  expect(html).toContain('不代表整体达标')
  expect(html).not.toContain('未用于表格的字段')
  expect(html.match(/<table/g)).toHaveLength(1)
  result.checks![0].state = 'conflict'
  expect(render(result)).not.toContain('chat-decision')
})
it('groups duplicate checks and repeated unmatched value notes without dropping citations', () => {
  const result = quote()
  const citations = [result.citations[0], { ...result.citations[0], number: 2 }]
  const map = new Map(citations.map((c) => [c.number, c]))
  const rows = buildVerificationRows(
    citations,
    map,
    {
      state: 'needs_review',
      notes: [
        '[1] “61%”未匹配引用或测算结果，请核对数值或推算依据。',
        '[1] “55%”未匹配引用或测算结果，请核对数值或推算依据。',
        '[1] “46%”未匹配引用或测算结果，请核对数值或推算依据。',
      ],
    },
    [
      { subject: '数值与适用条款', state: 'insufficient', detail: '请复核。', citations: [1] },
      { subject: '数值与适用条款', state: 'insufficient', detail: '请复核。', citations: [2] },
    ],
    '2026-12-21',
  )
  const checkRows = rows.filter((r) => r.dimension === '数值与适用条款')
  expect(checkRows).toHaveLength(1)
  expect(checkRows[0].citations).toEqual([1, 2])
  const noteRows = rows.filter((r) => r.dimension === '核对提示')
  expect(noteRows).toHaveLength(1)
  expect(noteRows[0].summary).toBe(
    '“61%”、“55%”、“46%”未匹配引用或测算结果，请核对数值或推算依据。',
  )
  expect(noteRows[0].citations).toEqual([1])
})
