import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { once } from 'node:events'
import { mkdtemp, readdir, rm } from 'node:fs/promises'
import { createServer } from 'node:http'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { createInterface } from 'node:readline'
import { test } from 'node:test'
import { Readable } from 'node:stream'
import { fileURLToPath } from 'node:url'
import { modelToolResult } from './bridge.mjs'

const root = dirname(fileURLToPath(import.meta.url))
const session = '4ea54f11-b976-48a5-be51-c29857d88a04'
const firstTurn = '39b55d57-3059-4f6b-99c8-ad8aeb782ae9'
const secondTurn = '10014efe-03bb-4cc3-9152-eba3c263a558'
const token = 'private-test-token'
const toolName = 'lookup_financial_sample'
const contract = {
  system_prompt: 'FinOracle contract test prompt.',
  tools: [{
    type: 'function',
    function: {
      name: toolName,
      description: 'Read the sample rule.',
      parameters: {
        type: 'object',
        properties: { article: { type: 'string', maxLength: 30 } },
        required: ['article'],
        additionalProperties: false,
      },
    },
  }],
  max_model_calls: 8,
}

test('dsh streams reply deltas, executes tools, and uses the saved conversation projection', async (t) => {
  let truncate = false
  const requests = []
  const provider = createServer(async (req, res) => {
    const body = JSON.parse(await read(req))
    requests.push(body)
    const last = body.messages.at(-1)
    const tool = last.role === 'user'
    res.writeHead(200, { 'content-type': 'text/event-stream' })
    const frame = (delta, finish_reason) => `data: ${JSON.stringify({
      id: 'mock', object: 'chat.completion.chunk', created: 1, model: body.model,
      choices: [{ index: 0, delta, finish_reason }],
      ...(finish_reason && { usage: { prompt_tokens: 40, completion_tokens: 5, total_tokens: 45 } }),
    })}\n\n`
    if (body.thinking?.type === 'enabled') {
      res.write(frame({ role: 'assistant', reasoning_content: 'private-test-reasoning' }, null))
    }
    if (tool) {
      res.write(frame({ role: 'assistant', tool_calls: [{
        index: 0, id: `call_${requests.length}`, type: 'function',
        function: { name: toolName, arguments: '{"article":"第一条"}' },
      }] }, null))
    } else {
      res.write(frame({ role: 'assistant', content: '这里是尚未交付的' }, null))
      res.write(frame({ content: '模型候选。[[e123]]' }, null))
    }
    res.end(frame({}, tool ? 'tool_calls' : truncate ? 'length' : 'stop') + 'data: [DONE]\n\n')
  })
  provider.listen(0, '127.0.0.1')
  await once(provider, 'listening')
  t.after(() => provider.close())
  const home = await mkdtemp(join(tmpdir(), 'finoracle-dsh-test-'))
  t.after(() => rm(home, { recursive: true, force: true }))
  const env = {
    ...process.env,
    DSH_HOME: home,
    DSH_TELEMETRY_DISABLED: '1',
    FINORACLE_DSH_TOKEN: token,
    FINORACLE_DSH_PORT: '0',
    FINORACLE_DSH_HOST: '127.0.0.1',
    DEEPSEEK_API_KEY: 'mock-key',
    CHAT_BASE_URL: `http://127.0.0.1:${provider.address().port}`,
    CHAT_MODEL: 'deepseek-flash',
    CHAT_DSH_CONTEXT_WINDOW: '8192',
  }
  const first = await startHost(t, env)
  const unauthorized = await fetch(`${first.url}/turns`, { method: 'POST', body: '{}' })
  assert.equal(unauthorized.status, 401)
  const evidence = ['第一条', '第二条'].map((article, i) => ({
    id: `e${123 + i}`, article, document_id: session, version_id: firstTurn,
    content: `${article} 须履行义务，但另有规定的除外。`,
  }))
  const events = await collectTurn(await openTurn(first.url, firstTurn, '第一条是什么？'),
    first.url, firstTurn, { evidence })
  const toolMessage = requests[1].messages.find(m => m.role === 'tool')
  assert.deepEqual(JSON.parse(toolMessage.content), modelToolResult(toolName, { evidence }))
  assert.equal(toolMessage.content.split(firstTurn).length - 1, 1)
  assert.deepEqual(
    events.map(({ type, attempt, state }) => [type, attempt ?? null, state ?? null]),
    [
      ['start', 1, null], ['end', 1, 'completed'], ['tool', null, null],
      ['start', 2, null], ['text', null, null], ['text', null, null],
      ['end', 2, 'completed'], ['done', null, null],
    ],
  )
  assert.deepEqual(events.filter((item) => item.type === 'end').map((item) => item.usage?.totalTokens), [45, 45])
  assert.ok(events.some((item) => item.type === 'tool' && item.name === toolName))
  assert.deepEqual(events.filter((item) => item.type === 'text').map((item) => item.text), [
    '这里是尚未交付的', '模型候选。[[e123]]',
  ])
  assert.deepEqual(events.at(-1), { type: 'done', text: '这里是尚未交付的模型候选。[[e123]]' })
  assert.deepEqual(requests[0].tools.map((tool) => tool.function.name), [toolName])
  assert.equal(requests[0].tools[0].function.parameters.properties.article.maxLength, 30)
  assert.ok(requests[0].messages.some((message) =>
    ['system', 'developer'].includes(message.role) && message.content.includes(contract.system_prompt)))
  assert.ok(!requests[0].messages.some((message) => String(message.content).includes('Current working directory')))
  assert.ok(!('dsh_session_log' in requests[0]))
  assert.deepEqual(requests[0].thinking, { type: 'disabled' })
  first.child.kill()
  await once(first.child, 'exit')

  const second = await startHost(t, env)
  const approved = { turn_id: firstTurn, question: '第一条是什么？', answer_excerpt: '这是已经交付的正文。', references: [] }
  const removedContext = '其他会话的旧上下文不再传给模型。'
  const secondEvents = await collectTurn(await openTurn(second.url, secondTurn, '继续追问', {
    request_id: 'trace.followup-1',
    history: [approved],
    references: removedContext,
  }), second.url, secondTurn)
  assert.equal(secondEvents.at(-1).type, 'done')
  assertTimings(secondEvents)
  assert.equal(secondEvents.at(-1).timing.request_id, 'trace.followup-1')
  assert.ok(requests[2].messages.some((message) =>
    message.role === 'user' && message.content.includes('第一条是什么')))
  assert.ok(requests[2].messages.some((message) => String(message.content).includes(approved.answer_excerpt)))
  assert.ok(!requests[2].messages.some((message) => String(message.content).includes('尚未交付的模型候选')))
  assert.ok(!requests[2].messages.some((message) => String(message.content).includes(removedContext)))
  const calls = requests.length
  const removed = await fetch(`${second.url}/review`, {
    method: 'POST', headers,
  })
  assert.equal(removed.status, 404)
  assert.equal(requests.length, calls)

  // Verify JSONL session persistence is disabled (no sessions directory written under DSH_HOME).
  const homeEntries = await readdir(home)
  assert.ok(!homeEntries.includes('sessions'), `unexpected sessions dir in ${homeEntries}`)

  // Verify tools remain available to the native loop even when a tool returns a budget error.
  const budgetId = randomUUID()
  const budgetRes = await openTurn(second.url, budgetId, '汇总已查到的条文')
  const budgetEvents = await collectTurn(budgetRes, second.url, budgetId, { error: 'TOOL_BUDGET_EXHAUSTED' })
  assert.equal(budgetEvents.at(-1).type, 'done')
  assert.equal(requests[calls].tools.length, 1)
  assert.equal(requests[calls + 1].tools.length, 1)

  const bad = await openTurn(second.url, randomUUID(), 'invalid', { contract: { ...contract, think: 'low' } })
  assert.equal(bad.status, 422)
  const riskId = randomUUID()
  const start = requests.length
  const requestId = randomUUID()
  const risk = await openTurn(second.url, riskId, '临界值判断', {
    request_id: requestId, contract: { ...contract, think: true },
  })
  const result = await collectTurn(risk, second.url, riskId)
  assert.equal(result.at(-1).type, 'done')
  assertTimings(result, true)
  assert.equal(result.at(-1).timing.request_id, requestId)
  assert.ok(!JSON.stringify(requests).includes(requestId))
  assert.equal(requests.length, start + 2)
  for (const request of requests.slice(start)) {
    assert.deepEqual(request.thinking, { type: 'enabled' })
    assert.equal(request.reasoning_effort, 'low')
    assert.ok(request.max_tokens > 2048 && request.max_tokens <= 4096)
  }
  assert.ok(requests.at(-1).messages.some(m => m.reasoning_content === 'private-test-reasoning'))
  assert.ok(!JSON.stringify(result).includes('private-test-reasoning'))
  await turn(second.url, randomUUID(), '简单条文查询')
  assert.deepEqual(requests.at(-1).thinking, { type: 'disabled' })
  assert.ok(!JSON.stringify(requests.at(-1)).includes('private-test-reasoning'))

  truncate = true
  const cut = await turn(second.url, randomUUID(), '输出上限')
  assert.equal(cut.at(-1).type, 'done')
  assert.equal(cut.at(-1).truncated, true)
  truncate = false

  // A turn rejected at the request budget still has an attributable partial trace.
  const limitedId = randomUUID()
  const before = requests.length
  const limited = await openTurn(second.url, limitedId, '限制一轮', {
    request_id: 'limited', contract: { ...contract, max_model_calls: 1 },
  })
  const stopped = (await collectTurn(limited, second.url, limitedId)).at(-1)
  assert.equal(requests.length, before + 1)
  assert.equal(stopped.type, 'error')
  assert.equal(stopped.timing.request_id, 'limited')
  assert.equal(stopped.timing.models.length, 1)
  assert.ok(stopped.timing.tools[0].end_ms <= stopped.timing.done_ms)

  // Overlapping sessions on the shared HTTP client must not cross-wire spans.
  await Promise.all([true, false].map(async (think) => {
    const request_id = randomUUID()
    const id = randomUUID()
    const response = await openTurn(second.url, id, '并发测试', {
      request_id, session_id: randomUUID(), contract: { ...contract, think },
    })
    const frames = await collectTurn(response, second.url, id)
    assertTimings(frames, think)
    assert.equal(frames.at(-1).timing.request_id, request_id)
  }))

  // Verify same-session concurrency returns 409 and mid-tool cancellation releases the session.
  const cancelled = await openTurn(second.url, randomUUID(), '停止这一轮')
  const reader = cancelled.body.getReader()
  const decoder = new TextDecoder()
  let wire = ''
  while (!wire.includes('"type":"tool"')) {
    const part = await reader.read()
    assert.ok(!part.done, wire)
    wire += decoder.decode(part.value, { stream: true })
  }
  const concurrent = await openTurn(second.url, randomUUID(), '同会话并发请求')
  assert.equal(concurrent.status, 409)
  await reader.cancel()
  const nextId = randomUUID()
  let next
  for (let remaining = 10; remaining > 0; remaining--) {
    next = await openTurn(second.url, nextId, '停止后可以续问')
    if (next.status !== 409) break
    await new Promise((resolve) => setTimeout(resolve, 20))
  }
  assert.equal((await collectTurn(next, second.url, nextId)).at(-1).type, 'done')
})

function assertTimings(events, thinking = false) {
  const timing = events.at(-1).timing
  assert.ok(timing.encode_ms >= 0 && timing.enqueue_ms >= 0)
  const [a, b] = timing.models
  const [tool] = timing.tools
  assert.equal(tool.id, events.find(event => event.type === 'tool').id)
  assert.deepEqual([a.attempt, tool.attempt, b.attempt], [1, 1, 2])
  assert.equal(a.first_output_ms, a.first_tool_ms)
  assert.equal(b.first_output_ms, b.first_text_ms)
  assert.equal(a.first_text_ms, undefined)
  assert.equal(b.first_tool_ms, undefined)
  assert.equal(a.first_reasoning_ms !== undefined, thinking)
  const stamps = [timing.parsed_ms, timing.init_ms, a.start_ms, a.sent_ms,
    ...(thinking ? [a.first_reasoning_ms] : []), a.first_output_ms, a.end_ms,
    tool.start_ms, tool.end_ms, b.start_ms, b.sent_ms, b.first_output_ms, b.end_ms, timing.done_ms]
  assert.ok(stamps.every((ms, i) => Number.isFinite(ms) && ms >= (stamps[i - 1] ?? 0)), JSON.stringify(timing))
}

async function read(stream) {
  const parts = []
  for await (const part of stream) parts.push(part)
  return Buffer.concat(parts).toString('utf8')
}

async function startHost(t, env) {
  const child = spawn(process.env.DSH_BIN || join(root, 'node_modules/.bin/dsh'), [
    'sdk-minimal', '--patch', join(root, 'profile.yml'),
  ], { cwd: root, env, stdio: ['ignore', 'pipe', 'pipe'] })
  t.after(async () => {
    if (child.exitCode !== null || child.signalCode !== null) return
    const exited = once(child, 'exit')
    child.kill()
    await exited
  })
  let stderr = ''
  child.stderr.on('data', (value) => { stderr += value })
  return await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error(`dsh startup timed out: ${stderr}`)), 10000)
    child.once('error', reject)
    child.once('exit', (code) => {
      clearTimeout(timer)
      reject(new Error(`dsh exited early (${code}): ${stderr}`))
    })
    createInterface({ input: child.stdout }).on('line', (line) => {
      if (!line.startsWith('FinOracle dsh listening on ')) return
      clearTimeout(timer)
      resolve({ child, url: `http://127.0.0.1:${line.split(' ').at(-1)}` })
    })
  })
}

async function turn(base, turnId, question) {
  return await collectTurn(await openTurn(base, turnId, question), base, turnId)
}

const headers = { authorization: `Bearer ${token}`, 'content-type': 'application/json' }

async function openTurn(base, turnId, question, extra = {}) {
  return await fetch(`${base}/turns`, {
    method: 'POST', headers,
    body: JSON.stringify({ session_id: session, turn_id: turnId, question, contract, ...extra }),
  })
}

async function collectTurn(response, base, turnId, toolResult = { evidence: [{ id: 'e123' }] }) {
  assert.equal(response.status, 200)
  const events = []
  for await (const line of createInterface({ input: Readable.fromWeb(response.body) })) {
    const item = JSON.parse(line)
    events.push(item)
    if (item.type === 'tool') {
      const reply = await fetch(`${base}/turns/${turnId}/tools/${item.id}`, {
        method: 'POST', headers,
        body: JSON.stringify(toolResult),
      })
      assert.equal(reply.status, 204)
    }
  }
  return events
}


test('projection is reversible for evidence and never merges versions or hidden prior rows', () => {
  const source = { document_id: session, version_id: firstTurn }
  const rows = [
    { ...source, id: 'e1', article: '第一条', content: '仅限甲，乙除外。', truncated: false },
    { ...source, id: 'e2', article: '第二条', content: '须经批准。', truncated: true },
  ]
  const original = { evidence: rows, evidence_ids: ['e2', 'e1'], remaining_tool_calls: 0 }
  const projected = modelToolResult('get_article', structuredClone(original))
  assert.deepEqual(projected.source_for_all_evidence, source)
  assert.deepEqual(projected.evidence.map(row => ({ ...source, ...row })), rows)
  assert.deepEqual(projected.evidence_ids, original.evidence_ids)
  assert.equal(projected.remaining_tool_calls, 0)
  for (const other of [{ document_id: secondTurn }, { version_id: secondTurn }, { version_id: null }]) {
    const mixed = { evidence: [rows[0], { ...rows[1], ...other }] }
    assert.deepEqual(modelToolResult('search_knowledge', structuredClone(mixed)), mixed)
  }
  for (const partial of [{ evidence_ids: ['e1', 'e3'] }, { version_evidence: rows[0] }]) {
    const mixed = { ...original, ...partial }
    assert.deepEqual(modelToolResult('search_knowledge', structuredClone(mixed)), mixed)
  }
})

test('model does not receive redundant UI; calculator facts and missing-basis warnings remain', () => {
  for (const widget_type of ['ui:calculator', 'ui:deadline']) {
    const facts = {
      inputs: { core: '0.49999999999999999', minimum: 1 }, risk_rating: 'B',
      missing_basis: ['第二条'], summary: '尚缺依据', remaining_tool_calls: 1,
    }
    const widget = { note: '仅为日期测算，适用条件另核。' }
    const raw = { ...facts, widget_type, widget }
    const projected = modelToolResult('calculate_regulatory_ratio', raw)
    assert.deepEqual(projected, { ...facts, calculation_note: widget.note })
    assert.deepEqual(raw, { ...facts, widget_type, widget })
    assert.deepEqual(modelToolResult('other', raw), raw)
    const failure = { ...raw, error: 'NO_ACCESS' }
    assert.deepEqual(modelToolResult('calculate_regulatory_ratio', failure), failure)
  }
})
