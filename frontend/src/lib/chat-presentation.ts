import {
  isChatAnswerChecks,
  isChatEvidenceReview,
  isChatVerifiedSummary,
  isIsoDate,
} from './chat-stream'
import type { ChatAnswerContent } from './types'

// A summary is a display hint from the deterministic route, not evidence in its
// own right. Only replace a complete, recognisable rendering of the same facts.
export function verifiedView(outcome: ChatAnswerContent) {
  const { verified, answer, citations, checks, evidence_review: review, as_of: asOf } = outcome
  if (
    !isChatVerifiedSummary(verified) ||
    verified.kind === 'status' ||
    !('status' in outcome) ||
    outcome.status !== 'answered' ||
    !isChatEvidenceReview(review, citations) ||
    review.state !== 'linked' ||
    review.notes.length ||
    !isChatAnswerChecks(checks) ||
    !checks.length ||
    (asOf != null && !isIsoDate(asOf))
  )
    return null

  const first = citations[0]
  if (!first?.document?.title || !first.document.id || !first.version?.id) return null
  const refs = new Set(citations.map((c) => c.number))
  if (
    refs.size !== citations.length ||
    citations.some(
      (c) =>
        c.kind !== 'chunk' ||
        !Number.isSafeInteger(c.chunk_id) ||
        c.chunk_id < 1 ||
        !c.article ||
        !Number.isSafeInteger(c.number) ||
        c.number < 1 ||
        !answer.includes(`[${c.number}]`) ||
        c.document?.id !== first.document.id ||
        c.document.title !== first.document.title ||
        c.version?.id !== first.version.id ||
        c.version.validity_status !== 'effective' ||
        !isIsoDate(c.version.effective_date) ||
        (asOf && c.version.effective_date > asOf) ||
        (c.version.expiry_date != null &&
          (!asOf || !isIsoDate(c.version.expiry_date) || c.version.expiry_date <= asOf)),
    ) ||
    checks.some(
      (check) =>
        check.state !== 'verified' ||
        !check.citations.length ||
        check.citations.some((n) => !refs.has(n)),
    )
  )
    return null

  if (verified.kind === 'decision') {
    // Preserve every comparison, condition, exception and source in the original
    // table. Never reconstruct it from metrics (bounded, sometimes incomplete).
    if (
      !answer.startsWith(`**${verified.title}**\n\n| 指标 | 实际值 | 判断条件 | 结果 |\n`) ||
      !answer.includes(`依据：《${first.document.title}》`) ||
      answer.includes('```')
    )
      return null
    return { kind: 'decision' as const }
  }

  if (
    first.kind !== 'chunk' ||
    citations.length !== 1 ||
    first.article !== verified.title ||
    !first.version.version_note ||
    checks.length !== 1 ||
    checks[0].subject !== `${first.article}原文` ||
    verified.metrics.length < 2
  )
    return null
  const heading = `《${first.document.title}》${first.article}`
  const prefix = `${heading}原文[${first.number}]\n\n> ${first.article} `
  if (!answer.startsWith(prefix)) return null
  const [lead, ...rows] = answer.slice(prefix.length).split('\n> ')
  if (
    !lead.endsWith('最低要求：') ||
    /[\n\r\[\]]/.test(lead) ||
    rows.length !== verified.metrics.length
  )
    return null
  const items = verified.metrics.map(([label, value]) => ({ label, value }))
  for (const [i, { label, value }] of items.entries()) {
    if (
      !/^[\u4e00-\u9fff]{2,24}$/u.test(label) ||
      !/^≥\d+(?:\.\d+)?%$/.test(value) ||
      rows[i] !== `（${'一二三四'[i]}）${label}不得低于${value.slice(1)}。`
    )
      return null
  }
  return {
    kind: 'article' as const,
    heading,
    version: first.version.version_note,
    lead,
    items,
    number: first.number,
  }
}
