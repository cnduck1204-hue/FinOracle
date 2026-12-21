import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'
import { ChatAnswer, answerForTransfer, buildVerificationRows } from './ChatAnswer'

vi.mock('./RelationGraphPanel', () => ({ RelationGraphPanel: () => null }))

const deadline = JSON.stringify({
  mode: 'span',
  title: '日期测算',
  start_date: '2028-01-04',
  end_date: '2038-01-04',
})
const calculator = JSON.stringify({
  kind: 'overdue_classification',
  unit: '天',
  buffer_pct: 0,
  inputs: { days: 91, technical: 0 },
})

function render(answer: string, completed = true, live = false) {
  const props = { outcome: { answer, citations: [] }, completed, live }
  return renderToStaticMarkup(<ChatAnswer {...props} />)
}

describe.each([
  ['deadline', deadline, 'chat-widget-deadline'],
  ['calculator', calculator, 'chat-widget-calc'],
])('calculation widget: %s', (kind, data, selector) => {
  const card = '```ui:' + kind + '\n' + data + '\n```'

  it('keeps the ordinary preview and waits for completion, including interrupted turns', () => {
    const answer = `先说明口径。\n\n${card}`
    for (const live of [true, false]) {
      const html = render(answer, false, live)
      expect(html).toContain('先说明口径。')
      expect(html).not.toContain(selector)
    }
    expect(render(answer)).toContain(selector)
  })

  it('never promotes a Markdown lookalike to a verified card on replay', () => {
    for (const malformed of [
      card.replaceAll('```', '~~~'),
      card.replace('ui:', ' UI:'),
      card.replace('ui:', 'ui&#58;'),
      card.replace(kind, kind + ' more'),
      card.slice(0, -4),
      card.replace(/^/gm, '> '),
    ]) {
      expect(render(malformed), malformed).not.toContain(selector)
    }
  })
})

it('keeps other widget previews interactive', () => {
  const answer = '```ui:metric-cards\n{"items":[{"label":"样本","value":"三组"}]}\n```'
  expect(render(answer, false, true)).toContain('chat-widget-metrics')
})

describe('verification details panel', () => {
  const baseDoc = { id: 'doc-1', title: '示例管理办法', issuer: '金融监管总局' }
  const versionCitation = (validity_status: 'effective' | 'unknown' | 'not_yet_effective') => ({
    kind: 'version' as const,
    number: 1,
    document: baseDoc,
    version: {
      id: 'ver-1',
      document_number: '示例〔2026〕1号',
      version_note: null,
      published_date: '2026-01-01',
      effective_date: validity_status === 'unknown' ? null : '2026-02-01',
      expiry_date: null,
      validity_status,
      validity_checked_at: '2026-12-17',
      source_url: null,
    },
  })

  it('starts collapsed even when there are attention items and builds deduplicated validity rows', () => {
    const citations = [versionCitation('unknown')]
    const review = {
      state: 'needs_review' as const,
      notes: ['[1] 登记状态为“时效待核验”，请核对适用期间。'],
    }
    const html = renderToStaticMarkup(
      <ChatAnswer
        completed
        outcome={{
          answer: '见相关规定[1]。',
          as_of: '2026-12-17',
          citations,
          evidence_review: review,
        }}
      />,
    )
    expect(html).toContain('核验明细 · 1 条依据 · 1 项待核对')
    expect(html).toContain('aria-expanded="false"')
    expect(html).toContain('confidence-medium')
    expect(html).not.toContain('confidence-panel')

    const rows = buildVerificationRows(
      citations,
      new Map([[1, citations[0]]]),
      review,
      [],
      '2026-12-17',
    )
    expect(rows.map((row) => [row.dimension, row.status, row.summary, row.citations])).toEqual([
      ['来源访问', 'pass', '交付时可访问 1 条已发布依据', [1]],
      ['制度时效', 'warn', '含历史、未生效或时效待确认的版本，请核对适用日期', [1]],
      ['语义一致性', 'info', '正文综合表述由大模型生成，关键合规结论请点击依据核对原文', []],
    ])
  })

  it('starts collapsed when all linked evidence has no attention items', () => {
    const html = renderToStaticMarkup(
      <ChatAnswer
        completed
        outcome={{
          answer: '见相关规定[1]。',
          as_of: '2026-12-17',
          citations: [versionCitation('effective')],
          evidence_review: { state: 'linked', notes: [] },
        }}
      />,
    )
    expect(html).toContain('来源已核对 · 1 条依据')
    expect(html).toContain('aria-expanded="false"')
    expect(html).not.toContain('confidence-panel')
  })

  it('starts collapsed on conflict and deduplicates echoed conflict notes while hiding not_applicable', () => {
    const conflictDetail = '标题与正文阈值判断相反'
    const citations = [versionCitation('effective')]
    const checks = [
      { subject: '阈值得分', state: 'conflict' as const, detail: conflictDetail, citations: [1] },
      { subject: '不适用项', state: 'not_applicable' as const, detail: '不应显示', citations: [] },
    ]
    const review = {
      state: 'needs_review' as const,
      notes: [conflictDetail, '请核对专项检查的适用范围。'],
    }
    const html = renderToStaticMarkup(
      <ChatAnswer
        completed
        outcome={{
          answer: '测算结论[1]。',
          as_of: '2026-12-17',
          citations,
          checks,
          evidence_review: review,
        }}
      />,
    )
    expect(html).toContain('confidence-low')
    expect(html).toContain('核验明细 · 1 条依据 · 2 项待核对')
    expect(html).toContain('aria-expanded="false"')
    expect(html).not.toContain('confidence-panel')

    const rows = buildVerificationRows(
      citations,
      new Map([[1, citations[0]]]),
      review,
      checks,
      '2026-12-17',
    )
    expect(rows.filter((row) => row.summary === conflictDetail)).toHaveLength(1)
    expect(rows.some((row) => row.dimension === '阈值得分' && row.status === 'conflict')).toBe(true)
    expect(rows.some((row) => row.summary === '请核对专项检查的适用范围。')).toBe(true)
    expect(rows.some((row) => row.dimension === '不适用项')).toBe(false)
  })

  it('shows pending status while streaming without revealing review alerts', () => {
    const html = renderToStaticMarkup(
      <ChatAnswer
        live
        completed={false}
        outcome={{
          answer: '生成中',
          citations: [versionCitation('unknown')],
          evidence_review: { state: 'needs_review', notes: ['请核对适用范围。'] },
        }}
      />,
    )
    expect(html).toContain('生成中，尚未核验')
    expect(html).not.toContain('依据待核对')
    expect(html).not.toContain('confidence-panel')
  })

  it('keeps only the first inline superscript per citation number while preserving strip, fallback, and transfer markers', () => {
    const citations = [
      versionCitation('effective'),
      {
        ...versionCitation('effective'),
        number: 2,
        version: { ...versionCitation('effective').version, id: 'ver-2' },
      },
      {
        ...versionCitation('effective'),
        number: 3,
        version: { ...versionCitation('effective').version, id: 'ver-3' },
      },
    ]
    const answer =
      '第一句不够 [1]。`arr[1]` 保留字面值。\n\n' +
      '第二段规定。” [1] 本例直接适用。\n\n' +
      '第三段满足 [1]。但应继续履行 [1]。另见 [2]。'
    const outcome = {
      answer,
      as_of: '2026-12-17',
      citations,
      evidence_review: { state: 'linked' as const, notes: [] },
    }
    const html = renderToStaticMarkup(<ChatAnswer completed outcome={outcome} />)
    expect(html.match(/aria-label="查看引用 1"/g)).toHaveLength(1)
    expect(html.match(/aria-label="查看引用 2"/g)).toHaveLength(1)
    expect(html.match(/aria-label="查看引用 3"/g)).toHaveLength(1)
    expect(html).toContain('>1</button>。')
    expect(html).toContain('<code>arr[1]</code>')
    expect(html).toContain('规定。” 本例直接适用。')
    expect(html).toContain('满足。但应继续履行。另见')
    expect(html).toContain('制度依据（3）')
    expect(answerForTransfer(outcome, true)).toContain('满足 [1]。但应继续履行 [1]。另见 [2]。')
  })

  it('downgrades uncited-prose notes to info without turning the pill yellow when it is the only note', () => {
    const citations = [versionCitation('effective')]
    const note = '部分正文未标注制度引用，请单独核对。'
    const review = { state: 'needs_review' as const, notes: [note] }
    const html = renderToStaticMarkup(
      <ChatAnswer
        completed
        outcome={{
          answer: '见相关规定[1]。另有说明。',
          as_of: '2026-12-17',
          citations,
          evidence_review: review,
        }}
      />,
    )
    expect(html).toContain('核验明细 · 1 条依据')
    expect(html).not.toContain('待核对')
    expect(html).not.toContain('confidence-medium')

    const rows = buildVerificationRows(
      citations,
      new Map([[1, citations[0]]]),
      review,
      [],
      '2026-12-17',
    )
    expect(rows.find((row) => row.summary === note)?.status).toBe('info')
  })
})
