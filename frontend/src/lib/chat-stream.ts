import type {
  ChatAnswerCheck,
  ChatCitation,
  ChatEvidenceReview,
  ChatOutcome,
  ChatParagraph,
  ChatStepState,
  ChatStreamUpdate,
  ChatVerifiedSummary,
} from './types'

type ChatStreamMessage =
  | ChatStreamUpdate
  | { type: 'done'; result: ChatOutcome }
  | { type: 'error'; message: string; code: string; requestId?: string }

function hasCitationTargets(value: unknown): value is ChatCitation[] {
  return (
    Array.isArray(value) &&
    value.every((item: unknown) => {
      if (!item || typeof item !== 'object') return false
      const citation = item as Partial<ChatCitation>
      if (
        typeof citation.number !== 'number' ||
        !Number.isInteger(citation.number) ||
        citation.number < 1
      ) {
        return false
      }
      if (citation.kind === 'version') {
        return typeof citation.version?.id === 'string' && citation.version.id.length > 0
      }
      return (
        (citation.kind === 'chunk' || citation.kind === undefined) &&
        'chunk_id' in citation &&
        typeof citation.chunk_id === 'number' &&
        Number.isInteger(citation.chunk_id) &&
        citation.chunk_id > 0
      )
    })
  )
}

function isStepState(state: unknown): state is ChatStepState {
  return (
    state === 'running' || state === 'completed' || state === 'failed' || state === 'interrupted'
  )
}

export function isChatEvidenceReview(
  value: unknown,
  citations: ChatCitation[],
): value is ChatEvidenceReview {
  if (!value || typeof value !== 'object') return false
  const { state, notes } = value as Partial<ChatEvidenceReview>
  return (
    ((state === 'linked' && citations.length > 0) ||
      state === 'needs_review' ||
      state === 'insufficient') &&
    Array.isArray(notes) &&
    notes.every((item) => typeof item === 'string')
  )
}

export function isIsoDate(value: unknown): value is string {
  if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return false
  const [y, m, d] = value.split('-').map(Number)
  const parsed = new Date(Date.UTC(y, m - 1, d))
  return (
    parsed.getUTCFullYear() === y && parsed.getUTCMonth() === m - 1 && parsed.getUTCDate() === d
  )
}

const ANSWER_CHECK_STATES = new Set([
  'verified',
  'conflict',
  'insufficient',
  'unchecked',
  'not_applicable',
])

export function isChatAnswerChecks(value: unknown): value is ChatAnswerCheck[] {
  return (
    Array.isArray(value) &&
    value.every((item: unknown) => {
      if (!item || typeof item !== 'object') return false
      const check = item as Partial<ChatAnswerCheck>
      return (
        typeof check.subject === 'string' &&
        check.subject.length > 0 &&
        typeof check.state === 'string' &&
        ANSWER_CHECK_STATES.has(check.state) &&
        typeof check.detail === 'string' &&
        Array.isArray(check.citations) &&
        check.citations.every((n) => typeof n === 'number' && Number.isInteger(n) && n > 0)
      )
    })
  )
}

// Optional rendering metadata must never prevent delivery of a valid text answer.
export function isChatVerifiedSummary(value: unknown): value is ChatVerifiedSummary {
  if (!value || typeof value !== 'object') return false
  const { kind, title, metrics } = value as Partial<ChatVerifiedSummary>
  const shortText = (s: unknown) =>
    typeof s === 'string' && s.length <= 160 && !!s.trim() && !/[\r\n]/.test(s)
  return (
    (kind === 'article' || kind === 'decision' || kind === 'status') &&
    shortText(title) &&
    Array.isArray(metrics) &&
    metrics.length <= 4 &&
    metrics.every((pair) => Array.isArray(pair) && pair.length === 2 && pair.every(shortText)) &&
    new Set(metrics.map(([label]) => label)).size === metrics.length
  )
}

function parseMessage(
  event: string,
  data: string,
  sessionId?: string,
): ChatStreamMessage | undefined {
  if (
    ![
      'turn',
      'progress',
      'model',
      'tool',
      'answer_delta',
      'card_placeholder',
      'tool_preview',
      'paragraph',
      'done',
      'error',
    ].includes(event)
  )
    return
  const payload = JSON.parse(data) as Record<string, unknown> | null
  if (!payload || typeof payload !== 'object') throw new TypeError('Invalid SSE payload')

  switch (event) {
    case 'turn':
      if (sessionId && payload.session_id !== undefined && payload.session_id !== sessionId) {
        throw new TypeError('Unexpected SSE session')
      }
      if (typeof payload.turn_id === 'string' && payload.turn_id) {
        return { type: 'turn', turn_id: payload.turn_id }
      }
      break
    case 'progress':
      if (payload.stage === 'retrieving' || payload.stage === 'generating') {
        return { type: 'progress', stage: payload.stage }
      }
      break
    case 'model': {
      const { attempt, state } = payload
      if (
        typeof attempt === 'number' &&
        Number.isSafeInteger(attempt) &&
        attempt > 0 &&
        isStepState(state)
      ) {
        return { type: 'model', step: { attempt, state } }
      }
      break
    }
    case 'tool': {
      const { id, tool, state, target, summary } = payload
      if (
        typeof id === 'string' &&
        id &&
        (tool === 'search_knowledge' ||
          tool === 'get_article' ||
          tool === 'get_document_status' ||
          tool === 'get_related_documents' ||
          tool === 'compare_document_versions' ||
          tool === 'calculate_regulatory_ratio' ||
          tool === 'get_document_outline' ||
          tool === 'reuse_answer_evidence') &&
        isStepState(state) &&
        (target == null || typeof target === 'string') &&
        (summary == null || typeof summary === 'string')
      ) {
        return { type: 'tool', step: { id, tool, state, target, summary } }
      }
      break
    }
    case 'answer_delta':
      if (typeof payload.text === 'string' && payload.text) {
        return { type: 'answer_delta', text: payload.text }
      }
      break
    case 'card_placeholder':
      if (
        payload.kind === null ||
        (typeof payload.kind === 'string' && /^ui:[a-z0-9_-]{1,32}$/i.test(payload.kind))
      ) {
        return {
          type: 'card_placeholder',
          kind: payload.kind ? payload.kind.toLowerCase() : null,
        }
      }
      break
    case 'tool_preview':
      if (
        typeof payload.tool_id === 'string' &&
        payload.tool_id &&
        (payload.kind === 'ui:version-diff' ||
          payload.kind === 'ui:calculator' ||
          payload.kind === 'ui:deadline') &&
        (payload.spec === null ||
          (payload.spec !== undefined &&
            typeof payload.spec === 'object' &&
            !Array.isArray(payload.spec)))
      ) {
        return {
          type: 'tool_preview',
          tool_id: payload.tool_id,
          kind: payload.kind,
          spec: payload.spec as Record<string, unknown> | null,
        }
      }
      break
    case 'paragraph': {
      const { text, citations, verified, status, as_of, checks, evidence_review } = payload
      if (typeof text !== 'string' || !hasCitationTargets(citations)) break
      const paragraph: ChatParagraph = { type: 'paragraph', text, citations }
      if (!isChatVerifiedSummary(verified)) return paragraph
      paragraph.verified = verified
      // Legacy frames have no review. A malformed or incomplete optional review
      // cannot promote them or prevent the ordinary text checkpoint arriving.
      if (
        status === 'answered' &&
        isIsoDate(as_of) &&
        isChatEvidenceReview(evidence_review, citations) &&
        evidence_review.state === 'linked' &&
        !evidence_review.notes.length &&
        isChatAnswerChecks(checks) &&
        checks.length &&
        checks.every(
          (check) =>
            check.state === 'verified' &&
            check.citations.length &&
            check.citations.every((n) => citations.some((c) => c.number === n)),
        )
      )
        return { ...paragraph, status, as_of, checks, evidence_review }
      return paragraph
    }
    case 'done': {
      const { status, answer, citations, turn_id, as_of, checks, evidence_review } = payload
      if (
        (status === 'answered' || status === 'partial' || status === 'insufficient_evidence') &&
        typeof answer === 'string' &&
        hasCitationTargets(citations) &&
        (turn_id === undefined || (typeof turn_id === 'string' && turn_id)) &&
        (as_of == null || isIsoDate(as_of)) &&
        (checks == null || isChatAnswerChecks(checks)) &&
        (evidence_review == null || isChatEvidenceReview(evidence_review, citations))
      ) {
        return {
          type: 'done',
          result: {
            status,
            answer,
            citations,
            ...(turn_id && { turn_id }),
            ...(isChatVerifiedSummary(payload.verified) && { verified: payload.verified }),
            ...(as_of != null && { as_of }),
            ...(checks != null && { checks }),
            ...(evidence_review != null && { evidence_review }),
          },
        }
      }
      break
    }
    case 'error':
      if (typeof payload.message === 'string' && typeof payload.code === 'string') {
        return {
          type: 'error',
          message: payload.message,
          code: payload.code,
          requestId: typeof payload.request_id === 'string' ? payload.request_id : undefined,
        }
      }
  }
  throw new TypeError(`Invalid ${event} event`)
}

// Keep the pending view separate from the durable partial answer. Only done can
// complete a turn; a later paragraph invalidates a single-block projection.
export function appendChatParagraph(previous: ChatOutcome | null, paragraph: ChatParagraph) {
  const { text, citations, verified, status, as_of, checks, evidence_review } = paragraph
  const result: ChatOutcome = {
    status: 'partial',
    answer: previous ? `${previous.answer}\n\n${text}` : text,
    citations: [...(previous?.citations ?? []), ...citations],
    ...(!previous && verified && { verified }),
  }
  const reviewed: ChatOutcome | undefined =
    !previous && status === 'answered'
      ? { ...result, status, as_of, checks, evidence_review }
      : undefined
  return { result, reviewed }
}

export async function* readChatStream(
  body: ReadableStream<Uint8Array>,
  signal: AbortSignal,
  sessionId?: string,
): AsyncGenerator<ChatStreamMessage> {
  const reader = body.getReader()
  const decoder = new TextDecoder('utf-8', { fatal: true })
  let pending = ''
  let trailingCR = false
  let numbered: boolean | undefined
  let revision = 0
  let turnId: string | undefined
  let paragraph: ChatParagraph | null | undefined
  // An idle body may not propagate the fetch abort (e.g. a wrapped stream).
  // Cancel the pending read as well as checking the signal between frames.
  const cancel = () => void reader.cancel().catch(() => undefined)
  signal.addEventListener('abort', cancel, { once: true })
  try {
    while (true) {
      signal.throwIfAborted()
      const { value, done } = await reader.read()
      signal.throwIfAborted()
      if (done) return
      let text = decoder.decode(value, { stream: true })
      if (!text) continue
      if (trailingCR && text.startsWith('\n')) text = text.slice(1)
      trailingCR = text.endsWith('\r')
      pending += text.replace(/\r\n?/g, '\n')

      const frames = pending.split('\n\n')
      pending = frames.pop() ?? ''
      for (const frame of frames) {
        let event = ''
        let id: string | undefined
        const data: string[] = []
        for (const line of frame.split('\n')) {
          const separator = line.indexOf(':')
          const field = separator < 0 ? line : line.slice(0, separator)
          const value = separator < 0 ? '' : line.slice(separator + 1).replace(/^ /, '')
          if (field === 'event') event = value
          if (field === 'id') id = value
          if (field === 'data') data.push(value)
        }
        if (!event || data.length === 0) continue

        numbered ??= id !== undefined
        revision += 1
        if (numbered ? id !== String(revision) : id !== undefined) {
          throw new TypeError('Unexpected SSE revision')
        }
        const message = parseMessage(event, data.join('\n'), sessionId)
        if (!message) continue
        if (message.type === 'turn') {
          if (revision !== 1) throw new TypeError('Unexpected SSE turn')
          turnId = message.turn_id
        } else if (message.type === 'done' && turnId !== undefined) {
          const completedId = message.result.turn_id
          if ((numbered || completedId !== undefined) && completedId !== turnId) {
            throw new TypeError('SSE turn changed before completion')
          }
        }
        // Only a single, unchanged checkpoint can describe the whole answer.
        // A restored turn may send done alone, which carries its own summary.
        if (message.type === 'paragraph') {
          paragraph = paragraph === undefined ? message : null
        } else if (message.type === 'done' && message.result.verified && paragraph !== undefined) {
          if (
            !paragraph ||
            paragraph.text !== message.result.answer ||
            JSON.stringify(paragraph.citations) !== JSON.stringify(message.result.citations) ||
            JSON.stringify(paragraph.verified) !== JSON.stringify(message.result.verified) ||
            (paragraph.status === 'answered' &&
              (paragraph.status !== message.result.status ||
                paragraph.as_of !== message.result.as_of ||
                JSON.stringify(paragraph.checks) !== JSON.stringify(message.result.checks) ||
                JSON.stringify(paragraph.evidence_review) !==
                  JSON.stringify(message.result.evidence_review)))
          ) {
            delete message.result.verified
          }
        }
        signal.throwIfAborted()
        yield message
      }
    }
  } finally {
    signal.removeEventListener('abort', cancel)
    cancel()
    reader.releaseLock()
  }
}
