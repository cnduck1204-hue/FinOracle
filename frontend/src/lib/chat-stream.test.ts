import { expect, it, vi } from 'vitest'
import { appendChatParagraph, readChatStream } from './chat-stream'
import type { ChatParagraph } from './types'

const verified = { kind: 'article', title: '第六条', metrics: [] }
const review = {
  verified,
  status: 'answered',
  as_of: '2026-12-21',
  checks: [{ subject: '第六条原文', state: 'verified', detail: '已核对条号。', citations: [1] }],
  evidence_review: { state: 'linked', notes: [] },
}
const citations = [{ number: 1, chunk_id: 7 }]
const part = { text: '第六条原文[1]', citations, ...review }
const final = { answer: part.text, citations, ...review, turn_id: 't' }
const start = { session_id: 's', turn_id: 't' }

function read(...events: [string, object][]) {
  const sse = events
    .map(([event, data], i) => `id: ${i + 1}\nevent: ${event}\ndata: ${JSON.stringify(data)}\n\n`)
    .join('')
  return readChatStream(new Response(sse).body!, new AbortController().signal, 's')
}

it('keeps the reviewed paragraph separate from the partial stored on interruption', async () => {
  const stream = read(['turn', start], ['paragraph', part], ['done', final])
  await stream.next()
  const first = (await stream.next()).value as ChatParagraph
  expect(first).toEqual({ ...part, type: 'paragraph' })
  const { result, reviewed } = appendChatParagraph(null, first)
  expect(reviewed).toEqual({ ...review, answer: part.text, citations })
  expect(result).toEqual({ status: 'partial', verified, answer: part.text, citations })
  expect(appendChatParagraph(result, { type: 'paragraph', text: '例外', citations: [] })).toEqual({
    result: { status: 'partial', answer: `${part.text}\n\n例外`, citations },
    reviewed: undefined,
  })
  expect((await stream.next()).value).toEqual({ type: 'done', result: final })
  await stream.return(undefined)
})

it('never promotes a draft, incomplete check, broken reference, warning or malformed date', async () => {
  for (const change of [
    { status: 'partial' },
    { as_of: '2026-02-29' },
    { as_of: undefined },
    { checks: [] },
    { checks: [{ ...review.checks[0], state: 'unchecked' }] },
    { checks: [{ ...review.checks[0], citations: [2] }] },
    { evidence_review: { state: 'linked', notes: ['仍需复核'] } },
    { evidence_review: { state: 'needs_review', notes: [] } },
    { verified: undefined },
  ]) {
    const messages = read(['answer_delta', part], ['paragraph', { ...part, ...change }])
    expect((await messages.next()).value).toEqual({ type: 'answer_delta', text: part.text })
    const message = (await messages.next()).value as ChatParagraph
    expect(message.text).toBe(part.text)
    expect(appendChatParagraph(null, message).reviewed).toBeUndefined()
    await messages.return(undefined)
  }
})

it('withdraws the summary on changed review data without losing final warnings or text', async () => {
  for (const change of [
    { as_of: '2026-12-22' },
    { checks: [{ ...review.checks[0], state: 'conflict' }] },
    { evidence_review: { state: 'needs_review', notes: ['终态新增核验提示'] } },
  ]) {
    const stream = read(['turn', start], ['paragraph', part], ['done', { ...final, ...change }])
    await stream.next()
    await stream.next()
    const terminal = (await stream.next()).value
    expect(terminal).toMatchObject({
      type: 'done',
      result: { answer: final.answer, citations, ...change },
    })
    expect(terminal).not.toHaveProperty('result.verified')
    await stream.return(undefined)
  }
})

it('rejects a turn from another session before displaying any of its bytes', async () => {
  const stream = read(['turn', { ...start, session_id: 'wrong' }], ['answer_delta', part])
  await expect(stream.next()).rejects.toThrow('Unexpected SSE session')
})

it('cancels even when a wrapped response body is blocked on the next read', async () => {
  const cancel = vi.fn()
  const body = new ReadableStream<Uint8Array>({ cancel })
  const request = new AbortController()
  const next = readChatStream(body, request.signal).next()
  expect(body.locked).toBe(true)
  request.abort()
  await expect(next).rejects.toMatchObject({ name: 'AbortError' })
  expect(cancel).toHaveBeenCalledOnce()
  expect(body.locked).toBe(false)
})

it('parses ephemeral card_placeholder frames safely and rejects invalid kinds', async () => {
  const stream = read(
    ['card_placeholder', { kind: 'UI:Chart' }],
    ['card_placeholder', { kind: null }],
  )
  expect((await stream.next()).value).toEqual({ type: 'card_placeholder', kind: 'ui:chart' })
  expect((await stream.next()).value).toEqual({ type: 'card_placeholder', kind: null })
  await stream.return(undefined)

  const bad = read(['card_placeholder', { kind: 'bad-kind' }])
  await expect(bad.next()).rejects.toThrow('Invalid card_placeholder event')
})

it('parses ephemeral tool_preview frames and rejects invalid kinds', async () => {
  const spec = {
    kind: 'overdue_classification',
    unit: '天',
    buffer_pct: 0,
    inputs: { days: 95, technical: 0 },
  }
  const stream = read(
    ['tool_preview', { tool_id: 't1', kind: 'ui:calculator', spec }],
    ['tool_preview', { tool_id: 't1', kind: 'ui:calculator', spec: null }],
  )
  expect((await stream.next()).value).toEqual({
    type: 'tool_preview',
    tool_id: 't1',
    kind: 'ui:calculator',
    spec,
  })
  expect((await stream.next()).value).toEqual({
    type: 'tool_preview',
    tool_id: 't1',
    kind: 'ui:calculator',
    spec: null,
  })
  await stream.return(undefined)

  const bad = read(['tool_preview', { tool_id: 't1', kind: 'ui:chart', spec }])
  await expect(bad.next()).rejects.toThrow('Invalid tool_preview event')
})
