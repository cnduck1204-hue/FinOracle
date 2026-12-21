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
    checks[0].citations.length !== 1
  )
    return null
  const heading = `《${first.document.title}》${first.article}`
  const prefix = `${heading}原文[${first.number}]\n\n> ${first.article} `
  if (!answer.startsWith(prefix)) return null
  const [lead, ...rows] = answer.slice(prefix.length).split('\n> ')
  const source = {
    kind: 'article' as const,
    heading,
    version: first.version.version_note,
    number: first.number,
    lead,
  }
  // A reading aid, not a test of eligibility: retain every source character,
  // including qualifiers and open-ended final items. Don't flatten alternatives,
  // cross-article dependencies, sublists or a trailing exception into checkboxes.
  if (!verified.metrics.length && asOf && isMandatoryList(lead, rows)) {
    return {
      ...source,
      widget: {
        type: 'checklist' as const,
        title: lead,
        items: rows.map((text) => ({ text })),
      },
    }
  }
  if (
    verified.metrics.length < 2 ||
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
  return { ...source, widget: { type: 'metric-cards' as const, items } }
}

function isMandatoryList(lead: string, rows: string[]) {
  const ordinals = '一二三四五六七八九'
  return (
    rows.length >= 2 &&
    rows.length <= ordinals.length &&
    /(?:应当|必须|应)(?:同时)?(?:具备|符合|满足|提交|报送|提供)(?:下列|以下)(?:条件|要求|文件|材料|文件和材料)：$/.test(
      lead,
    ) &&
    !/[\r\n\[\]除但或]|之一|任一|任意|可以不|无需|不应|不得|不必|第.{1,8}条/.test(
      [lead, ...rows].join(' '),
    ) &&
    rows.every(
      (row, index) =>
        row.startsWith(`（${ordinals[index]}）`) &&
        row.endsWith(index === rows.length - 1 ? '。' : '；') &&
        /^[^；。：（）]{1,200}$/.test(row.slice(3, -1)),
    )
  )
}
