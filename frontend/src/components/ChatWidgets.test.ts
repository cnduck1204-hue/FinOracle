import { describe, expect, it } from 'vitest'
import {
  computeCapitalAdequacy,
  computeOverdueClassification,
  computeSolvency,
  parseWidgetBlock,
  stripWidgetBlocksForCopy,
} from './ChatWidgets'

describe('ChatWidgets parsing and calculation helpers', () => {
  it('parses valid metric-cards, tier-list, calculator, timeline, and checklist blocks', () => {
    const metrics = parseWidgetBlock(
      'language-ui:metric-cards',
      JSON.stringify({
        title: '达标标准',
        items: [{ label: '核心偿付能力充足率', value: '≥50%', tone: 'success' }],
      }),
    )
    expect(metrics?.type).toBe('metric-cards')

    const tiers = parseWidgetBlock(
      'ui:tier-list',
      JSON.stringify({
        items: [{ label: '次级类', desc: '信用减值', level: 'danger', tag: '不良' }],
      }),
    )
    expect(tiers?.type).toBe('tier-list')

    const calc = parseWidgetBlock(
      'ui:calculator',
      JSON.stringify({
        kind: 'capital_adequacy',
        inputs: { cet1: 60, tier1: 80, total: 100, rwa: 1000 },
        buffer_pct: 2.5,
      }),
    )
    expect(calc?.type).toBe('calculator')

    const timeline = parseWidgetBlock(
      'ui:timeline',
      JSON.stringify({
        events: [{ date: '2024-01-01', title: '新版施行', status: 'current' }],
      }),
    )
    expect(timeline?.type).toBe('timeline')

    const checklist = parseWidgetBlock(
      'ui:checklist',
      JSON.stringify({
        title: '偿付能力自查清单',
        items: [{ text: '核心偿付能力充足率达到50%', basis: '第八条' }],
      }),
    )
    expect(checklist?.type).toBe('checklist')

    const docCard = parseWidgetBlock(
      'ui:doc-card',
      JSON.stringify({
        items: [
          {
            title: '商业银行金融资产风险分类办法',
            number: '2023年第1号',
            status: '现行有效',
            articles: ['第六条'],
          },
        ],
      }),
    )
    expect(docCard?.type).toBe('doc-card')

    const comparison = parseWidgetBlock(
      'ui:comparison',
      JSON.stringify({
        left_title: '商业银行',
        right_title: '保险公司',
        rows: [{ label: '分母', left: '风险加权资产', right: '最低资本' }],
        takeaway: '分母口径不同',
      }),
    )
    expect(comparison?.type).toBe('comparison')

    const relations = parseWidgetBlock(
      'ui:relation-cards',
      JSON.stringify({
        source: '商业银行资本管理办法',
        items: [{ relation: '制定依据', target: '中华人民共和国商业银行法', status: '已收录' }],
      }),
    )
    expect(relations?.type).toBe('relation-cards')

    const deadline = parseWidgetBlock(
      'ui:deadline',
      JSON.stringify({
        mode: 'span',
        title: '最低保存10年',
        start_date: '2026-06-15',
        end_date: '2036-06-15',
      }),
    )
    expect(deadline?.type).toBe('deadline')

    const layers = parseWidgetBlock(
      'ui:layers',
      JSON.stringify({
        mode: 'stack',
        items: [{ title: '8% 基础最低要求', tone: 'primary' }],
      }),
    )
    expect(layers?.type).toBe('layers')

    const quiz = parseWidgetBlock(
      'ui:quiz',
      JSON.stringify({
        title: '测验',
        questions: [
          {
            question: '以下哪项不属于不良资产？',
            options: ['A. 关注类', 'B. 次级类'],
            answer: 0,
          },
        ],
      }),
    )
    expect(quiz?.type).toBe('quiz')
  })

  it('returns null gracefully for malformed JSON or unknown widget types', () => {
    expect(parseWidgetBlock('ui:metric-cards', '{bad json')).toBeNull()
    expect(parseWidgetBlock('ui:unknown', '{"items":[]}')).toBeNull()
    expect(parseWidgetBlock('json', '{"items":[]}')).toBeNull()
  })

  it('computes capital adequacy and solvency thresholds accurately', () => {
    const cap = computeCapitalAdequacy({ cet1: 60, tier1: 80, total: 100, rwa: 1000 }, 2.5)
    expect(cap.allMin).toBe(true)
    expect(cap.allBuf).toBe(false)
    expect(cap.rows.map((r) => r.value)).toEqual([6, 8, 10])

    const solv = computeSolvency({ core: 80, actual: 150, minimum: 100 }, 'C')
    expect(solv.ratingOk).toBe(false)
    expect(solv.conclusion).toContain('未达 B 类及以上')

    expect(computeOverdueClassification(90, false).tier).toBe('关注类')
    expect(computeOverdueClassification(91, false).tier).toBe('次级类')
    expect(computeOverdueClassification(3, true).tier).toBe('正常类')
    expect(computeOverdueClassification(361, false).tier).toBe('损失类')
  })

  it('strips ui:* widget fences into readable text for clipboard copy', () => {
    const md =
      '结论如下。\n\n```ui:metric-cards\n{"items":[{"label":"核心一级","value":"≥5%"}]}\n```\n\n结束。'
    const plain = stripWidgetBlocksForCopy(md)
    expect(plain).toContain('- 核心一级：≥5%')
    expect(plain).not.toContain('```ui:')
  })
})
