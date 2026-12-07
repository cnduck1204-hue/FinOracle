const CODE_SEGMENT =
  /(?:^|\n)[ \t]*(?:`{3,}|~{3,})[^\n]*(?:\n[\s\S]*?(?:\n[ \t]*(?:`{3,}|~{3,})[ \t]*(?=\n|$)|$))|`[^`\n]+`/g

function normalizePlainSegment(segment: string): string {
  const normalized = segment
    .replace(/\\\[([\s\S]+?)\\\]/g, (match, expr: string) => {
      const trimmed = expr.trim()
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
