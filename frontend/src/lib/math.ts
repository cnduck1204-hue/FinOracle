const CODE_SEGMENT =
  /(?:^|\n)[ \t]*(?:`{3,}|~{3,})[^\n]*(?:\n[\s\S]*?(?:\n[ \t]*(?:`{3,}|~{3,})[ \t]*(?=\n|$)|$))|`[^`\n]+`/g

const CJK_OPEN_PUNCT = '[（《“‘「『【(\\[「]'
const CJK_CLOSE_PUNCT = '[）》”’」』】)\\]%％℃。，、；：！？]'
const WORD_OR_CJK = '[\\p{L}\\p{N}]'
const BOLD_SPAN = /\*\*([^\n*]+?)\*\*/gu

function normalizeCjkBold(segment: string): string {
  // CommonMark rejects emphasis delimiters when punctuation borders ** and the
  // outer side is a CJK/word character (e.g. `**CET1 ratio（核心一级资本充足率）**就是`).
  // Inserting a hair space (U+200A, Unicode Zs whitespace) makes flanking valid
  // without adding a visible gap or allowing raw HTML.
  return segment.replace(BOLD_SPAN, (match, inner: string, offset: number, full: string) => {
    const prev = offset > 0 ? full[offset - 1] : ''
    const next = offset + match.length < full.length ? full[offset + match.length] : ''
    const needsLead =
      prev !== '' &&
      new RegExp(WORD_OR_CJK, 'u').test(prev) &&
      new RegExp(`^${CJK_OPEN_PUNCT}`).test(inner)
    const needsTrail =
      next !== '' &&
      new RegExp(WORD_OR_CJK, 'u').test(next) &&
      new RegExp(`${CJK_CLOSE_PUNCT}$`).test(inner)
    if (!needsLead && !needsTrail) return match
    return `${needsLead ? '\u200A' : ''}${match}${needsTrail ? '\u200A' : ''}`
  })
}

function normalizePlainSegment(segment: string): string {
  const normalized = normalizeCjkBold(segment)
    .replace(/\\\[([\s\S]+?)\\\]/g, (match, expr: string) => {
      const trimmed = expr.trim()
      if (/^\d+$/.test(trimmed)) return match
      return trimmed ? `\n\n$$\n${trimmed}\n$$\n\n` : match
    })
    .replace(/(?<!\\)\$\$([\s\S]+?)(?<!\\)\$\$/g, (match, expr: string) => {
      const trimmed = expr.trim()
      return trimmed ? `\n\n$$\n${trimmed}\n$$\n\n` : match
    })
    .replace(/\\\(([^\n]+?)\\\)/g, (match, expr: string) => {
      const trimmed = expr.trim()
      return trimmed ? `$${trimmed}$` : match
    })
  return normalized.replace(/\n{3,}/g, '\n\n')
}

/**
 * Normalize LaTeX math delimiters so remark-math v6 consistently parses
 * single-line `$$...$$` and `\[...\]` as display math blocks while leaving
 * fenced code blocks and inline code spans untouched.
 */
export function normalizeMathDelimiters(markdown: string): string {
  let result = ''
  let lastIndex = 0

  for (const match of markdown.matchAll(CODE_SEGMENT)) {
    const start = match.index ?? 0
    if (start > lastIndex) {
      result += normalizePlainSegment(markdown.slice(lastIndex, start))
    }
    result += match[0]
    lastIndex = start + match[0].length
  }

  if (lastIndex < markdown.length) {
    result += normalizePlainSegment(markdown.slice(lastIndex))
  }

  return result
}
