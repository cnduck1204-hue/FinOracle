import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import {
  ChatWidgetBlock,
  cardSkeletonLabel,
  computeCapitalAdequacy,
  computeOverdueClassification,
  computeSolvency,
  computeTextDiff,
  matchWidgetCitations,
  parseWidgetBlock,
  parseWidgetBlockWithReason,
  stripWidgetBlocksForCopy,
} from './ChatWidgets'
import type { ChatCitation } from '../lib/types'

it('links only resolved checklist markers and keeps uninteractive basis text intact', () => {
  const basis = '版本 [7]；未匹配 [8]；链接 [7](url)'
  const props = {
    spec: { type: 'checklist', title: '核查', items: [{ text: '核对版本', basis }] },
    citations: [
      {
        kind: 'version',
        number: 7,
        document: { id: 'd', title: '制度', issuer: null },
        version: {
          id: 'v',
          version_note: '',
          document_number: '',
          published_date: null,
          effective_date: null,
          validity_status: 'effective',
          source_url: null,
          validity_checked_at: null,
        },
      },
    ],
  } satisfies Parameters<typeof ChatWidgetBlock>[0]
  expect(renderToStaticMarkup(createElement(ChatWidgetBlock, props))).toContain(basis)
  const html = renderToStaticMarkup(
    createElement(ChatWidgetBlock, { ...props, onSelectCitation: () => {} }),
  )
  expect(html).toContain('aria-label="查看引用 7"')
  expect(html).toContain('；未匹配 [8]；链接 [7](url)')
})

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

  it('keeps capital ratios just below either threshold below it when displayed', () => {
    const cap = computeCapitalAdequacy({ cet1: 4.999, tier1: 8.499, total: 10.5, rwa: 100 }, 2.5)
    expect(cap.rows[0]).toMatchObject({ meetsMin: false, display: '4.999' })
    expect(cap.rows[1]).toMatchObject({ meetsMin: true, meetsBuffer: false, display: '8.499' })
    expect(cap.rows[2]).toMatchObject({ meetsBuffer: true, display: '10.50' })
  })

  it('requires a recognized solvency rating before confirming all conditions', () => {
    const inputs = { core: 60, actual: 100, minimum: 100 }
    expect(computeSolvency(inputs, 'BAD').ratingOk).toBeNull()
    expect(computeSolvency(inputs, 'A或C').ratingOk).toBeNull()
    expect(computeSolvency(inputs, 'B类').ratingOk).toBe(true)
  })

  it('does not round a solvency shortfall into a passing result', () => {
    const solv = computeSolvency({ core: 50, actual: 99.999, minimum: 100 }, 'B')
    expect(solv.rows[0]).toMatchObject({ meetsMin: true, display: '50.00' })
    expect(solv.rows[1]).toMatchObject({ meetsMin: false, display: '99.999' })
    expect(solv.conclusion).toContain('未达监管底线')
  })

  it.each([
    [59.999, 120, 100, true],
    [60, 119.999, 100, true],
    [11.9998, 23.9998, 20, true],
    [60, 120, 100, false],
    [60.001, 120.001, 100, false],
    [1.8, 3.6, 3, false],
    [0, 0, 0, null],
  ] as const)(
    'checks review status separately for %s, %s / %s',
    (core, actual, minimum, review) => {
      const result = computeSolvency({ core, actual, minimum }, 'B')
      expect(result.keyReview).toBe(review)
      if (minimum) expect(result.rows.every((row) => row.meetsMin)).toBe(true)
    },
  )

  it('matches the API for hundredth-rounding boundaries and exact binary ties', () => {
    const rounded = computeSolvency({ core: 60.005, actual: 120.005, minimum: 100 })
    expect(rounded.rows.map((row) => row.display)).toEqual(['60.01', '120.00'])
    const ties = computeSolvency({ core: 60.125, actual: 120.375, minimum: 100 })
    expect(ties.rows.map((row) => row.display)).toEqual(['60.12', '120.38'])
  })

  it('keeps review shortfalls visible even if the raw float collapses', () => {
    const collapsed = computeSolvency({
      core: 5404319552844595,
      actual: '10808639105689190',
      minimum: 9007199254740992,
    })
    expect(collapsed.keyReview).toBe(true)
    expect(collapsed.rows.map((row) => row.display)).toEqual([
      '59.99999999999999',
      '119.99999999999999',
    ])
    const scaled = computeSolvency({ core: 11.9998, actual: 23.9998, minimum: 20 })
    expect(scaled.rows.map((row) => row.display)).toEqual(['59.999', '119.999'])
    const spec = parseWidgetBlock(
      'ui:calculator',
      '{"kind":"solvency","inputs":{"core":"59.999999999999999","actual":120,"minimum":100}}',
    )
    expect(spec?.type === 'calculator' && spec.inputs.core).toBe('59.999999999999999')
  })

  it('keeps the configured buffer when checking capital minimums', () => {
    const cap = computeCapitalAdequacy({ cet1: 7.5, tier1: 8.5001, total: 11, rwa: 100 }, 2.5001)
    expect(cap.rows[0]).toMatchObject({ meetsBuffer: false, withBuffer: 7.5001 })
    expect(cap.rows[1]).toMatchObject({ meetsBuffer: true, display: '8.5001' })
  })

  it('accepts an exact threshold even with fractional amounts', () => {
    const cap = computeCapitalAdequacy({ cet1: 0.0055, tier1: 0.01, total: 0.02, rwa: 0.11 }, 2.5)
    expect(cap.rows[0]).toMatchObject({ meetsMin: true, display: '5.00' })
    const solv = computeSolvency({ core: 0.085, actual: 0.17, minimum: 0.17 }, 'B')
    expect(solv.rows.every((r) => r.meetsMin)).toBe(true)
  })

  it('strips ui:* widget fences into readable text for clipboard copy', () => {
    const md =
      '结论如下。\n\n```ui:metric-cards\n{"items":[{"label":"核心一级","value":"≥5%"}]}\n```\n\n结束。'
    const plain = stripWidgetBlocksForCopy(md)
    expect(plain).toContain('- 核心一级：≥5%')
    expect(plain).not.toContain('```ui:')
  })

  it('parses ui:version-diff blocks, computes inline text diff, and degrades cleanly for copy', () => {
    const spec = parseWidgetBlock(
      'language-ui:version-diff',
      JSON.stringify({
        title: '《反洗钱法》条文修订对比',
        document: '中华人民共和国反洗钱法',
        base_label: '2006年版',
        target_label: '2024年修订版',
        summary: { added: 1, removed: 0, modified: 1 },
        items: [
          {
            article: '第三十四条',
            change_type: 'modified',
            old_text: '应当至少保存五年。',
            new_text: '应当至少保存十年。',
          },
          {
            article: '第四十条',
            change_type: 'added',
            new_text: '新增反洗钱特别预防措施。',
          },
        ],
      }),
    )
    expect(spec?.type).toBe('version-diff')
    if (spec?.type === 'version-diff') {
      expect(spec.items).toHaveLength(2)
      expect(spec.summary?.modified).toBe(1)
    }

    const segments = computeTextDiff('应当至少保存五年。', '应当至少保存十年。')
    expect(segments).toEqual([
      { kind: 'same', text: '应当至少保存' },
      { kind: 'del', text: '五' },
      { kind: 'add', text: '十' },
      { kind: 'same', text: '年。' },
    ])

    const md =
      '修订如下。\n\n```ui:version-diff\n{"base_label":"2006版","target_label":"2024版","items":[{"article":"第三十四条","change_type":"modified","old_text":"五年","new_text":"十年"}]}\n```'
    const plain = stripWidgetBlocksForCopy(md)
    expect(plain).toContain('第三十四条 [修订]')
    expect(plain).toContain('旧版：五年')
    expect(plain).toContain('新版：十年')
  })

  it('parses ui:evidence-matrix blocks and matches widget citations accurately', () => {
    const matrix = parseWidgetBlock(
      'language-ui:evidence-matrix',
      JSON.stringify({
        title: '问题证据覆盖情况',
        columns: ['中国', '美国', '欧洲'],
        rows: [
          {
            dimension: '最低资本要求',
            cells: [
              { status: 'supported', note: '第二十六条 5%/6%/8%' },
              { status: 'missing' },
              { status: 'missing' },
            ],
          },
        ],
        suggested_sources: [{ name: '美国联邦储备委员会', desc: '美国银行资本监管资料' }],
      }),
    )
    expect(matrix?.type).toBe('evidence-matrix')
    if (matrix?.type === 'evidence-matrix') {
      expect(matrix.columns).toEqual(['中国', '美国', '欧洲'])
      expect(matrix.rows[0].cells[0].status).toBe('supported')
      expect(matrix.suggested_sources?.[0].name).toBe('美国联邦储备委员会')

      const sampleCitations = [
        {
          kind: 'chunk',
          number: 1,
          chunk_id: 26,
          chapter: '第二章',
          section: '',
          article: '第二十六条',
          heading: '',
          page_start: 5,
          page_end: 5,
          document: { id: 'd1', title: '商业银行资本管理办法', issuer: '国家金融监督管理总局' },
          version: {
            id: 'v1',
            version_note: '2023年发布',
            document_number: '2023年第4号',
            published_date: null,
            effective_date: '2024-01-01',
            validity_status: 'effective',
            source_url: null,
          },
        },
      ] satisfies ChatCitation[]
      const matched = matchWidgetCitations(matrix, sampleCitations)
      expect(matched.map((c) => c.number)).toEqual([1])
      const other = {
        ...sampleCitations[0],
        number: 2,
        document: { id: 'd2', title: '另一部办法', issuer: null },
        version: { ...sampleCitations[0].version, id: 'v2' },
      }
      const mixed = [...sampleCitations, other]
      expect(matchWidgetCitations(matrix, mixed)).toEqual([])
      const card = parseWidgetBlock(
        'ui:doc-card',
        JSON.stringify({ items: [{ title: '另一部办法', articles: ['第二十六条'] }] }),
      )
      expect(card?.type).toBe('doc-card')
      if (card) expect(matchWidgetCitations(card, mixed)).toEqual([other])
    }

    const md =
      '```ui:evidence-matrix\n{"columns":["中国","美国"],"rows":[{"dimension":"最低资本","cells":[{"status":"supported"},{"status":"missing"}]}]}\n```'
    const plain = stripWidgetBlocksForCopy(md)
    expect(plain).toContain('中国=有依据')
    expect(plain).toContain('美国=缺少依据')
  })

  it('parses ui:chart blocks with regulatory thresholds and degrades cleanly for copy', () => {
    const chart = parseWidgetBlock(
      'language-ui:chart',
      JSON.stringify({
        title: '偿付能力变化趋势',
        chart_type: 'line',
        unit: '%',
        labels: ['2025Q1', '2025Q2', '2025Q3'],
        series: [
          { name: '核心偿付能力充足率', values: [61, 55, 46], tone: 'primary' },
          { name: '综合偿付能力充足率', values: [126, 115, 96], tone: 'secondary' },
        ],
        thresholds: [
          { label: '核心监管底线 50%', value: 50, tone: 'danger' },
          { label: '综合监管底线 100%', value: 100, tone: 'warn' },
        ],
        note: '监管阈值依据第八条。',
      }),
    )
    expect(chart?.type).toBe('chart')
    if (chart?.type === 'chart') {
      expect(chart.chart_type).toBe('line')
      expect(chart.series).toHaveLength(2)
      expect(chart.thresholds).toHaveLength(2)
    }

    const md =
      '```ui:chart\n{"unit":"%","labels":["Q1","Q2"],"series":[{"name":"核心充足率","values":[60,46]}],"thresholds":[{"label":"底线","value":50}]}\n```'
    const plain = stripWidgetBlocksForCopy(md)
    expect(plain).toContain('核心充足率：Q1 60%，Q2 46%')
    expect(plain).toContain('监管阈值：底线（50%）')
  })

  it('reports structured drop reasons and skeleton labels for ui widgets', () => {
    expect(parseWidgetBlockWithReason('ui:timeline', '{bad json')).toEqual({
      spec: null,
      kind: 'ui:timeline',
      reason: 'invalid_json',
    })
    expect(parseWidgetBlockWithReason('ui:metric-cards', '[]')).toEqual({
      spec: null,
      kind: 'ui:metric-cards',
      reason: 'not_object',
    })
    expect(parseWidgetBlockWithReason('ui:metric-cards', '{"items":[]}')).toEqual({
      spec: null,
      kind: 'ui:metric-cards',
      reason: 'no_valid_items',
    })
    expect(parseWidgetBlockWithReason('ui:metric-cards', 'null')).toEqual({
      spec: null,
      kind: 'ui:metric-cards',
      reason: 'not_object',
    })
    expect(parseWidgetBlockWithReason('ui:chart', '{"labels":[],"series":[]}')).toEqual({
      spec: null,
      kind: 'ui:chart',
      reason: 'missing_labels',
    })
    expect(parseWidgetBlockWithReason('json', '{"items":[]}')).toEqual({ spec: null })
    expect(cardSkeletonLabel('ui:chart')).toBe('正在汇总数据并绘制图表…')
    expect(cardSkeletonLabel('language-ui:timeline')).toBe('正在整理时间轴…')
  })
})
