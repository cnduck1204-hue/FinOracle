/**
 * Conservative partial JSON object extractor for streaming draft UI cards.
 *
 * Only emits complete JSON keys, strings, numbers, literals, and fully closed
 * array items so half-typed words or truncated numbers never flicker on screen.
 */

type ParseResult<T> = { ok: true; value: T } | { ok: false }

const FAIL: ParseResult<never> = { ok: false }

function isDelimiter(ch: string | undefined): boolean {
  return (
    ch === ',' ||
    ch === '}' ||
    ch === ']' ||
    ch === ':' ||
    ch === ' ' ||
    ch === '\t' ||
    ch === '\r' ||
    ch === '\n'
  )
}

export function extractPartialJsonObject(raw: string): Record<string, unknown> | null {
  const trimmed = raw.trim()
  if (!trimmed.startsWith('{')) return null
  try {
    const parsed: unknown = JSON.parse(trimmed)
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed)
      ? (parsed as Record<string, unknown>)
      : null
  } catch {
    // Fall through to incremental extraction of completed values/items.
  }

  let pos = 0
  const len = trimmed.length

  function skipWs() {
    while (pos < len) {
      const ch = trimmed[pos]
      if (ch === ' ' || ch === '\t' || ch === '\r' || ch === '\n') pos += 1
      else break
    }
  }

  function parseString(): ParseResult<string> {
    if (trimmed[pos] !== '"') return FAIL
    const start = pos
    pos += 1
    while (pos < len) {
      const ch = trimmed[pos]
      if (ch === '\\') {
        if (pos + 1 >= len) return FAIL
        pos += 2
        continue
      }
      if (ch === '"') {
        pos += 1
        try {
          return { ok: true, value: JSON.parse(trimmed.slice(start, pos)) as string }
        } catch {
          return FAIL
        }
      }
      pos += 1
    }
    return FAIL
  }

  function parseNumber(): ParseResult<number> {
    const start = pos
    if (trimmed[pos] === '-') pos += 1
    const digitsStart = pos
    while (pos < len && trimmed[pos] >= '0' && trimmed[pos] <= '9') pos += 1
    if (pos === digitsStart) return FAIL
    if (pos < len && trimmed[pos] === '.') {
      pos += 1
      const fracStart = pos
      while (pos < len && trimmed[pos] >= '0' && trimmed[pos] <= '9') pos += 1
      if (pos === fracStart) return FAIL
    }
    if (pos < len && (trimmed[pos] === 'e' || trimmed[pos] === 'E')) {
      pos += 1
      if (pos < len && (trimmed[pos] === '+' || trimmed[pos] === '-')) pos += 1
      const expStart = pos
      while (pos < len && trimmed[pos] >= '0' && trimmed[pos] <= '9') pos += 1
      if (pos === expStart) return FAIL
    }
    // Wait until a delimiter confirms the number is finished (avoid flashing 1 for 10).
    if (pos >= len || !isDelimiter(trimmed[pos])) return FAIL
    const num = Number(trimmed.slice(start, pos))
    return Number.isFinite(num) ? { ok: true, value: num } : FAIL
  }

  function parseLiteral(): ParseResult<boolean | null> {
    for (const [token, value] of [
      ['true', true],
      ['false', false],
      ['null', null],
    ] as const) {
      if (trimmed.startsWith(token, pos)) {
        const end = pos + token.length
        if (end < len && isDelimiter(trimmed[end])) {
          pos = end
          return { ok: true, value }
        }
        return FAIL
      }
    }
    return FAIL
  }

  function parseCompleteValue(): ParseResult<unknown> {
    skipWs()
    if (pos >= len) return FAIL
    const ch = trimmed[pos]
    if (ch === '"') return parseString()
    if (ch === '{') return parseObject(true)
    if (ch === '[') return parseArray(true)
    if (ch === '-' || (ch >= '0' && ch <= '9')) return parseNumber()
    return parseLiteral()
  }

  function parseArray(requireClosed: boolean): ParseResult<unknown[]> {
    if (trimmed[pos] !== '[') return FAIL
    pos += 1
    const items: unknown[] = []
    while (true) {
      skipWs()
      if (pos >= len) return requireClosed ? FAIL : { ok: true, value: items }
      if (trimmed[pos] === ']') {
        pos += 1
        return { ok: true, value: items }
      }
      const item = parseCompleteValue()
      if (!item.ok) return requireClosed ? FAIL : { ok: true, value: items }
      items.push(item.value)
      skipWs()
      if (pos >= len) return requireClosed ? FAIL : { ok: true, value: items }
      if (trimmed[pos] === ',') {
        pos += 1
        continue
      }
      if (trimmed[pos] === ']') {
        pos += 1
        return { ok: true, value: items }
      }
      return requireClosed ? FAIL : { ok: true, value: items }
    }
  }

  function parseObject(requireClosed: boolean): ParseResult<Record<string, unknown>> {
    if (trimmed[pos] !== '{') return FAIL
    pos += 1
    const obj: Record<string, unknown> = {}
    while (true) {
      skipWs()
      if (pos >= len) return requireClosed ? FAIL : { ok: true, value: obj }
      if (trimmed[pos] === '}') {
        pos += 1
        return { ok: true, value: obj }
      }
      const key = parseString()
      if (!key.ok) return requireClosed ? FAIL : { ok: true, value: obj }
      skipWs()
      if (pos >= len || trimmed[pos] !== ':') return requireClosed ? FAIL : { ok: true, value: obj }
      pos += 1
      skipWs()
      if (pos >= len) return requireClosed ? FAIL : { ok: true, value: obj }

      const valueStart = pos
      const value =
        trimmed[pos] === '[' && !requireClosed ? parseArray(false) : parseCompleteValue()
      if (!value.ok) {
        pos = valueStart
        return requireClosed ? FAIL : { ok: true, value: obj }
      }
      obj[key.value] = value.value
      skipWs()
      if (pos >= len) return requireClosed ? FAIL : { ok: true, value: obj }
      if (trimmed[pos] === ',') {
        pos += 1
        continue
      }
      if (trimmed[pos] === '}') {
        pos += 1
        return { ok: true, value: obj }
      }
      return requireClosed ? FAIL : { ok: true, value: obj }
    }
  }

  const root = parseObject(false)
  return root.ok && Object.keys(root.value).length > 0 ? root.value : null
}
