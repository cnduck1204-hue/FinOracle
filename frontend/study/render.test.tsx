import { readFileSync, writeFileSync } from 'node:fs'
import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router-dom'
import { it, expect } from 'vitest'
import { ChatAnswer } from '../src/components/ChatAnswer'
import {
  stripWidgetBlocksForCopy,
  parseWidgetBlock,
  computeCapitalAdequacy,
} from '../src/components/ChatWidgets'
import { readChatStream } from '../src/lib/chat-stream'
import type { ChatAnswerContent } from '../src/lib/types'
import {
  approved,
  cases,
  client,
  failures,
  items,
  modes,
  plan,
  reference,
  validProjection,
} from './cases'
import fixed from './fixed.json'

function render(outcome: ChatAnswerContent, live = false, completed = !live) {
  return renderToStaticMarkup(
    <MemoryRouter>
      <ChatAnswer outcome={outcome} live={live} completed={completed} />
    </MemoryRouter>,
  )
}
const core = [
  '系统重要性银行还应满足附加',
  '同时',
  '不重召本身不违反',
  '空白不等于零',
  '恰好360天不是超过360天',
  '不得向任何单位和个人提供担保',
  '不能据此确定罚款金额',
  '附加要求',
  '2020年适用',
  '缺0.6亿元',
  '需补0.2个百分点',
  '需补0.2个百分点',
]
const requirements = Object.fromEntries(
  [
    'LEV',
    'SOL',
    'H08',
    'H09',
    'H10',
    'H11',
    'GAP',
    'ULT-QA-18',
    'ULT-QA-15',
    'H01',
    'H04',
    'FOLLOW',
  ].map((id, i) => [id, core[i]]),
)
const hasCard = (html: string) => /chat-widget-(metrics|calc)/.test(html)
const readable = (html: string) => html.replace(/<[^>]+>/g, '').replace(/\s/g, '')
it('runs the actual ChatAnswer and replay/copy path for every frozen example', async () => {
  const rows = []
  for (const id of cases)
    for (const mode of modes) {
      const { final, paragraph, draft, metric, calc } = plan(id, mode)
      const html = render(final),
        text = readable(html),
        copy = stripWidgetBlocksForCopy(final.answer)
      const replay = render(JSON.parse(JSON.stringify(final)))
      expect(readable(replay)).toEqual(text)
      const refs = final.citations
      expect(refs.length).toBeGreaterThan(0)
      for (const c of refs) {
        expect(html).toContain(`data-citation-number="${c.number}"`)
        expect(copy).toContain(`[${c.number}]`)
        if (c.kind === 'version') throw Error('chunk expected')
        const source = await client.getChatReference(c.chunk_id)
        expect(source.article).toEqual(c.article)
        expect(source.version.id).toBe(c.version.id)
        expect(source.content).not.toBe('')
      }
      expect(hasCard(html), `${id}/${mode}`).toBe((metric && mode !== 'A') || calc)
      expect(copy).not.toContain('```ui:')
      if (requirements[id]) {
        expect(text).toContain(requirements[id])
        expect(copy).toContain(requirements[id])
      }
      if (id === 'OBS') {
        expect(final.evidence_review?.state).toBe('needs_review')
        expect(html).toContain('待核对')
      }
      if (metric)
        for (const { label, value } of items) {
          for (const target of [text, readable(copy)])
            expect(target.replaceAll(/[|：]/g, '').replaceAll('不得低于', '≥')).toContain(
              label + value.replace(' ', ''),
            )
          expect(text.split(value.slice(2))).toHaveLength(2)
        }
      rows.push({
        id,
        mode,
        observed: id === 'OBS',
        widgetTarget: metric || calc,
        rendered: hasCard(html),
        paragraphWidget: hasCard(render(paragraph, true)),
        references: refs.length,
        requiredPhrase: requirements[id] ?? null,
        copyLength: copy.length,
        answerChars: final.answer.length,
        draftChars: draft.length,
        firstPercentOffset: metric ? text.indexOf('%') : null,
      })
    }
  if (process.env.STUDY_EXPORT === '1')
    writeFileSync(
      new URL('../../docs/finoracle-study/ui-render.json', import.meta.url),
      JSON.stringify(rows, null, 2) + '\n',
    )
})
it('refuses a projection for a malformed or mismatched secondary view without losing text', () => {
  for (const failure of failures.slice(1)) {
    const p = plan('MIN', 'D', failure)
    expect(hasCard(render(p.final))).toBe(false)
    expect(p.final.answer).toBe(approved)
    expect(!!p.notice).toBe(failure !== 'no-intent')
  }
  const payload = JSON.stringify({ items }),
    refs = plan('MIN', 'C').final.citations,
    src = reference('B02-26')
  expect(validProjection(approved, refs, src, payload)).toBe(true)
  for (const text of [
    approved.replace('5%', '6%'),
    approved.replace('不得低于', '必须高于'),
    approved + '无需其他资本要求。',
  ])
    expect(validProjection(text, refs, src, payload)).toBe(false)
  expect(validProjection(approved, [...refs, ...refs], src, payload)).toBe(false)
  expect(
    validProjection(approved, refs, { ...src, content: src.content.replace('5%', '6%') }, payload),
  ).toBe(false)
  expect(
    validProjection(approved, refs, src, payload.replace('"items":', '"items":[],"items":')),
  ).toBe(false)
  expect(hasCard(render(plan('MIN', 'D', 'ok', true).final))).toBe(false)
  expect(hasCard(render(plan('MIN', 'C', 'no-intent').final))).toBe(true)
})
it('documents baseline loss when a malformed card is the only copy of a value', () => {
  const partial = JSON.stringify({ items: [items[0], { label: items[1].label }, items[2]] })
  const parsed = parseWidgetBlock('ui:metric-cards', partial)
  expect(parsed?.type === 'metric-cards' && parsed.items.length).toBe(2)
  const broken = plan('MIN', 'B').final
  broken.answer = broken.answer.replace(']}\n```', ']\n```')
  expect(hasCard(render(broken))).toBe(false)
  expect(stripWidgetBlocksForCopy(broken.answer)).not.toContain('5%')
})
it('checks real calculator against deterministic tool, never promotes preview or interrupted calculation', () => {
  const { final } = plan('ULT-QA-18', 'D')
  const { inputs, buffer_pct } = fixed.calc.widget
  const result = computeCapitalAdequacy(inputs, buffer_pct)
  expect(result.allBuf).toBe(fixed.calc.meets_with_buffer)
  expect(result.allMin).toBe(fixed.calc.meets_minimum)
  expect(result.rows.map((r) => r.label)).toEqual(fixed.calc.metrics.map((m) => m.label))
  for (const live of [true, false]) expect(hasCard(render(final, live, false))).toBe(false)
  expect(hasCard(render(final))).toBe(true)
})
it('retains optional verified hints in both updated SSE events; no transport', async () => {
  const { answer, citations } = plan('MIN', 'D', 'ok', true).final
  const verified = {
    kind: 'article',
    title: '第二十六条',
    metrics: items.map((i) => [i.label, i.value.replace(' ', '')]),
  }
  const raw = `event: paragraph\ndata: ${JSON.stringify({ text: answer, citations, verified })}\n\nevent: done\ndata: ${JSON.stringify({ answer, citations, status: 'answered', verified })}\n\n`
  const messages = []
  for await (const m of readChatStream(new Response(raw).body!, new AbortController().signal))
    messages.push(m)
  expect(messages).toEqual([
    { type: 'paragraph', text: answer, citations, verified },
    { type: 'done', result: { status: 'answered', answer, citations, verified } },
  ])
})

it('replays the actual perf-min checkpoint, checks preserved hints against the legacy view and offline projection', async () => {
  const { default: record } = await import('../../docs/finoracle-study/perf-min.json')
  const { createHash } = await import('node:crypto')
  const { projectQuote } = await import('./cases')
  const digest = createHash('sha256')
    .update(reference('B02-26').content.normalize('NFKC').replace(/\s/g, ''))
    .digest('hex')
  expect(digest).toBe(record.sha256)
  const { paragraph, done } = record
  const raw = `event: paragraph\ndata: ${JSON.stringify(paragraph)}\n\nevent: done\ndata: ${JSON.stringify(done)}\n\n`
  const events = []
  for await (const m of readChatStream(new Response(raw).body!, new AbortController().signal))
    events.push(m)
  expect(events).toHaveLength(2)
  expect(events[0]).toHaveProperty('verified', paragraph.verified)
  expect(events[1]).toHaveProperty('result.verified', done.verified)
  const last = events[1]
  if (last.type !== 'done') throw Error('missing done')
  const ui = projectQuote(record)
  if (!ui) throw Error('Expected verified view')
  // Baseline UI report predates forwarding verified metadata. Simulate the
  // legacy reader separately; the production reader now keeps both hints.
  expect(hasCard(render({ ...last.result, verified: undefined }))).toBe(false)
  expect(hasCard(render(last.result))).toBe(true)
  expect(render(last.result)).toContain('查看完整原文')
  expect(hasCard(render(ui))).toBe(true)
  expect(ui.citations).toEqual(done.citations)
  expect(ui.checks).toEqual(done.checks)
  const copy = stripWidgetBlocksForCopy(ui.answer)
  for (const token of ['第二十六条', '2023年发布', '[1]', '≥ 5%', '≥ 6%', '≥ 8%', '不能据此'])
    expect(copy).toContain(token)
  for (const mutate of [
    (x: typeof record) => x.done.verified.metrics.reverse(),
    (x: typeof record) => (x.done.checks[0].state = 'unchecked'),
    (x: typeof record) => (x.done.answer += '另需达到9%'),
    (x: typeof record) => (x.paragraph.citations[0].version.id = 'other'),
    (x: typeof record) => (x.done.evidence_review.state = 'needs_review'),
    (x: typeof record) => (x.question += '罚款多少？'),
  ]) {
    const copy = structuredClone(record)
    mutate(copy)
    expect(projectQuote(copy)).toBeNull()
  }
})

it('separates joint-series eligibility from rendering: compressed rows have no version ids', async () => {
  const { default: record } = await import('../../docs/finoracle-study/perf-min.json')
  const records = readFileSync(
    new URL('../../docs/finoracle-study/joint-series.jsonl', import.meta.url),
    'utf8',
  )
    .trim()
    .split('\n')
    .map((line) => JSON.parse(line))
  expect(records).toHaveLength(18)
  for (const arm of ['R', 'F', 'Q']) {
    const rows = records.filter((x) => x.arm === arm)
    expect(rows).toHaveLength(6)
    for (const x of rows) {
      if (arm !== 'Q') {
        expect(x.metrics).toBeNull()
        continue
      }
      expect(x.citations).toEqual(['第二十六条'])
      expect(x.answer).toBe(record.done.answer)
      expect(x.metrics).toEqual(record.done.verified.metrics)
      expect(x.checks).toEqual(record.done.checks)
      expect(x.review).toEqual(record.done.evidence_review)
    }
  }
})
