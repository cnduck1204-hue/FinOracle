import { AsyncLocalStorage } from 'node:async_hooks'
import { createHash, randomUUID, timingSafeEqual } from 'node:crypto'
import { channel } from 'node:diagnostics_channel'
import { createServer } from 'node:http'
import { createUserMessage } from '@deepseek-ai/dsh-llm'

export const name = 'finoracle-bridge'
export const inject = ['agents', 'agentLoop', 'systemPrompt', 'tools']

const UUID = /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/
const MAX_BODY_BYTES = 256 * 1024
const model = process.env.CHAT_MODEL || 'deepseek-flash'
const modelRoute = { provider: 'finoracle', model }

function digest(text) {
  return createHash('sha256').update(text).digest()
}

async function readJson(req) {
  let length = 0
  const parts = []
  for await (const chunk of req) {
    length += chunk.length
    if (length > MAX_BODY_BYTES) throw new Error('body limit')
    parts.push(chunk)
  }
  return JSON.parse(Buffer.concat(parts).toString('utf8'))
}

function writeFrame(turn, value) {
  const { res, timing } = turn
  if (res.destroyed || res.writableEnded) return
  const before = performance.now()
  const line = JSON.stringify(value) + '\n'
  const encoded = performance.now()
  res.write(line)
  timing.encode_ms += encoded - before
  timing.enqueue_ms += performance.now() - encoded
}

function userInput(id, content) {
  const message = createUserMessage({ content, source: { kind: 'user' } })
  return { ...message, id }
}

function isContract(value) {
  return value && typeof value.system_prompt === 'string' && value.system_prompt.trim()
    && (value.think === undefined || typeof value.think === 'boolean')
    && Number.isSafeInteger(value.max_model_calls) && value.max_model_calls > 0
    && Array.isArray(value.tools) && value.tools.every((tool) =>
      tool?.type === 'function' && typeof tool.function?.name === 'string'
      && typeof tool.function.description === 'string' && tool.function.parameters?.type === 'object')
}

function isTurn(value) {
  return value && UUID.test(value.turn_id) && UUID.test(value.session_id)
    && typeof value.question === 'string'
    && value.question.trim().length > 0 && value.question.length <= 4000
    && isContract(value.contract)
    && (value.history === undefined || Array.isArray(value.history) && value.history.length <= 12
      && value.history.every((item) => item && UUID.test(item.turn_id)
        && typeof item.question === 'string' && Array.isArray(item.references)))
}

function compactEvidenceRow(row) {
  if (!row || typeof row !== 'object') return row
  const out = {}
  for (const [k, v] of Object.entries(row)) {
    if (v === null) continue
    if (k === 'heading' && (!v || v === row.article)) continue
    out[k] = v
  }
  return out
}

// Only project the model's copy. The API keeps the complete tool receipt for
// verification, rendering and replay. Never coalesce different source versions.
export function modelToolResult(name, result) {
  if (!result || result.error) return result
  if (name === 'calculate_regulatory_ratio'
      && ['ui:calculator', 'ui:deadline'].includes(result.widget_type) && result.widget) {
    const { widget, widget_type, ...facts } = result
    // The span card's scope warning isn't part of the arithmetic fields.
    if (widget.note) facts.calculation_note = widget.note
    result = facts
  }
  const rows = result.evidence
  if (!Array.isArray(rows) || rows.length < 2 || result.version_evidence) return result
  if (result.evidence_ids?.some(id => !rows.some(row => row?.id === id))) return result
  const { document_id, version_id } = rows[0] ?? {}
  if (!UUID.test(document_id) || !UUID.test(version_id)
      || !rows.every(row => row?.document_id === document_id && row.version_id === version_id)) {
    return result
  }
  return {
    ...result,
    source_for_all_evidence: { document_id, version_id },
    evidence: rows.map(({ document_id, version_id, ...row }) => compactEvidenceRow(row)),
  }
}

function configureAgent(ctx, contract, turn) {
  ctx.systemPrompt.section({
    name: 'deployment:persona-prefix',
    order: ctx.systemPrompt.getSectionOrder('DEPLOYMENT_PERSONA_PREFIX'),
    text: contract.system_prompt,
  })
  ctx.tools.restrict({ allow: [] })
  for (const { function: { name, description, parameters } } of contract.tools) {
    ctx.tools.register({
      name,
      description,
      parameters,
      output: {
        schema: {},
        render: (_args, result) => [{ type: 'text', text: JSON.stringify(modelToolResult(name, result)) }],
      },
      async execute(args, { signal }) {
        const id = randomUUID()
        const { promise, resolve, reject } = Promise.withResolvers()
        const abort = () => reject(signal.reason)
        signal.throwIfAborted()
        signal.addEventListener('abort', abort, { once: true })
        const span = { id, attempt: turn.attempts, start_ms: turn.elapsed() }
        turn.timing.tools.push(span)
        turn.pending.set(id, resolve)
        writeFrame(turn, { type: 'tool', id, name, arguments: args })
        try {
          return await promise
        } finally {
          span.end_ms = turn.elapsed()
          signal.removeEventListener('abort', abort)
          turn.pending.delete(id)
        }
      },
    })
  }
}

export function apply(ctx) {
  const token = process.env.FINORACLE_DSH_TOKEN
  if (!token) throw new Error('FINORACLE_DSH_TOKEN is required')
  const authorization = digest(`Bearer ${token}`)
  const activeSessions = new Set()
  const byTurn = new Map()

  // The Harness 'start' frame means stream creation, not a network send. Observe
  // the provider POST without inspecting its headers/body or changing fetch.
  const clocks = new AsyncLocalStorage()
  const requests = new WeakMap()
  const created = channel('undici:request:create')
  const sent = channel('undici:request:bodySent')
  function onCreate({ request }) {
    const clock = clocks.getStore()
    const span = clock?.timing.models.at(-1)
    if (span && span.end_ms === undefined && request.method === 'POST'
        && request.path?.split('?')[0].endsWith('/chat/completions')) {
      requests.set(request, { span, elapsed: clock.elapsed })
    }
  }
  function onSent({ request }) {
    const owner = requests.get(request)
    if (owner) owner.span.sent_ms ??= owner.elapsed()
  }
  created.subscribe(onCreate)
  sent.subscribe(onSent)

  ctx.on('agent/pre-step', async ({ agent }, next) => {
    const turn = byTurn.get(String(agent.session.id))
    if (turn && turn.attempts >= turn.maxModelCalls && !turn.hasFinalMessage) return { kind: 'reject' }
    return await next()
  })
  ctx.on('agent/assistant-stream', ({ agent, frame }) => {
    const turn = byTurn.get(String(agent.session.id))
    if (!turn) return
    if (frame.type === 'start') {
      turn.attempts++
      turn.timing.models.push({ attempt: turn.attempts, start_ms: turn.elapsed() })
      turn.usage = undefined
      turn.interrupted = false
      writeFrame(turn, { type: 'start', attempt: turn.attempts })
    } else if (frame.type === 'end') {
      turn.timing.models.at(-1).end_ms = turn.elapsed()
      const completed = frame.outcome.kind === 'committed'
        && frame.outcome.eventType === 'assistant/message'
      const state = turn.interrupted ? 'interrupted' : completed ? 'completed' : 'failed'
      writeFrame(turn, { type: 'end', attempt: turn.attempts, state, usage: turn.usage })
    } else if (frame.type === 'chunk' && frame.chunk.type === 'usage') {
      const keys = ['inputTokens', 'outputTokens', 'totalTokens', 'cacheReadTokens', 'cacheWriteTokens', 'reasoningTokens']
      turn.usage = Object.fromEntries(keys.filter((key) => Number.isSafeInteger(frame.chunk.usage[key]))
        .map((key) => [key, frame.chunk.usage[key]]))
    } else if (frame.type === 'chunk') {
      const span = turn.timing.models.at(-1)
      const chunk = frame.chunk
      if (chunk.type === 'reasoning-delta' && chunk.text) {
        span.first_reasoning_ms ??= turn.elapsed()
      } else if (chunk.type === 'tool-call-delta') {
        span.first_tool_ms ??= turn.elapsed()
        span.first_output_ms ??= span.first_tool_ms
      } else if (chunk.type === 'text-delta' && chunk.text) {
        if (span.first_text_ms === undefined && chunk.text.trim()) {
          span.first_text_ms = turn.elapsed()
          span.first_output_ms ??= span.first_text_ms
        }
        writeFrame(turn, { type: 'text', text: chunk.text })
      }
    }
  })
  ctx.on('session/event', (session, event) => {
    const turn = byTurn.get(String(session.id))
    if (!turn) return
    if (event.type === 'assistant/message') {
      const content = event.data.message.content
      turn.interrupted = event.data.interrupted === true
      turn.hasFinalMessage = content.every((block) => block.type !== 'tool-call')
      turn.text = content.filter((block) => block.type === 'text').map((block) => block.text).join('')
    } else if (event.type === 'turn/end') {
      turn.reason = event.data.reason.kind
    }
  })

  async function run(req, res) {
    const started = performance.now()
    const elapsed = () => Math.round((performance.now() - started) * 100) / 100
    const data = await readJson(req)
    if (!isTurn(data)) {
      res.writeHead(422).end()
      return
    }
    if (activeSessions.has(data.session_id) || byTurn.has(data.turn_id)) {
      res.writeHead(409).end()
      return
    }
    const timing = { models: [], tools: [], parsed_ms: elapsed(), encode_ms: 0, enqueue_ms: 0 }
    if (typeof data.request_id === 'string' && /^[A-Za-z0-9._-]{1,128}$/.test(data.request_id)) {
      timing.request_id = data.request_id
    }
    function finish(frame) {
      timing.done_ms = elapsed()
      // Old clients and the networkless smoke use the exact legacy shape.
      writeFrame(turn, timing.request_id ? { ...frame, timing } : frame)
    }
    const turn = {
      elapsed, timing,
      res, pending: new Map(), attempts: 0, maxModelCalls: data.contract.max_model_calls,
      hasFinalMessage: false, interrupted: false, text: '', reason: null,
    }
    activeSessions.add(data.session_id)
    byTurn.set(data.turn_id, turn)
    const cancellation = new AbortController()
    let handle
    res.once('close', () => {
      if (!res.writableEnded) {
        cancellation.abort()
        try {
          handle?.agent.cancel({ kind: 'user' })
        } catch (error) {
          console.error('FinOracle dsh cancellation failed', error?.name)
        }
      }
    })
    try {
      res.writeHead(200, { 'content-type': 'application/x-ndjson', 'cache-control': 'no-store' })
      res.flushHeaders()
      // Each ephemeral runtime session sees only the approved business history and this turn's tool results.
      handle = await ctx.agents.create({
        agentOptions: { ...modelRoute, maxTokens: 4096 },
        signal: cancellation.signal,
        setup: (agentCtx) => configureAgent(agentCtx, data.contract, turn),
        sessionId: data.turn_id,
        meta: { cwd: process.cwd() },
      })
      timing.init_ms = elapsed()
      cancellation.signal.throwIfAborted()
      const { agent } = handle
      agent.model.select(data.contract.think ? { ...modelRoute, reasoningEffort: 'low' } : modelRoute)
      const content = []
      if (data.history?.length) {
        content.push({ type: 'text', text: 'FinOracle 本会话已交付的历史，仅作为本轮上下文。\n' + JSON.stringify(data.history) })
      }
      content.push({ type: 'text', text: data.question })
      clocks.run({ timing, elapsed }, () => agent.followup(userInput(data.turn_id, content)))
      await agent.whenIdle()
      if (turn.reason === 'completed') finish({ type: 'done', text: turn.text })
      else if (turn.reason === 'max-tokens' && turn.hasFinalMessage && !turn.interrupted && turn.text.trim()) {
        // Only the API can decide whether a completed, cited prefix is salvageable.
        finish({ type: 'done', truncated: true, text: turn.text })
      } else finish({ type: 'error', code: 'TURN_INCOMPLETE' })
    } catch (error) {
      if (!cancellation.signal.aborted) {
        console.error('FinOracle dsh turn failed', error?.name)
        finish({ type: 'error', code: 'TURN_FAILED' })
      }
    } finally {
      try { await handle?.dispose() } finally {
        byTurn.delete(data.turn_id)
        activeSessions.delete(data.session_id)
        res.end()
      }
    }
  }

  const server = createServer(async (req, res) => {
    try {
      if (!timingSafeEqual(digest(req.headers.authorization ?? ''), authorization)) {
        res.writeHead(401).end()
      } else if (req.method === 'GET' && req.url === '/health') {
        res.writeHead(204).end()
      } else if (req.method === 'POST' && req.url === '/turns') {
        await run(req, res)
      } else {
        const [, resource, turnId, operation, callId, extra] = req.url.split('/')
        const turn = byTurn.get(turnId)
        const finishTool = turn?.pending.get(callId)
        if (req.method !== 'POST' || resource !== 'turns' || operation !== 'tools' || extra !== undefined || !finishTool) {
          res.writeHead(404).end()
          return
        }
        const result = await readJson(req)
        if (!turn.pending.delete(callId)) {
          res.writeHead(409).end()
          return
        }
        finishTool(result)
        res.writeHead(204).end()
      }
    } catch {
      if (!res.headersSent) res.writeHead(400)
      res.end()
    }
  })
  server.listen(Number(process.env.FINORACLE_DSH_PORT ?? 8091), process.env.FINORACLE_DSH_HOST ?? '127.0.0.1', () => {
    console.info('FinOracle dsh listening on', server.address().port)
  })
  ctx.effect(() => () => {
    created.unsubscribe(onCreate)
    sent.unsubscribe(onSent)
    clocks.disable()
    server.closeAllConnections()
    server.close()
  })
}
