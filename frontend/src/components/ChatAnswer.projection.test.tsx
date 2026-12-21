import { readFileSync, readdirSync } from 'node:fs'
import { resolve } from 'node:path'
import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it, vi } from 'vitest'
import type { ChatOutcome } from '../lib/types'
import { answerForTransfer, ChatAnswer, DraftMarkdown } from './ChatAnswer'
import { parseWidgetBlock, stripWidgetBlocksForCopy } from './ChatWidgets'

vi.mock('./RelationGraphPanel', () => ({ RelationGraphPanel: () => null }))

// Quoted text comes from the repository. The envelope simulates a successful
// exact-article checkpoint, not a claim about the actual register or permissions.
function articleQuote(id: string, article: string): ChatOutcome {
  const root = resolve('../data/regulations')
  const file = readdirSync(root).find((name) => name.startsWith(`${id}_`))!
  const [, title, edition] = file.slice(0, -3).split('_')
  const lines = readFileSync(resolve(root, file), 'utf8')
    .replace(/\r\n/g, '\n')
    .split(/(?=^第[一二三四五六七八九十百千零]+条 )/m)
    .find((a) => a.startsWith(article + ' '))!
    .trim()
    .split(/\n+/)
  return {
    answer: `《${title}》${article}原文[1]\n\n> ${lines.join('\n> ')}`,
    verified: { kind: 'article', title: article, metrics: [] },
    citations: [
      {
        kind: 'chunk',
        chunk_id: 1,
        article,
        number: 1,
        chapter: '',
        section: '',
        heading: '',
        page_start: null,
        page_end: null,
        document: { id, title, issuer: null },
        version: {
          id: id + '-fixture',
          validity_status: 'effective',
          effective_date: '2025-01-01',
          source_url: null,
          published_date: null,
          document_number: null,
          version_note: edition,
        },
      },
    ],
    as_of: '2026-12-21',
    status: 'answered',
    evidence_review: { state: 'linked', notes: [] },
    checks: [
      { subject: `${article}原文`, state: 'verified', detail: '仅核对原文。', citations: [1] },
    ],
  }
}

function render(outcome: ChatOutcome, phase: 'checkpoint' | 'history' | 'interrupted') {
  return renderToStaticMarkup(
    <ChatAnswer outcome={outcome} completed={phase === 'history'} live={phase === 'checkpoint'} />,
  )
}

// An unrestricted enumerated-prefix projection would select all ten. Five have
// trailing clauses; two more require conditions in another article.
const candidates = [
  ['B01', '第十二条', 0],
  ['B06', '第九条', 0],
  ['B06', '第十条', 0],
  ['B06', '第十一条', 0],
  ['I01', '第六十八条', 7],
  ['S01', '第十二条', 0],
  ['S01', '第十五条', 0],
  ['S01', '第一百四十六条', 0],
  ['S05', '第三十四条', 8],
  ['S05', '第六十三条', 5],
] as const

it.each(candidates)(
  'projects only a whole, stand-alone mandatory list: %s %s',
  (id, article, count) => {
    const result = articleQuote(id, article)
    expect(result.answer).toMatch(/下列条件：\n> （一）/)
    for (const phase of ['checkpoint', 'history'] as const) {
      const html = render(JSON.parse(JSON.stringify(result)), phase)
      expect(html.match(/type="checkbox"/g) ?? []).toHaveLength(count)
      expect(html).toContain('data-citation-number="1"')
      const text = html.replace(/<[^>]*>/g, '')
      for (const line of result.answer.split('\n> ').slice(2)) {
        expect(text.split(line)).toHaveLength(2)
      }
      if (count) {
        expect(html).toContain('勾选仅记录阅读进度，不代表符合条件')
        expect(html).not.toContain('尚未核验')
        expect(html).not.toContain('<blockquote>')
      } else expect(html).toContain('<blockquote>')
    }
    expect(render(result, 'interrupted')).not.toContain('chat-widget-checklist')
    expect(answerForTransfer(result, true)).toContain(result.answer)
  },
)

it('rejects alternatives, stale versions, partial checks, reordered or missing rows and hidden exceptions', () => {
  const changes: Array<(s: ChatOutcome) => void> = [
    (s) => (s.as_of = undefined),
    (s) => (s.status = 'partial'),
    (s) => (s.checks = undefined),
    (s) => (s.checks![0].citations = [2]),
    (s) => (s.evidence_review!.notes = ['请核对例外']),
    (s) => (s.citations[0].version.expiry_date = s.as_of),
    (s) => (s.answer = s.answer.replace('（二）', '（三）')),
    (s) => (s.answer = s.answer.replace('应当符合', '符合其中任一项即可，必须符合')),
    (s) => (s.answer = s.answer.replace('条件：', '条件之一：')),
    (s) => (s.answer += '\n> 但是，法律另有规定的除外。'),
    (s) => (s.answer = s.answer.replace('条件。', '条件；')),
    (s) => (s.answer += '\n\n本机构已经达标。'),
  ]
  for (const change of changes) {
    const s = articleQuote('S05', '第六十三条')
    change(s)
    expect(render(s, 'checkpoint')).not.toContain('chat-widget-checklist')
    expect(render(s, 'history')).not.toContain('chat-widget-checklist')
  }
})

it('shows the verified article once before done, never for a draft or a rejected metric', () => {
  const s = articleQuote('B02', '第二十六条')
  s.verified!.metrics = [
    ['核心一级资本充足率', '≥5%'],
    ['一级资本充足率', '≥6%'],
    ['资本充足率', '≥8%'],
  ]
  for (const phase of ['checkpoint', 'history'] as const) {
    const html = render(s, phase)
    expect(html.match(/class="chat-metric-card/g)).toHaveLength(3)
    for (const value of ['5%', '6%', '8%']) expect(html.split(value)).toHaveLength(2)
    if (phase === 'checkpoint') {
      expect(html).toContain('本段来源已核对')
      expect(html).not.toMatch(/复制回答|导出 Markdown/)
    }
  }
  const text =
    '**草稿**[1]\n\n```ui:metric-cards\n{"items":[{"label":"伪指标","value":"90%"}]}\n```\n\n```txt\n示例\n```'
  const html = renderToStaticMarkup(
    <ChatAnswer
      live
      completed={false}
      outcome={s}
      previewBody={<DraftMarkdown text={text} caret />}
    />,
  )
  expect(html).toContain('<strong>草稿</strong>')
  expect(html).toContain('示例')
  expect(html).not.toMatch(/chat-citation|伪指标|chat-widget|来源已核对/)
  s.verified!.metrics[0][1] = '>5%'
  expect(render(s, 'checkpoint')).not.toContain('chat-widget-metrics')
})

function fence(kind: string, payload: object) {
  return `\`\`\`ui:${kind}\n${JSON.stringify(payload)}\n\`\`\``
}

it('retains the report year, dates, conditions, version and warnings in copied and exported answers', () => {
  const s = articleQuote('S05', '第六十三条')
  s.answer =
    '核对示例[1]。\n\n' +
    fence('deadline', {
      mode: 'calendar',
      title: '2026 年报告',
      items: [
        { month: '2026年8月', day: '31', title: '中期报告', desc: '上半年结束后2个月内披露' },
        { month: '2027年4月', day: '30', title: '年度报告', desc: '会计年度结束后4个月内披露' },
      ],
    })
  s.evidence_review = { state: 'needs_review', notes: ['仅作日期测算，适用条件另核。'] }
  s.checks = [
    { subject: '适用范围', state: 'insufficient', detail: '缺少适用条件', citations: [1] },
  ]
  const text = answerForTransfer(s, true)
  for (const expected of [
    '2026 年报告',
    '2026年8月31日 中期报告：上半年结束后2个月内披露',
    '2027年4月30日 年度报告：会计年度结束后4个月内披露',
    '适用条件另核',
    '缺少适用条件[1]',
    '核验基准日：2026-12-21',
    '2015年修正',
  ])
    expect(text.split(expected)).toHaveLength(2)
  expect(text).not.toContain('```ui:')
  const interrupted = answerForTransfer(s, false)
  expect(interrupted).toContain('本轮回答未完成')
  expect(interrupted).not.toContain('2027年4月30日')
})

it('exports the same decimal comparisons, scope and original inputs as the simulator', () => {
  const card = fence('calculator', {
    kind: 'solvency',
    unit: '万元',
    inputs: { core: '59.999999999999999', actual: 120, minimum: 100 },
    risk_rating: 'B',
  })
  const text = stripWidgetBlocksForCopy(card)
  expect(text).toContain('万元')
  expect(text).toContain('59.999999999999999')
  expect(text).toContain('风险综合评级 B')
  expect(text).toContain('属于重点核查对象')
  expect(text).toContain('三项偿付能力监管指标均达标')
  expect(text).not.toContain('60.00%')
  const days = fence('calculator', {
    kind: 'overdue_classification',
    inputs: { days: 7, technical: 1 },
  })
  expect(stripWidgetBlocksForCopy(days)).toContain('不能据此确定最终分类')
  expect(stripWidgetBlocksForCopy(days)).not.toContain('正常类')
  expect(
    parseWidgetBlock('ui:calculator', '{"kind":"capital_adequacy","inputs":{"rwa":100}}'),
  ).toBeNull()
  expect(parseWidgetBlock('ui:calculator', '{"kind":"unknown","inputs":{}}')).toBeNull()
})

it('collapses only redundant simulations and retains inputs, comparisons and scope when transferred', () => {
  const s = articleQuote('B02', '第二十六条')
  const table = [
    '| 资本层级 | 试算充足率 | 最低线 | 含储备线 | 缺口（亿元） |',
    '| --- | --- | --- | --- | --- |',
    '| 核心一级 | 6% | 达到5% | 低于7.5% | 15 |',
    '| 一级 | 8% | 达到6% | 低于8.5% | 5 |',
    '| 总资本 | 10% | 达到8% | 低于10.5% | 5 |',
  ].join('\n')
  const calc = fence('calculator', {
    kind: 'capital_adequacy',
    unit: '亿元',
    inputs: { cet1: 60, tier1: 80, total: 100, rwa: 1000 },
    buffer_pct: 2.5,
  })
  s.answer = `**仅作示例。**[1]\n\n${table}\n\n按各级资本净额除以风险加权资产（1000亿元）试算。未确认机构档次。\n\n${calc}`
  s.status = 'partial'
  const html = render(s, 'history')
  expect(html).toContain('<details class="chat-trial-details">')
  expect(html).toContain('chat-widget-calc')
  expect(html.split('<details')[0]).toContain('未确认机构档次')
  const text = answerForTransfer(s, true)
  expect(text).toContain(table)
  expect(text).toContain('核心一级资本净额 60')
  expect(text.match(/\d+(?:\.\d+)?%/g)).toHaveLength(9)
  for (const entry of [
    s.answer.replace('达到5%', '低于5%'),
    s.answer.replace('8.5%', '9%'),
    s.answer.replace('1000亿元', '500亿元'),
    calc,
  ]) {
    expect(render({ ...s, answer: entry }, 'history')).not.toContain('chat-trial-details')
  }
})

it('does not certify an interrupted prefix or repeat the same note in a transfer', () => {
  const s = articleQuote('S05', '第六十三条')
  s.status = 'partial'
  delete s.checks
  delete s.evidence_review
  const html = render(s, 'interrupted')
  expect(html).toContain('回答未完成')
  expect(html).not.toContain('来源已核对')
  s.checks = [
    { state: 'insufficient', subject: '适用范围', detail: '请补充业务类型。', citations: [1] },
  ]
  s.evidence_review = { state: 'needs_review', notes: ['请补充业务类型。'] }
  expect(answerForTransfer(s, true).split('请补充业务类型。')).toHaveLength(2)
})

it('ablation: a prefix or a complete list alone admits additional requirements', () => {
  // Fixed policy labels above are chosen before running the selector. This is
  // a regression panel of enumerations, not an estimate of traffic frequency.
  const flags = candidates.map(([id, article, count]) => {
    const outcome = articleQuote(id, article)
    const [, lead, ...items] = outcome.answer.split('\n> ')
    const prefix = lead.endsWith('下列条件：') && items[0]?.startsWith('（一）')
    const whole =
      prefix &&
      items.every(
        (item, index) =>
          item.startsWith(`（${'一二三四五六七八九'[index]}）`) &&
          item.endsWith(index === items.length - 1 ? '。' : '；'),
      )
    const selected = render(outcome, 'checkpoint').includes('chat-widget-checklist')
    return { prefix, whole, selected, target: count > 0 }
  })
  const counts = (arm: 'prefix' | 'whole' | 'selected') => [
    flags.filter((row) => row[arm] && row.target).length,
    flags.filter((row) => row[arm] && !row.target).length,
  ]
  expect(counts('prefix')).toEqual([3, 7])
  expect(counts('whole')).toEqual([3, 2])
  expect(counts('selected')).toEqual([3, 0])
})
