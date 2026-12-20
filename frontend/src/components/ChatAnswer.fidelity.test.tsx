import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { ChatAnswer } from './ChatAnswer'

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
