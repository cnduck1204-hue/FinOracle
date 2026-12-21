// Run via study_funnel.py. Bundle local source only. Archived answers enter as inert props.
import { createRequire } from 'node:module'
import { json } from 'node:stream/consumers'
import assert from 'node:assert/strict'
const req = createRequire(new URL('../../frontend/package.json', import.meta.url))
const { rolldown } = req('rolldown')
const { createElement } = req('react')
const { renderToStaticMarkup } = req('react-dom/server')
async function load(component) {
  const build = await rolldown({
    input: `./src/components/${component}.tsx`,
    platform: 'node',
    transform: { define: { 'import.meta.env': '{}', 'import.meta.hot': 'undefined' } },
    external: (id) => /^(react|react-dom|katex|lucide-react|react-router-dom)(\/|$)/.test(id),
  })
  const { output } = await build.generate({ format: 'cjs', codeSplitting: false })
  const exports = {}
  Function(
    'require',
    'exports',
    output[0].code,
  )((id) => (id.endsWith('.css') ? {} : req(id)), exports)
  await build.close()
  return exports
}
const { ChatAnswer } = await load('ChatAnswer')
const { parseWidgetBlock, matchWidgetCitations, stripWidgetBlocksForCopy } =
  await load('ChatWidgets')
function render(answer, completed) {
  const props = { outcome: { answer, citations: [] }, completed, live: !completed }
  const html = renderToStaticMarkup(createElement(ChatAnswer, props))
  return [...html.matchAll(/class="chat-widget chat-widget-([\w-]+)/g)].map((m) => m[1])
}
function inspect(answer) {
  const blocks = [...answer.matchAll(/^```ui:([\w-]+)\s*\n([\s\S]*?)\n```[ \t]*$/gm)].map(
    ([, kind, raw]) => {
      let data
      try {
        data = JSON.parse(raw)
      } catch {
        return { kind, json: false, parsed: false }
      }
      const spec = parseWidgetBlock('ui:' + kind, raw)
      const rows = (v) =>
        v?.items?.length ?? v?.rows?.length ?? v?.events?.length ?? v?.questions?.length
      return { kind, json: true, parsed: !!spec, before: rows(data), after: rows(spec) }
    },
  )
  return {
    blocks,
    completed: render(answer, true),
    preview: render(answer, false),
    copy_has_fence: stripWidgetBlocksForCopy(answer).includes('```ui:'),
  }
}
const examples = {
  'metric-cards': { items: [{ label: '甲', value: '5%' }] },
  'tier-list': { items: [{ label: '甲', desc: '分档', level: 'warn' }] },
  timeline: { events: [{ date: '2025', title: '施行', status: 'past' }] },
  checklist: { items: [{ text: '核对条件' }] },
  'doc-card': { items: [{ title: '示例' }] },
  'relation-cards': { source: '甲', items: [{ relation: '替代', target: '乙' }] },
  comparison: {
    left_title: '甲',
    right_title: '乙',
    rows: [{ label: '条件', left: '是', right: '否' }],
  },
  layers: { mode: 'hierarchy', items: [{ title: '示例' }] },
  quiz: { questions: [{ question: '一加一', options: ['1', '2'], answer: 1 }] },
  'evidence-matrix': {
    columns: ['甲'],
    rows: [{ dimension: '范围', cells: [{ status: 'missing' }] }],
  },
  chart: { labels: ['甲', '乙'], series: [{ name: '样本', values: [1, 2] }] },
  calculator: {
    kind: 'overdue_classification',
    unit: '天',
    buffer_pct: 0,
    inputs: { days: 91, technical: 0 },
  },
  deadline: { mode: 'span', title: '示例', start_date: '2025-01-01', end_date: '2025-01-02' },
  'version-diff': { items: [{ article: '第一条', old_text: '甲', new_text: '乙' }] },
}
const card = (kind, data) => '```ui:' + kind + '\n' + JSON.stringify(data) + '\n```'
const probes = Object.fromEntries(
  Object.entries(examples).map(([k, v]) => [k, inspect(card(k, v))]),
)
assert.equal(Object.keys(probes).length, 14)
for (const [k, v] of Object.entries(probes)) {
  assert.equal(v.completed.length, 1, k)
  assert.equal(v.blocks[0].parsed, true, k)
}
const bad = {
  broken: '```ui:metric-cards\n{"items":\n```',
  numeric: card('metric-cards', { items: [{ label: '比例', value: 5 }] }),
  partial: card('metric-cards', { items: [{ label: '甲', value: '5%' }, { label: '乙' }] }),
  unclosed: card('metric-cards', examples['metric-cards']).slice(0, -4),
  unknown: card('unknown', {}),
  indented: card('calculator', examples.calculator).replace(/^/gm, '  '),
}
const negatives = Object.fromEntries(
  Object.entries(bad).map(([k, v]) => [k, inspect('正文保留。\n\n' + v)]),
)
assert.equal(negatives.broken.completed.length, 0)
assert.equal(negatives.partial.blocks[0].after, 1)
assert.equal(probes.calculator.preview.length, 0)
const refs = [1, 2].map((number) => ({
  kind: 'chunk',
  number,
  article: '第六条',
  version: { id: String(number) },
  document: { title: '同名制度' },
}))
const cite = (spec) => matchWidgetCitations(spec, refs).map((c) => c.number)
const binding = {
  ambiguous: cite({ type: 'metric-cards', items: [{ label: '第六条', value: '5%' }] }),
  title_only: cite({ type: 'doc-card', items: [{ title: '同名制度' }] }),
}
const archived = (await json(process.stdin)).map(inspect)
console.log(JSON.stringify({ probes, negatives, binding, archived }))
