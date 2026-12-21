import { describe, expect, it } from 'vitest'
import { extractPartialJsonObject } from './partial-json'

describe('extractPartialJsonObject', () => {
  it('returns completed array items without emitting truncated items or half numbers', () => {
    const partial =
      '{"title":"制度沿革","events":[{"date":"2024","title":"发布","status":"past"},{"date":"2025","title":"修'
    expect(extractPartialJsonObject(partial)).toEqual({
      title: '制度沿革',
      events: [{ date: '2024', title: '发布', status: 'past' }],
    })

    // A number without a trailing delimiter might still receive more digits.
    expect(extractPartialJsonObject('{"title":"测验","answer":1')).toEqual({ title: '测验' })
    expect(extractPartialJsonObject('{"title":"测验","answer":10,')).toEqual({
      title: '测验',
      answer: 10,
    })
  })

  it('handles escaped quotes, nested arrays, and returns null when empty or non-object', () => {
    expect(extractPartialJsonObject('')).toBeNull()
    expect(extractPartialJsonObject('[1,2]')).toBeNull()
    expect(extractPartialJsonObject('{"items":[')).toEqual({ items: [] })
    expect(
      extractPartialJsonObject(
        '{"items":[{"text":"含\\"引号\\"条件","basis":"第八条"},{"text":"未完',
      ),
    ).toEqual({ items: [{ text: '含"引号"条件', basis: '第八条' }] })
  })
})
