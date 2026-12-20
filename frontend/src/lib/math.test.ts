import { describe, expect, it } from 'vitest'
import { normalizeMathDelimiters } from './math'

describe('normalizeMathDelimiters', () => {
  it('promotes single-line $$...$$ into multiline display blocks for remark-math', () => {
    const input =
      '计算公式如下：\n$$\\text{核心一级资本充足率} = \\frac{\\text{核心一级资本净额}}{\\text{风险加权资产}} \\times 100\\%$$\n以上为核心指标。'
    expect(normalizeMathDelimiters(input)).toBe(
      '计算公式如下：\n\n$$\n\\text{核心一级资本充足率} = \\frac{\\text{核心一级资本净额}}{\\text{风险加权资产}} \\times 100\\%\n$$\n\n以上为核心指标。',
    )
  })

  it('normalizes \\[...\\] display math and \\(...\\) inline math', () => {
    const input = '比例为 \\( r \\ge 5\\% \\)，公式：\n\\[ a = \\frac{b}{c} \\]'
    expect(normalizeMathDelimiters(input)).toBe(
      '比例为 $r \\ge 5\\%$，公式：\n\n$$\na = \\frac{b}{c}\n$$\n\n',
    )
  })

  it('leaves escaped citation numbers for Markdown instead of turning them into equations', () => {
    expect(normalizeMathDelimiters('见\\[1\\]。')).toBe('见\\[1\\]。')
  })

  it('does not touch fenced code blocks or inline code spans', () => {
    const input = [
      '行内示例 `$$a+b$$` 与 `\\[x\\]` 保持原样。',
      '',
      '```ui:layers',
      '{"title":"$$not-math$$"}',
      '```',
      '',
      '$$E = mc^2$$',
    ].join('\n')

    expect(normalizeMathDelimiters(input)).toBe(
      [
        '行内示例 `$$a+b$$` 与 `\\[x\\]` 保持原样。',
        '',
        '```ui:layers',
        '{"title":"$$not-math$$"}',
        '```',
        '',
        '$$',
        'E = mc^2',
        '$$',
        '',
        '',
      ].join('\n'),
    )
  })

  it('inserts hair space around CJK punctuation bordering ** so CommonMark parses bold', () => {
    const input = '**CET1 ratio（核心一级资本充足率）**就是“最优质资本 ÷ 风险加权资产”。'
    expect(normalizeMathDelimiters(input)).toBe(
      '**CET1 ratio（核心一级资本充足率）**\u200A就是“最优质资本 ÷ 风险加权资产”。',
    )

    const leading = '按**《商业银行资本管理办法》**规定执行。'
    expect(normalizeMathDelimiters(leading)).toBe(
      '按\u200A**《商业银行资本管理办法》**\u200A规定执行。',
    )
  })
})
