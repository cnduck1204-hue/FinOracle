import { expect, it } from 'vitest'
import { readChatStream } from './chat-stream'

const verified = {
  kind: 'article',
  title: '第一条',
  metrics: [
    ['甲项', '≥5%'],
    ['乙项', '≥6%'],
  ],
}
const citations = [{ number: 1, chunk_id: 7, version: { id: 'original' } }]
const paragraph = { text: '正文[1]', citations, verified }
const done = { status: 'answered', answer: paragraph.text, citations, verified }
async function replay(parts: object[], final: object = done) {
  const data =
    parts.map((x) => `event: paragraph\ndata: ${JSON.stringify(x)}\n\n`).join('') +
    `event: done\ndata: ${JSON.stringify(final)}\n\n`
  const messages = []
  for await (const m of readChatStream(new Response(data).body!, new AbortController().signal))
    messages.push(m)
  return messages
}
it('keeps a consistent single verified checkpoint or a standalone restored result', async () => {
  expect(await replay([paragraph])).toEqual([
    { type: 'paragraph', ...paragraph },
    { type: 'done', result: done },
  ])
  expect(await replay([])).toEqual([{ type: 'done', result: done }])
})
it('discards the hint, not the text, for mixed checkpoints or changed version, text or metrics', async () => {
  for (const parts of [
    [paragraph, paragraph],
    [{ ...paragraph, verified: undefined }],
    [{ ...paragraph, text: '别的条文[1]' }],
    [{ ...paragraph, citations: [{ ...citations[0], version: { id: 'other' } }] }],
    [{ ...paragraph, verified: { ...verified, metrics: [] } }],
  ]) {
    const messages = await replay(parts)
    expect(messages.at(-1)).toEqual({
      type: 'done',
      result: { status: done.status, answer: done.answer, citations },
    })
  }
})
