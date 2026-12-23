import { useState, type ReactNode } from 'react'
import { ArrowDown, ArrowRight, Check, Copy, FileText, MessageSquarePlus } from 'lucide-react'
import { extractPartialJsonObject } from '../lib/partial-json'
import type { ChatCitation } from '../lib/types'

export type MetricCardItem = {
  label: string
  value: string
  sub?: string
  tone?: 'neutral' | 'success' | 'warn' | 'danger'
}

export type MetricCardsSpec = {
  type: 'metric-cards'
  title?: string
  items: MetricCardItem[]
}

export type TierListItem = {
  label: string
  desc: string
  level?: 'safe' | 'warn' | 'danger' | 'critical'
  tag?: string
}

export type TierListSpec = {
  type: 'tier-list'
  title?: string
  items: TierListItem[]
}

export type CalculatorSpec = {
  type: 'calculator'
  kind: 'capital_adequacy' | 'solvency' | 'overdue_classification'
  title?: string
  unit: string
  buffer_pct: number
  inputs: Record<string, number | string>
  risk_rating?: string | null
}

export type TimelineEvent = {
  date: string
  title: string
  desc?: string
  status?: 'past' | 'current' | 'repealed' | 'upcoming'
}

export type TimelineSpec = {
  type: 'timeline'
  title?: string
  events: TimelineEvent[]
}

export type ChecklistItem = {
  text: string
  basis?: string
}

export type ChecklistSpec = {
  type: 'checklist'
  title: string
  items: ChecklistItem[]
}

export type DocCardItem = {
  title: string
  number?: string
  issuer?: string
  effective_date?: string
  status?: string
  summary?: string
  articles?: string[]
}

export type DocCardsSpec = {
  type: 'doc-card'
  title?: string
  items: DocCardItem[]
}

export type ComparisonRow = {
  label: string
  left: string
  right: string
}

export type ComparisonSpec = {
  type: 'comparison'
  title?: string
  left_title: string
  right_title: string
  rows: ComparisonRow[]
  takeaway?: string
}

export type RelationCardItem = {
  relation: string
  target: string
  status?: string
  note?: string
}

export type RelationCardsSpec = {
  type: 'relation-cards'
  title?: string
  source: string
  items: RelationCardItem[]
}

export type DeadlineCalendarItem = {
  month: string
  day: string
  title: string
  desc?: string
}

export type DeadlineSpec =
  | {
      type: 'deadline'
      mode: 'calendar'
      title?: string
      items: DeadlineCalendarItem[]
      note?: string
    }
  | {
      type: 'deadline'
      mode: 'span'
      title: string
      start_date: string
      start_label?: string
      end_date: string
      end_label?: string
      note?: string
    }

export type LayerItem = {
  title: string
  desc?: string
  badge?: string
  tone?: 'primary' | 'secondary' | 'muted'
}

export type LayersSpec = {
  type: 'layers'
  mode: 'stack' | 'hierarchy'
  title?: string
  items: LayerItem[]
  note?: string
}

export type QuizQuestion = {
  question: string
  options: string[]
  answer: number
  explanation?: string
  basis?: string
}

export type QuizSpec = {
  type: 'quiz'
  title: string
  questions: QuizQuestion[]
}

export type VersionDiffItem = {
  article: string
  change_type: 'modified' | 'added' | 'removed'
  old_text?: string
  new_text?: string
}

export type VersionDiffSummary = {
  added: number
  removed: number
  modified: number
  unchanged?: number
}

export type VersionDiffSpec = {
  type: 'version-diff'
  title?: string
  document?: string
  base_label: string
  target_label: string
  summary?: VersionDiffSummary
  items: VersionDiffItem[]
  truncated?: boolean
}

export type EvidenceMatrixCell = {
  status: 'supported' | 'partial' | 'missing'
  note?: string
}

export type EvidenceMatrixRow = {
  dimension: string
  cells: EvidenceMatrixCell[]
}

export type EvidenceMatrixSource = {
  name: string
  desc?: string
}

export type EvidenceMatrixSpec = {
  type: 'evidence-matrix'
  title?: string
  columns: string[]
  rows: EvidenceMatrixRow[]
  suggested_sources?: EvidenceMatrixSource[]
  note?: string
}

export type ChartSeries = {
  name: string
  values: (number | null)[]
  tone?: 'primary' | 'secondary' | 'accent' | 'muted'
}

export type ChartThreshold = {
  label: string
  value: number
  tone?: 'danger' | 'warn' | 'safe'
}

export type ChartSpec = {
  type: 'chart'
  title?: string
  chart_type: 'line' | 'bar'
  unit?: string
  labels: string[]
  series: ChartSeries[]
  thresholds?: ChartThreshold[]
  note?: string
}

export type WidgetSpec =
  | MetricCardsSpec
  | TierListSpec
  | CalculatorSpec
  | TimelineSpec
  | ChecklistSpec
  | DocCardsSpec
  | ComparisonSpec
  | RelationCardsSpec
  | DeadlineSpec
  | LayersSpec
  | QuizSpec
  | VersionDiffSpec
  | EvidenceMatrixSpec
  | ChartSpec

function asString(value: unknown): string | undefined {
  return typeof value === 'string' && value.trim() ? value.trim() : undefined
}

function asNumber(value: unknown, fallback = 0): number {
  const num = typeof value === 'number' ? value : Number(value)
  return Number.isFinite(num) && num >= 0 ? num : fallback
}

export type WidgetParseResult = {
  spec: WidgetSpec | null
  kind?: string
  reason?: string
}

const CARD_SKELETON_LABELS: Record<string, string> = {
  'ui:metric-cards': '正在核对并生成指标视图…',
  'ui:tier-list': '正在整理分级清单…',
  'ui:calculator': '正在核对参数并生成交互试算…',
  'ui:timeline': '正在整理时间轴…',
  'ui:checklist': '正在核对并生成自查清单…',
  'ui:doc-card': '正在整理制度卡片…',
  'ui:comparison': '正在整理对比视图…',
  'ui:relation-cards': '正在整理制度关系…',
  'ui:deadline': '正在核对期限信息…',
  'ui:layers': '正在整理层级结构…',
  'ui:quiz': '正在生成自测题…',
  'ui:version-diff': '正在整理版本修订对比…',
  'ui:evidence-matrix': '正在核对并生成证据矩阵…',
  'ui:chart': '正在汇总数据并绘制图表…',
}

export const STREAMABLE_UI_KINDS = new Set([
  'ui:checklist',
  'ui:timeline',
  'ui:comparison',
  'ui:tier-list',
  'ui:layers',
  'ui:doc-card',
  'ui:relation-cards',
  'ui:quiz',
])

export function parsePartialWidgetBlock(language: string, raw: string): WidgetSpec | null {
  const normalized = language
    .replace(/^language-/i, '')
    .trim()
    .toLowerCase()
  if (!STREAMABLE_UI_KINDS.has(normalized)) return null
  const partial = extractPartialJsonObject(raw)
  if (!partial) return null
  return parseWidgetBlock(normalized, JSON.stringify(partial))
}

export function cardSkeletonLabel(kind: string): string {
  const normalized = kind
    .replace(/^language-/i, '')
    .trim()
    .toLowerCase()
  return CARD_SKELETON_LABELS[normalized] ?? '正在核对并生成可视化视图…'
}

export function parseWidgetBlock(language: string, raw: string): WidgetSpec | null {
  return parseWidgetBlockWithReason(language, raw).spec
}

export function parseWidgetBlockWithReason(language: string, raw: string): WidgetParseResult {
  const normalized = language
    .replace(/^language-/, '')
    .trim()
    .toLowerCase()
  if (!normalized.startsWith('ui:')) return { spec: null }
  const kind = normalized.slice(3)
  let parsed: unknown
  try {
    parsed = JSON.parse(raw)
  } catch {
    return { spec: null, kind: normalized, reason: 'invalid_json' }
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    return { spec: null, kind: normalized, reason: 'not_object' }
  }
  const data = parsed as Record<string, unknown>

  const ok = (spec: WidgetSpec): WidgetParseResult => ({ spec, kind: normalized })
  const fail = (reason: string): WidgetParseResult => ({ spec: null, kind: normalized, reason })

  if (kind === 'metric-cards' && Array.isArray(data.items)) {
    const items: MetricCardItem[] = []
    for (const entry of data.items) {
      if (!entry || typeof entry !== 'object') continue
      const row = entry as Record<string, unknown>
      const label = asString(row.label)
      const value = asString(row.value)
      if (!label || !value) continue
      const tone =
        row.tone === 'success' || row.tone === 'warn' || row.tone === 'danger'
          ? row.tone
          : 'neutral'
      items.push({ label, value, sub: asString(row.sub), tone })
    }
    if (!items.length) return fail('no_valid_items')
    return ok({ type: 'metric-cards', title: asString(data.title), items })
  }

  if (kind === 'tier-list' && Array.isArray(data.items)) {
    const items: TierListItem[] = []
    for (const entry of data.items) {
      if (!entry || typeof entry !== 'object') continue
      const row = entry as Record<string, unknown>
      const label = asString(row.label)
      const desc = asString(row.desc)
      if (!label || !desc) continue
      const level =
        row.level === 'safe' ||
        row.level === 'warn' ||
        row.level === 'danger' ||
        row.level === 'critical'
          ? row.level
          : 'safe'
      items.push({ label, desc, level, tag: asString(row.tag) })
    }
    if (!items.length) return fail('no_valid_items')
    return ok({ type: 'tier-list', title: asString(data.title), items })
  }

  if (kind === 'calculator' && data.inputs && typeof data.inputs === 'object') {
    const calcKind = data.kind
    if (
      calcKind !== 'solvency' &&
      calcKind !== 'overdue_classification' &&
      calcKind !== 'capital_adequacy'
    )
      return fail('unknown_calculator_kind')
    const rawInputs = data.inputs as Record<string, unknown>
    const required = {
      solvency: ['core', 'actual', 'minimum'],
      capital_adequacy: ['cet1', 'tier1', 'total', 'rwa'],
      overdue_classification: ['days', 'technical'],
    }[calcKind]
    const inputs: CalculatorSpec['inputs'] = {}
    for (const k of required) {
      const v = rawInputs[k]
      if (
        typeof v !== 'number' &&
        !(typeof v === 'string' && /^(?:\d+|\d*\.\d+)(?:e[+-]?\d+)?$/i.test(v))
      )
        return fail('invalid_calc_input')
      if (asNumber(v, -1) < 0) return fail('negative_calc_input')
      inputs[k] = calcKind === 'solvency' ? solvencyAmount(v) : asNumber(v)
    }
    if (calcKind === 'solvency' && !inputs.minimum) return fail('invalid_calc_denominator')
    if (calcKind === 'capital_adequacy' && !inputs.rwa) return fail('invalid_calc_denominator')
    if (
      calcKind === 'overdue_classification' &&
      (!Number.isSafeInteger(inputs.days) || ![0, 1].includes(Number(inputs.technical)))
    )
      return fail('invalid_calc_input')
    return ok({
      type: 'calculator',
      kind: calcKind,
      title: asString(data.title),
      unit: asString(data.unit) ?? (calcKind === 'overdue_classification' ? '天' : '亿元'),
      buffer_pct: asNumber(data.buffer_pct, 2.5),
      inputs,
      risk_rating: asString(data.risk_rating) ?? null,
    })
  }

  if (kind === 'timeline' && Array.isArray(data.events)) {
    const events: TimelineEvent[] = []
    for (const entry of data.events) {
      if (!entry || typeof entry !== 'object') continue
      const row = entry as Record<string, unknown>
      const date = asString(row.date)
      const title = asString(row.title)
      if (!date || !title) continue
      const status =
        row.status === 'current' || row.status === 'repealed' || row.status === 'upcoming'
          ? row.status
          : 'past'
      events.push({ date, title, desc: asString(row.desc), status })
    }
    if (!events.length) return fail('no_valid_items')
    return ok({ type: 'timeline', title: asString(data.title), events })
  }

  if (kind === 'checklist' && Array.isArray(data.items)) {
    const items: ChecklistItem[] = []
    for (const entry of data.items) {
      if (!entry || typeof entry !== 'object') continue
      const row = entry as Record<string, unknown>
      const text = asString(row.text)
      if (!text) continue
      items.push({ text, basis: asString(row.basis) })
    }
    if (!items.length) return fail('no_valid_items')
    return ok({
      type: 'checklist',
      title: asString(data.title) ?? '合规自查清单',
      items,
    })
  }

  if (kind === 'doc-card') {
    const rawItems = Array.isArray(data.items) ? data.items : [data]
    const items: DocCardItem[] = []
    for (const entry of rawItems) {
      if (!entry || typeof entry !== 'object') continue
      const row = entry as Record<string, unknown>
      const title = asString(row.title)
      if (!title) continue
      const articles = Array.isArray(row.articles)
        ? row.articles.filter((a): a is string => typeof a === 'string' && a.trim().length > 0)
        : undefined
      items.push({
        title,
        number: asString(row.number),
        issuer: asString(row.issuer),
        effective_date: asString(row.effective_date),
        status: asString(row.status),
        summary: asString(row.summary),
        articles: articles?.length ? articles : undefined,
      })
    }
    if (!items.length) return fail('no_valid_items')
    return ok({ type: 'doc-card', title: asString(data.title), items })
  }

  if (kind === 'comparison' && Array.isArray(data.rows)) {
    const left_title = asString(data.left_title)
    const right_title = asString(data.right_title)
    if (!left_title || !right_title) return fail('missing_comparison_titles')
    const rows: ComparisonRow[] = []
    for (const entry of data.rows) {
      if (!entry || typeof entry !== 'object') continue
      const row = entry as Record<string, unknown>
      const label = asString(row.label)
      const left = asString(row.left)
      const right = asString(row.right)
      if (!label || !left || !right) continue
      rows.push({ label, left, right })
    }
    if (!rows.length) return fail('no_valid_items')
    return ok({
      type: 'comparison',
      title: asString(data.title),
      left_title,
      right_title,
      rows,
      takeaway: asString(data.takeaway),
    })
  }

  if (kind === 'relation-cards' && Array.isArray(data.items)) {
    const source = asString(data.source)
    if (!source) return fail('missing_relation_source')
    const items: RelationCardItem[] = []
    for (const entry of data.items) {
      if (!entry || typeof entry !== 'object') continue
      const row = entry as Record<string, unknown>
      const relation = asString(row.relation)
      const target = asString(row.target)
      if (!relation || !target) continue
      items.push({
        relation,
        target,
        status: asString(row.status),
        note: asString(row.note),
      })
    }
    if (!items.length) return fail('no_valid_items')
    return ok({ type: 'relation-cards', title: asString(data.title), source, items })
  }

  if (kind === 'deadline') {
    if (data.mode === 'span') {
      const start_date = asString(data.start_date)
      const end_date = asString(data.end_date)
      if (!start_date || !end_date) return fail('missing_deadline_dates')
      return ok({
        type: 'deadline',
        mode: 'span',
        title: asString(data.title) ?? '法定期限区间',
        start_date,
        start_label: asString(data.start_label),
        end_date,
        end_label: asString(data.end_label),
        note: asString(data.note),
      })
    }
    if (Array.isArray(data.items)) {
      const items: DeadlineCalendarItem[] = []
      for (const entry of data.items) {
        if (!entry || typeof entry !== 'object') continue
        const row = entry as Record<string, unknown>
        const month = asString(row.month)
        const day = asString(row.day)
        const title = asString(row.title)
        if (!month || !day || !title) continue
        items.push({ month, day, title, desc: asString(row.desc) })
      }
      if (!items.length) return fail('no_valid_items')
      return ok({
        type: 'deadline',
        mode: 'calendar',
        title: asString(data.title),
        items,
        note: asString(data.note),
      })
    }
  }

  if (kind === 'layers' && Array.isArray(data.items)) {
    const mode = data.mode === 'hierarchy' ? 'hierarchy' : 'stack'
    const items: LayerItem[] = []
    for (const entry of data.items) {
      if (!entry || typeof entry !== 'object') continue
      const row = entry as Record<string, unknown>
      const title = asString(row.title)
      if (!title) continue
      const tone =
        row.tone === 'primary' || row.tone === 'secondary' || row.tone === 'muted'
          ? row.tone
          : 'secondary'
      items.push({
        title,
        desc: asString(row.desc),
        badge: asString(row.badge),
        tone,
      })
    }
    if (!items.length) return fail('no_valid_items')
    return ok({
      type: 'layers',
      mode,
      title: asString(data.title),
      items,
      note: asString(data.note),
    })
  }

  if (kind === 'quiz' && Array.isArray(data.questions)) {
    const questions: QuizQuestion[] = []
    for (const entry of data.questions) {
      if (!entry || typeof entry !== 'object') continue
      const row = entry as Record<string, unknown>
      const question = asString(row.question)
      const options = Array.isArray(row.options)
        ? row.options.filter((o): o is string => typeof o === 'string' && o.trim().length > 0)
        : []
      const answer = typeof row.answer === 'number' ? Math.floor(row.answer) : -1
      if (!question || options.length < 2 || answer < 0 || answer >= options.length) continue
      questions.push({
        question,
        options,
        answer,
        explanation: asString(row.explanation),
        basis: asString(row.basis),
      })
    }
    if (!questions.length) return fail('no_valid_items')
    return ok({
      type: 'quiz',
      title: asString(data.title) ?? '金融制度知识测验',
      questions,
    })
  }

  if (kind === 'version-diff' && Array.isArray(data.items)) {
    const items: VersionDiffItem[] = []
    for (const entry of data.items) {
      if (!entry || typeof entry !== 'object') continue
      const row = entry as Record<string, unknown>
      const article = asString(row.article)
      if (!article) continue
      const change_type =
        row.change_type === 'added' || row.change_type === 'removed' ? row.change_type : 'modified'
      const old_text = asString(row.old_text) ?? asString(row.base_content)
      const new_text = asString(row.new_text) ?? asString(row.target_content)
      if (!old_text && !new_text) continue
      items.push({ article, change_type, old_text, new_text })
    }
    if (!items.length) return fail('no_valid_items')
    let summary: VersionDiffSummary | undefined
    if (data.summary && typeof data.summary === 'object') {
      const s = data.summary as Record<string, unknown>
      summary = {
        added: asNumber(s.added ?? s.added_count, 0),
        removed: asNumber(s.removed ?? s.removed_count, 0),
        modified: asNumber(s.modified ?? s.modified_count, 0),
        unchanged:
          typeof (s.unchanged ?? s.unchanged_count) === 'number'
            ? asNumber(s.unchanged ?? s.unchanged_count, 0)
            : undefined,
      }
    }
    return ok({
      type: 'version-diff',
      title: asString(data.title),
      document: asString(data.document),
      base_label: asString(data.base_label) ?? '旧版',
      target_label: asString(data.target_label) ?? '新版',
      summary,
      items,
      truncated: Boolean(data.truncated),
    })
  }

  if (kind === 'evidence-matrix' && Array.isArray(data.columns) && Array.isArray(data.rows)) {
    const columns = data.columns.map((c) => asString(c)).filter((c): c is string => Boolean(c))
    if (!columns.length) return fail('missing_columns')
    const rows: EvidenceMatrixRow[] = []
    for (const entry of data.rows) {
      if (!entry || typeof entry !== 'object') continue
      const row = entry as Record<string, unknown>
      const dimension = asString(row.dimension) ?? asString(row.label)
      if (!dimension || !Array.isArray(row.cells)) continue
      const cells: EvidenceMatrixCell[] = columns.map((_, idx) => {
        const rawCell = row.cells instanceof Array ? row.cells[idx] : undefined
        if (typeof rawCell === 'string') {
          const s = rawCell.trim().toLowerCase()
          const status =
            s === 'supported' || s === 'yes' || s === '✓'
              ? 'supported'
              : s === 'partial'
                ? 'partial'
                : 'missing'
          return { status }
        }
        if (rawCell && typeof rawCell === 'object') {
          const c = rawCell as Record<string, unknown>
          const status = c.status === 'supported' || c.status === 'partial' ? c.status : 'missing'
          return { status, note: asString(c.note) }
        }
        return { status: 'missing' }
      })
      rows.push({ dimension, cells })
    }
    if (!rows.length) return fail('no_valid_items')
    const suggested_sources: EvidenceMatrixSource[] = []
    if (Array.isArray(data.suggested_sources)) {
      for (const entry of data.suggested_sources) {
        if (!entry || typeof entry !== 'object') continue
        const s = entry as Record<string, unknown>
        const name = asString(s.name)
        if (!name) continue
        suggested_sources.push({ name, desc: asString(s.desc) })
      }
    }
    return ok({
      type: 'evidence-matrix',
      title: asString(data.title) ?? '问题证据覆盖情况',
      columns,
      rows,
      suggested_sources: suggested_sources.length ? suggested_sources : undefined,
      note: asString(data.note),
    })
  }

  if (kind === 'chart' && Array.isArray(data.labels) && Array.isArray(data.series)) {
    const labels = data.labels.map((l) => asString(l)).filter((l): l is string => Boolean(l))
    if (!labels.length) return fail('missing_labels')
    const series: ChartSeries[] = []
    for (const entry of data.series) {
      if (!entry || typeof entry !== 'object') continue
      const row = entry as Record<string, unknown>
      const name = asString(row.name)
      if (!name || !Array.isArray(row.values)) continue
      const values = labels.map((_, idx) => {
        const rawVal = row.values instanceof Array ? row.values[idx] : null
        if (rawVal === null || rawVal === undefined || rawVal === '') return null
        const num = typeof rawVal === 'number' ? rawVal : Number(rawVal)
        return Number.isFinite(num) ? num : null
      })
      if (!values.some((v) => v !== null)) continue
      const tone =
        row.tone === 'primary' ||
        row.tone === 'secondary' ||
        row.tone === 'accent' ||
        row.tone === 'muted'
          ? row.tone
          : series.length === 0
            ? 'primary'
            : series.length === 1
              ? 'secondary'
              : 'accent'
      series.push({ name, values, tone })
    }
    if (!series.length) return fail('no_valid_series')
    const thresholds: ChartThreshold[] = []
    if (Array.isArray(data.thresholds)) {
      for (const entry of data.thresholds) {
        if (!entry || typeof entry !== 'object') continue
        const t = entry as Record<string, unknown>
        const label = asString(t.label)
        const val = typeof t.value === 'number' ? t.value : Number(t.value)
        if (!label || !Number.isFinite(val)) continue
        const tone =
          t.tone === 'danger' || t.tone === 'warn' || t.tone === 'safe' ? t.tone : 'danger'
        thresholds.push({ label, value: val, tone })
      }
    }
    return ok({
      type: 'chart',
      title: asString(data.title),
      chart_type: data.chart_type === 'bar' ? 'bar' : 'line',
      unit: asString(data.unit) ?? '',
      labels,
      series,
      thresholds: thresholds.length ? thresholds : undefined,
      note: asString(data.note),
    })
  }

  return fail('missing_required_fields_or_unknown_kind')
}

export function stripWidgetBlocksForCopy(markdown: string, completed = true): string {
  return markdown.replace(/^```ui:[a-z0-9_-]+[ \t]*\n([\s\S]*?)\n```$/gim, (full, body: string) => {
    const langMatch = /^```(ui:[a-z0-9_-]+)/i.exec(full)
    const spec = langMatch ? parseWidgetBlock(langMatch[1], body) : null
    if (!spec) return ''
    if (spec.type === 'calculator' || spec.type === 'deadline') {
      if (!completed || full !== `\`\`\`ui:${spec.type}\n${body}\n\`\`\``) return ''
      if (spec.type === 'calculator') return originalCalculation(spec, markdown)
    }
    if (spec.type === 'metric-cards') {
      return [
        spec.title,
        ...spec.items.map((i) => `- ${i.label}：${i.value}${i.sub ? `（${i.sub}）` : ''}`),
      ]
        .filter(Boolean)
        .join('\n')
    }
    if (spec.type === 'tier-list') {
      return spec.items
        .map((i) => `- ${i.label}${i.tag ? ` [${i.tag}]` : ''}：${i.desc}`)
        .join('\n')
    }
    if (spec.type === 'timeline') {
      return [
        spec.title,
        ...spec.events.map((e) => `- ${e.date} ${e.title}${e.desc ? `：${e.desc}` : ''}`),
      ]
        .filter(Boolean)
        .join('\n')
    }
    if (spec.type === 'checklist') {
      return [
        spec.title,
        ...spec.items.map((i) => `- [ ] ${i.text}${i.basis ? `（依据：${i.basis}）` : ''}`),
      ].join('\n')
    }
    if (spec.type === 'doc-card') {
      return spec.items
        .map(
          (i) =>
            `- 《${i.title}》${i.number ? `（${i.number}）` : ''}${i.summary ? `：${i.summary}` : ''}`,
        )
        .join('\n')
    }
    if (spec.type === 'comparison') {
      return [
        spec.title,
        ...spec.rows.map(
          (r) => `- ${r.label}｜${spec.left_title}：${r.left}；${spec.right_title}：${r.right}`,
        ),
        spec.takeaway,
      ]
        .filter(Boolean)
        .join('\n')
    }
    if (spec.type === 'relation-cards') {
      return spec.items
        .map(
          (i) => `- ${spec.source} —[${i.relation}]→ ${i.target}${i.note ? `（${i.note}）` : ''}`,
        )
        .join('\n')
    }
    if (spec.type === 'deadline') {
      if (spec.mode === 'span') {
        return [
          spec.title,
          `${spec.start_label ?? '起始日'}：${spec.start_date}`,
          `${spec.end_label ?? '结束日'}：${spec.end_date}`,
          spec.note,
        ]
          .filter(Boolean)
          .join('\n')
      }
      return [
        spec.title,
        ...spec.items.map((i) => `- ${i.month}${i.day}日 ${i.title}${i.desc ? `：${i.desc}` : ''}`),
        spec.note,
      ]
        .filter(Boolean)
        .join('\n')
    }
    if (spec.type === 'layers') {
      return spec.items.map((i) => `- ${i.title}${i.desc ? `（${i.desc}）` : ''}`).join('\n')
    }
    if (spec.type === 'quiz') {
      return spec.questions.map((q, idx) => `${idx + 1}. ${q.question}`).join('\n')
    }
    if (spec.type === 'version-diff') {
      const changeLabels = { modified: '修订', added: '新增', removed: '删除' } as const
      return spec.items
        .map((item) => {
          const head = `- ${item.article} [${changeLabels[item.change_type]}]`
          if (item.change_type === 'added') return `${head} 新版：${item.new_text ?? ''}`
          if (item.change_type === 'removed') return `${head} 旧版：${item.old_text ?? ''}`
          return `${head}\n  旧版：${item.old_text ?? ''}\n  新版：${item.new_text ?? ''}`
        })
        .join('\n')
    }
    if (spec.type === 'evidence-matrix') {
      const statusLabels = {
        supported: '有依据',
        partial: '部分依据',
        missing: '缺少依据',
      } as const
      return spec.rows
        .map(
          (row) =>
            `- ${row.dimension}：` +
            row.cells
              .map(
                (cell, idx) =>
                  `${spec.columns[idx] ?? ''}=${statusLabels[cell.status]}${cell.note ? `（${cell.note}）` : ''}`,
              )
              .join('；'),
        )
        .join('\n')
    }
    if (spec.type === 'chart') {
      const unit = spec.unit ?? ''
      const lines = spec.series.map(
        (s) =>
          `- ${s.name}：` +
          spec.labels
            .map(
              (label, idx) =>
                `${label} ${s.values[idx] !== null ? `${s.values[idx]}${unit}` : '—'}`,
            )
            .join('，'),
      )
      if (spec.thresholds?.length) {
        lines.push(
          `- 监管阈值：${spec.thresholds.map((t) => `${t.label}（${t.value}${unit}）`).join('；')}`,
        )
      }
      return lines.join('\n')
    }
    return ''
  })
}

// Replay the delivered inputs through the same functions as the live widget.
// Local edits are a simulation and must not overwrite the source-bound answer.
function originalCalculation(spec: CalculatorSpec, markdown: string) {
  const { inputs, unit } = spec
  if (spec.kind === 'overdue_classification') {
    const technical = Number(inputs.technical) === 1
    const result = computeOverdueClassification(Number(inputs.days), technical)
    return [
      spec.title ?? '贷款逾期风险分类测算',
      `原始输入：逾期 ${inputs.days} 天；操作性/技术性原因：${technical ? '是' : '否'}`,
      `仅按逾期天数：${result.conclusion}（${result.rule}）`,
    ].join('\n')
  }
  if (spec.kind === 'solvency') {
    const { core, actual, minimum } = inputs
    const result = computeSolvency({ core, actual, minimum }, spec.risk_rating)
    return [
      spec.title ?? '偿付能力充足率测算',
      `原始输入（${unit}）：核心资本 ${core}；实际资本 ${actual}；最低资本 ${minimum}；风险综合评级 ${spec.risk_rating || '未提供'}`,
      ...result.rows.map((r) => `- ${r.label} ${r.display}%（监管底线 ${r.min}%）：${r.status}`),
      `第二十三条 · ${result.keyReview ? '属于重点核查对象' : '未触发重点核查条件'}`,
      `第八条 · ${result.conclusion}`,
    ].join('\n')
  }
  const original = `原始输入（${unit}）：核心一级资本净额 ${inputs.cet1}；一级资本净额 ${inputs.tier1}；资本净额 ${inputs.total}；风险加权资产 ${inputs.rwa}`
  if (hasMatchingCapitalTable(markdown, spec)) return original
  const result = capitalResult(spec)
  return [
    spec.title ?? '资本充足率测算',
    original,
    ...result.rows.map(
      (r) =>
        `- ${r.label} ${r.display}%（最低 ${r.min}% · 含储备/附加资本 ${r.withBuffer}%）：${r.status}`,
    ),
    result.conclusion,
  ].join('\n')
}

function capitalResult({ inputs, buffer_pct }: CalculatorSpec) {
  return computeCapitalAdequacy(
    {
      cet1: Number(inputs.cet1),
      tier1: Number(inputs.tier1),
      total: Number(inputs.total),
      rwa: Number(inputs.rwa),
    },
    buffer_pct,
  )
}

// Only collapse a duplicate simulation behind the actual table it repeats.
// Other units, partial inputs, approximate values or a differing comparison keep
// the ordinary independent widget. The table and all scope caveats stay visible.
export function hasMatchingCapitalTable(markdown: string, spec: CalculatorSpec) {
  if (spec.kind !== 'capital_adequacy' || spec.unit !== '亿元') return false
  const prefix = markdown.split('```ui:calculator\n')
  if (prefix.length !== 2 || !prefix[0].includes(`风险加权资产（${spec.inputs.rwa}亿元）`))
    return false
  const table = prefix[0]
    .split('\n\n')
    .find((part) =>
      part.startsWith('| 资本层级 | 试算充足率 | 最低线 | 含储备线 | 缺口（亿元） |\n'),
    )
  const rows = table?.split('\n')
  if (!rows || rows.length !== 5 || rows[1] !== '| --- | --- | --- | --- | --- |') return false
  return capitalResult(spec).rows.every((r, i) => {
    const label = ['核心一级', '一级', '总资本'][i]
    const min = `${r.meetsMin ? '达到' : '低于'}${r.min}%`
    const combined = `${r.meetsBuffer ? '达到' : '低于'}${r.withBuffer}%`
    return rows[i + 2].startsWith(`| ${label} | ${Number(r.display)}% | ${min} | ${combined} | `)
  })
}

// Preserve decimal text before Number() can turn a strict shortfall into equality.
function solvencyAmount(value: unknown) {
  if (typeof value !== 'string') return asNumber(value)
  const text = value.trim()
  if (!/^(?:\d+|\d*\.\d+)(?:e[+-]?\d+)?$/i.test(text) || !asNumber(text)) return 0
  return text
}

function checkRatio(amount: number | string, base: number | string, min: number, buffer = 0) {
  // 按十进制输入对齐小数位后交叉相乘，避免 0.0055 / 0.11 刚好达标却被浮点误差判成不足。
  const parts = [amount, base, buffer].map((value) => {
    const [mantissa, exponent = '0'] = String(value).split(/e/i)
    const [whole, fraction = ''] = mantissa.split('.')
    return { units: BigInt(whole + fraction), places: fraction.length - Number(exponent) }
  })
  const scale = Math.max(0, ...parts.map((part) => part.places))
  const one = 10n ** BigInt(scale)
  const [numerator, denominator, extra] = parts.map(
    ({ units, places }) => units * 10n ** BigInt(scale - places),
  )
  const threshold = BigInt(min) * one + extra
  const meetsMin = denominator > 0n && numerator * 100n >= denominator * BigInt(min)
  const meetsBuffer = denominator > 0n && numerator * 100n * one >= denominator * threshold
  const withBuffer = Number(`${threshold}e-${scale}`)
  // Divide before converting to float so that 23.9998 / 20 displays 119.999%.
  const scaled = denominator > 0n ? (numerator * 100n * 10n ** 24n) / denominator : 0n
  let value = Number(`${scaled}e-24`)
  const preserves = (n: number) => n >= min === meetsMin && n >= withBuffer === meetsBuffer
  // At two places the only exact binary ties are odd eighths. Match Python's round-to-even.
  const tie = (value * 8) % 2 === 1
  let display = (tie ? Math.round(value * 50) / 50 : value).toFixed(2)
  if (denominator > 0n && !preserves(Number(display))) {
    if (!preserves(value)) {
      // Positive ratios only. Mirror math.nextafter when even the raw float crosses a line.
      const ratio = new Float64Array([value])
      const bits = new BigUint64Array(ratio.buffer)
      const roundedUp = (value >= min && !meetsMin) || (value >= withBuffer && !meetsBuffer)
      bits[0] += roundedUp ? -1n : 1n
      value = ratio[0]
    }
    display = String(value)
  }
  return { value, display, meetsMin, withBuffer, meetsBuffer }
}

export function computeCapitalAdequacy(
  inputs: { cet1: number; tier1: number; total: number; rwa: number },
  bufferPct: number,
) {
  const safeRwa = inputs.rwa > 0 ? inputs.rwa : 0
  const rows = [
    { key: 'cet1', label: '核心一级资本充足率', amount: inputs.cet1, min: 5, maxScale: 14 },
    { key: 'tier1', label: '一级资本充足率', amount: inputs.tier1, min: 6, maxScale: 15 },
    { key: 'total', label: '资本充足率', amount: inputs.total, min: 8, maxScale: 16 },
  ].map(({ amount, ...row }) => {
    const ratio = checkRatio(amount, safeRwa, row.min, bufferPct)
    const { meetsMin, meetsBuffer } = ratio
    const status = meetsBuffer ? '达标' : meetsMin ? '储备资本不足' : '未达最低要求'
    const tone: 'success' | 'warn' | 'danger' = meetsBuffer
      ? 'success'
      : meetsMin
        ? 'warn'
        : 'danger'
    return { ...row, ...ratio, status, tone }
  })
  const allMin = rows.every((r) => r.meetsMin)
  const allBuf = rows.every((r) => r.meetsBuffer)
  const conclusion =
    safeRwa <= 0
      ? '请输入大于 0 的风险加权资产'
      : allBuf
        ? '满足基础最低要求及储备/附加资本要求'
        : allMin
          ? '满足基础最低要求，但储备/附加资本不足'
          : '未满足基础最低资本要求'
  return { rows, conclusion, allMin, allBuf }
}

export function computeSolvency(
  inputs: { core: number | string; actual: number | string; minimum: number | string },
  riskRating?: string | null,
) {
  const safeMin = solvencyAmount(inputs.minimum)
  const rows = [
    {
      key: 'core',
      label: '核心偿付能力充足率',
      amount: inputs.core,
      min: 50,
      review: 60,
      maxScale: 200,
    },
    {
      key: 'actual',
      label: '综合偿付能力充足率',
      amount: inputs.actual,
      min: 100,
      review: 120,
      maxScale: 250,
    },
  ].map(({ amount, review, ...row }) => {
    const { value, display, meetsMin, meetsBuffer } = checkRatio(
      solvencyAmount(amount),
      safeMin,
      row.min,
      review - row.min,
    )
    return {
      ...row,
      value,
      display,
      meetsMin,
      belowReview: !meetsBuffer,
      status: meetsMin ? '达标' : '未达监管底线',
      tone: (meetsMin ? 'success' : 'danger') as 'success' | 'danger',
    }
  })
  const rating = (riskRating ?? '').trim().toUpperCase().replace(/类$/, '').trim()
  const ratingOk = ['AAA', 'AA', 'A', 'BBB', 'BB', 'B', 'C', 'D'].includes(rating)
    ? rating !== 'C' && rating !== 'D'
    : null
  const ratiosOk = rows.every((r) => r.meetsMin)
  const conclusion = !safeMin
    ? '请输入大于 0 的最低资本'
    : ratiosOk && ratingOk === true
      ? '三项偿付能力监管指标均达标'
      : ratiosOk && ratingOk === false
        ? `充足率达标，但风险综合评级（${rating}）未达 B 类及以上`
        : ratiosOk
          ? '充足率指标达标（还须满足风险综合评级 B 类及以上）'
          : '偿付能力充足率未达监管底线'
  const keyReview = safeMin ? rows.some((row) => row.belowReview) : null
  return { rows, conclusion, rating, ratingOk, keyReview }
}

export function computeOverdueClassification(days: number, technicalOverdue: boolean) {
  const d = Math.max(0, Math.floor(Number.isFinite(days) ? days : 0))
  if (d > 360) {
    return {
      tier: '损失类',
      tierIndex: 4,
      tone: 'danger' as const,
      rule: '第十三条（逾期超过360天）',
      conclusion: '至少损失类',
    }
  }
  if (d > 270) {
    return {
      tier: '可疑类',
      tierIndex: 3,
      tone: 'danger' as const,
      rule: '第十二条（逾期超过270天）',
      conclusion: '至少可疑类',
    }
  }
  if (d > 90) {
    return {
      tier: '次级类',
      tierIndex: 2,
      tone: 'warn' as const,
      rule: '第十一条（逾期超过90天）',
      conclusion: '至少次级类',
    }
  }
  if (d > 0) {
    if (technicalOverdue && d <= 7) {
      return {
        tier: '正常类',
        tierIndex: 0,
        tone: 'success' as const,
        rule: '第十条第一项但书（技术性/操作性原因7天内短期逾期例外）',
        conclusion: '可不因本项划为关注类，不能据此确定最终分类',
      }
    }
    return {
      tier: '关注类',
      tierIndex: 1,
      tone: 'warn' as const,
      rule: '第十条（逾期未超过90天）',
      conclusion: '至少关注类',
    }
  }
  return {
    tier: '正常类',
    tierIndex: 0,
    tone: 'success' as const,
    rule: '未逾期',
    conclusion: '仅凭此项未触发下调，不能据此确定最终分类',
  }
}

function MetricCardsWidget({ spec }: { spec: MetricCardsSpec }) {
  return (
    <div
      className="chat-widget chat-widget-metrics"
      role="region"
      aria-label={spec.title ?? '核心指标'}
    >
      {spec.title && <div className="chat-widget-title">{spec.title}</div>}
      <div className="chat-widget-metrics-grid">
        {spec.items.map((item) => (
          <div key={item.label} className={`chat-metric-card tone-${item.tone ?? 'neutral'}`}>
            <span className="chat-metric-label">{item.label}</span>
            <strong className="chat-metric-value">{item.value}</strong>
            {item.sub && <span className="chat-metric-sub">{item.sub}</span>}
          </div>
        ))}
      </div>
    </div>
  )
}

function TierListWidget({ spec }: { spec: TierListSpec }) {
  return (
    <div
      className="chat-widget chat-widget-tiers"
      role="region"
      aria-label={spec.title ?? '分级标准'}
    >
      {spec.title && <div className="chat-widget-title">{spec.title}</div>}
      <ul className="chat-tier-list">
        {spec.items.map((item) => (
          <li key={item.label} className={`chat-tier-item level-${item.level ?? 'safe'}`}>
            <span className="chat-tier-bar" aria-hidden="true" />
            <strong className="chat-tier-label">{item.label}</strong>
            <span className="chat-tier-desc">{item.desc}</span>
            {item.tag && <span className="chat-tier-tag">{item.tag}</span>}
          </li>
        ))}
      </ul>
    </div>
  )
}

export type DiffSegment = {
  kind: 'same' | 'del' | 'add'
  text: string
}

/** 轻量无依赖条文行内差异计算：先剥离公共前后缀，中间段较短时跑字符级 LCS。 */
export function computeTextDiff(oldText: string, newText: string): DiffSegment[] {
  if (oldText === newText) return oldText ? [{ kind: 'same', text: oldText }] : []
  if (!oldText) return [{ kind: 'add', text: newText }]
  if (!newText) return [{ kind: 'del', text: oldText }]

  const a = Array.from(oldText)
  const b = Array.from(newText)
  let prefix = 0
  const minLen = Math.min(a.length, b.length)
  while (prefix < minLen && a[prefix] === b[prefix]) prefix++

  let suffix = 0
  while (suffix < minLen - prefix && a[a.length - 1 - suffix] === b[b.length - 1 - suffix]) {
    suffix++
  }

  const midA = a.slice(prefix, a.length - suffix)
  const midB = b.slice(prefix, b.length - suffix)
  const raw: DiffSegment[] = []
  if (prefix > 0) raw.push({ kind: 'same', text: a.slice(0, prefix).join('') })

  if (midA.length === 0) {
    if (midB.length > 0) raw.push({ kind: 'add', text: midB.join('') })
  } else if (midB.length === 0) {
    raw.push({ kind: 'del', text: midA.join('') })
  } else if (midA.length * midB.length <= 40_000) {
    const m = midA.length
    const n = midB.length
    const dp = new Uint16Array((m + 1) * (n + 1))
    const stride = n + 1
    for (let i = m - 1; i >= 0; i--) {
      for (let j = n - 1; j >= 0; j--) {
        dp[i * stride + j] =
          midA[i] === midB[j]
            ? dp[(i + 1) * stride + (j + 1)] + 1
            : Math.max(dp[(i + 1) * stride + j], dp[i * stride + (j + 1)])
      }
    }
    let i = 0
    let j = 0
    while (i < m && j < n) {
      if (midA[i] === midB[j]) {
        raw.push({ kind: 'same', text: midA[i] })
        i++
        j++
      } else if (dp[(i + 1) * stride + j] >= dp[i * stride + (j + 1)]) {
        raw.push({ kind: 'del', text: midA[i] })
        i++
      } else {
        raw.push({ kind: 'add', text: midB[j] })
        j++
      }
    }
    while (i < m) raw.push({ kind: 'del', text: midA[i++] })
    while (j < n) raw.push({ kind: 'add', text: midB[j++] })
  } else {
    raw.push({ kind: 'del', text: midA.join('') })
    raw.push({ kind: 'add', text: midB.join('') })
  }

  if (suffix > 0) raw.push({ kind: 'same', text: a.slice(a.length - suffix).join('') })

  const merged: DiffSegment[] = []
  for (const seg of raw) {
    if (!seg.text) continue
    const last = merged.at(-1)
    if (last && last.kind === seg.kind) last.text += seg.text
    else merged.push({ ...seg })
  }
  return merged
}

function CalculatorWidget({
  spec,
  onFollowUp,
}: {
  spec: CalculatorSpec
  onFollowUp?: (question: string) => void
}) {
  const [values, setValues] = useState(() => ({ ...spec.inputs }))
  const [rating, setRating] = useState(spec.risk_rating ?? '')

  function setField(key: string, raw: string) {
    const value = spec.kind === 'solvency' ? solvencyAmount(raw) : asNumber(raw)
    setValues((prev) => ({ ...prev, [key]: value }))
  }

  if (spec.kind === 'overdue_classification') {
    const days = Number(values.days ?? 0)
    const technical = Number(values.technical ?? 0) > 0
    const res = computeOverdueClassification(days, technical)
    const segments = ['未触发', '关注', '次级', '可疑', '损失']
    return (
      <div
        className="chat-widget chat-widget-calc"
        role="region"
        aria-label={spec.title ?? '贷款逾期风险分类测算'}
      >
        <div className="chat-widget-head">
          <div className="chat-widget-title">{spec.title ?? '贷款逾期天数（可调整）'}</div>
          <strong className="chat-overdue-days">{days} 天</strong>
        </div>
        <div className="chat-overdue-controls">
          <input
            type="range"
            min={0}
            max={400}
            step={1}
            value={Math.min(400, days)}
            aria-label="调整贷款逾期天数"
            onChange={(e) => setField('days', e.target.value)}
            className="chat-overdue-slider"
          />
          <div className="chat-overdue-ticks">
            <span className="chat-overdue-tick" style={{ left: '0%' }}>
              0
            </span>
            <span className="chat-overdue-tick is-mid" style={{ left: '22.5%' }}>
              90
            </span>
            <span className="chat-overdue-tick is-mid" style={{ left: '67.5%' }}>
              270
            </span>
            <span className="chat-overdue-tick is-end" style={{ left: '90%' }}>
              360
            </span>
          </div>
          <div className="chat-overdue-segments">
            {segments.map((name, idx) => (
              <div
                key={name}
                className={`chat-overdue-seg seg-${idx}${res.tierIndex === idx ? ' is-active' : ''}`}
              >
                <span className="chat-overdue-seg-bar" />
                <span className="chat-overdue-seg-name">{name}</span>
              </div>
            ))}
          </div>
          <label className="chat-overdue-tech">
            <input
              type="checkbox"
              className="ui-checkbox"
              checked={technical}
              onChange={(e) =>
                setValues((prev) => ({ ...prev, technical: e.target.checked ? 1 : 0 }))
              }
            />
            <span>属于系统故障等操作性/技术性短期逾期（7天内适用例外规定）</span>
          </label>
        </div>
        <div className="chat-calc-conclusion">
          <span>
            仅按逾期天数判断的分类下限：
            <span className={`chat-calc-status tone-${res.tone}`}> {res.conclusion}</span>
            <span className="chat-overdue-rule">（{res.rule}）</span>
          </span>
          {onFollowUp && (
            <button
              type="button"
              className="chat-widget-followup"
              onClick={() =>
                onFollowUp(
                  `当贷款逾期 ${days} 天${technical ? '（属于操作性/技术性短期逾期）' : ''}，仅按逾期天数判断为「${res.conclusion}」时，商业银行还需重点关注哪些监管要求和拨备/处置规定？`,
                )
              }
            >
              <MessageSquarePlus size={12} aria-hidden="true" />
              <span>分析监管要求</span>
            </button>
          )}
        </div>
      </div>
    )
  }

  if (spec.kind === 'solvency') {
    const result = computeSolvency(
      {
        core: values.core ?? 0,
        actual: values.actual ?? 0,
        minimum: values.minimum ?? 0,
      },
      rating,
    )
    return (
      <div
        className="chat-widget chat-widget-calc"
        role="region"
        aria-label={spec.title ?? '偿付能力测算'}
      >
        <div className="chat-widget-head">
          <div className="chat-widget-title">{spec.title ?? '偿付能力充足率测算'}</div>
          <span className="chat-widget-hint">可修改数据实时重算（单位：{spec.unit}）</span>
        </div>
        <div className="chat-calc-inputs">
          {[
            ['core', '核心资本'],
            ['actual', '实际资本'],
            ['minimum', '最低资本'],
          ].map(([key, label]) => (
            <label key={key} className="chat-calc-field">
              <span>{label}</span>
              <input
                type="number"
                min={0}
                step="any"
                value={values[key] ?? 0}
                onChange={(e) => setField(key, e.target.value)}
              />
            </label>
          ))}
          <div className="chat-calc-field">
            <span>风险综合评级</span>
            <div className="chat-calc-rating-group" role="group" aria-label="选择风险综合评级">
              {(['A', 'B', 'C', 'D'] as const).map((grade) => {
                const active = rating.trim().toUpperCase().startsWith(grade)
                return (
                  <button
                    key={grade}
                    type="button"
                    className={`chat-calc-rating-btn${active ? ' is-active' : ''}`}
                    aria-pressed={active}
                    onClick={() => setRating(active ? '' : grade)}
                  >
                    {grade}类
                  </button>
                )
              })}
            </div>
          </div>
        </div>
        <div className="chat-calc-bars">
          {result.rows.map((row) => {
            const pct = Math.min(100, (row.value / row.maxScale) * 100)
            const minPos = Math.min(100, (row.min / row.maxScale) * 100)
            return (
              <div key={row.key} className="chat-calc-row">
                <div className="chat-calc-row-top">
                  <span>{row.label}</span>
                  <strong>{row.display}%</strong>
                </div>
                <div className="chat-calc-track">
                  <div className={`chat-calc-fill tone-${row.tone}`} style={{ width: `${pct}%` }} />
                  <span className="chat-calc-marker min" style={{ left: `${minPos}%` }} />
                </div>
                <div className="chat-calc-row-meta">
                  <span>监管底线 {row.min}%</span>
                  <span className={`chat-calc-status tone-${row.tone}`}>{row.status}</span>
                </div>
              </div>
            )
          })}
        </div>
        {result.keyReview !== null && (
          <div className="chat-calc-row-meta">
            第二十三条 · {result.keyReview ? '属于重点核查对象' : '未触发重点核查条件'}
          </div>
        )}
        <div className="chat-calc-conclusion">
          <span>第八条 · {result.conclusion}</span>
          {onFollowUp && (
            <button
              type="button"
              className="chat-widget-followup"
              onClick={() =>
                onFollowUp(
                  `当前保险公司核心偿付能力充足率 ${result.rows[0].display}%、综合偿付能力充足率 ${result.rows[1].display}%${result.rating ? `、风险综合评级 ${result.rating} 类` : ''}（${result.conclusion}），依据《保险公司偿付能力管理规定》会触发哪些监管措施？`,
                )
              }
            >
              <MessageSquarePlus size={12} aria-hidden="true" />
              <span>分析监管措施</span>
            </button>
          )}
        </div>
      </div>
    )
  }

  const result = computeCapitalAdequacy(
    {
      cet1: Number(values.cet1 ?? 0),
      tier1: Number(values.tier1 ?? 0),
      total: Number(values.total ?? 0),
      rwa: Number(values.rwa ?? 0),
    },
    spec.buffer_pct,
  )

  return (
    <div
      className="chat-widget chat-widget-calc"
      role="region"
      aria-label={spec.title ?? '资本充足率测算'}
    >
      <div className="chat-widget-head">
        <div className="chat-widget-title">{spec.title ?? '资本充足率测算'}</div>
        <span className="chat-widget-hint">可修改数据实时重算（单位：{spec.unit}）</span>
      </div>
      <div className="chat-calc-inputs">
        {[
          ['cet1', '核心一级资本净额'],
          ['tier1', '一级资本净额'],
          ['total', '资本净额'],
          ['rwa', '风险加权资产'],
        ].map(([key, label]) => (
          <label key={key} className="chat-calc-field">
            <span>{label}</span>
            <input
              type="number"
              min={0}
              step="any"
              value={values[key] ?? 0}
              onChange={(e) => setField(key, e.target.value)}
            />
          </label>
        ))}
      </div>
      <div className="chat-calc-bars">
        {result.rows.map((row) => {
          const pct = Math.min(100, (row.value / row.maxScale) * 100)
          const minPos = Math.min(100, (row.min / row.maxScale) * 100)
          const bufPos = Math.min(100, (row.withBuffer / row.maxScale) * 100)
          return (
            <div key={row.key} className="chat-calc-row">
              <div className="chat-calc-row-top">
                <span>{row.label}</span>
                <strong>{row.display}%</strong>
              </div>
              <div className="chat-calc-track">
                <div className={`chat-calc-fill tone-${row.tone}`} style={{ width: `${pct}%` }} />
                <span
                  className="chat-calc-marker min"
                  style={{ left: `${minPos}%` }}
                  title={`最低 ${row.min}%`}
                />
                <span
                  className="chat-calc-marker buffer"
                  style={{ left: `${bufPos}%` }}
                  title={`含储备/附加资本 ${row.withBuffer}%`}
                />
              </div>
              <div className="chat-calc-row-meta">
                <span>
                  最低 {row.min}% · 含储备资本 {row.withBuffer}%
                </span>
                <span className={`chat-calc-status tone-${row.tone}`}>{row.status}</span>
              </div>
            </div>
          )
        })}
      </div>
      <div className="chat-calc-conclusion">
        <span>测算结论：{result.conclusion}</span>
        {onFollowUp && (
          <button
            type="button"
            className="chat-widget-followup"
            onClick={() =>
              onFollowUp(
                `当前商业银行核心一级资本充足率 ${result.rows[0].display}%、一级资本充足率 ${result.rows[1].display}%、资本充足率 ${result.rows[2].display}%（${result.conclusion}），依据《商业银行资本管理办法》对应哪类商业银行及适用哪些监管措施？`,
              )
            }
          >
            <MessageSquarePlus size={12} aria-hidden="true" />
            <span>分析监管措施</span>
          </button>
        )}
      </div>
    </div>
  )
}

function TimelineWidget({ spec }: { spec: TimelineSpec }) {
  return (
    <div
      className="chat-widget chat-widget-timeline"
      role="region"
      aria-label={spec.title ?? '制度沿革时间轴'}
    >
      {spec.title && <div className="chat-widget-title">{spec.title}</div>}
      <ol className="chat-timeline-list">
        {spec.events.map((event) => (
          <li
            key={`${event.date}-${event.title}`}
            className={`chat-timeline-item status-${event.status ?? 'past'}`}
          >
            <span className="chat-timeline-dot" aria-hidden="true" />
            <div className="chat-timeline-item-body">
              <div className="chat-timeline-head">
                <span className="chat-timeline-date">{event.date}</span>
                <strong>{event.title}</strong>
              </div>
              {event.desc && <p className="chat-timeline-desc">{event.desc}</p>}
            </div>
          </li>
        ))}
      </ol>
    </div>
  )
}

type SourceQuote = { label: string; live: boolean }

function ChecklistWidget({
  spec,
  sourceQuote,
  citations,
  onSelectCitation,
  onFollowUp,
}: {
  spec: ChecklistSpec
  sourceQuote?: SourceQuote
  citations?: readonly ChatCitation[]
  onSelectCitation?: (citation: ChatCitation) => void
  onFollowUp?: (question: string) => void
}) {
  const [checked, setChecked] = useState<boolean[]>(() => spec.items.map(() => false))
  const [copied, setCopied] = useState(false)
  const doneCount = checked.filter(Boolean).length
  const uncheckedItems = spec.items.filter((_, i) => !checked[i])
  const byNumber = new Map(citations?.map((citation) => [citation.number, citation]))

  function renderBasis(basis: string) {
    if (!onSelectCitation || !byNumber.size) return basis
    return basis.split(/(\[[1-9]\d*\])(?!\()/g).map((part, index) => {
      if (index % 2 === 0) return part
      const citation = byNumber.get(Number(part.slice(1, -1)))
      if (!citation) return part
      return (
        <button
          key={index}
          type="button"
          className="chat-citation"
          aria-label={`查看引用 ${citation.number}`}
          data-citation-link={citation.number}
          onClick={() => onSelectCitation(citation)}
        >
          {part}
        </button>
      )
    })
  }

  function toggle(index: number) {
    setChecked((prev) => prev.map((v, i) => (i === index ? !v : v)))
  }

  async function copyList() {
    const text = spec.items
      .map(
        (item, i) =>
          `- [${checked[i] ? 'x' : ' '}] ${item.text}${item.basis ? `（依据：${item.basis}）` : ''}`,
      )
      .join('\n')
    try {
      const scope = sourceQuote
        ? `${sourceQuote.label}\n勾选仅记录阅读进度，不代表符合条件。\n`
        : ''
      await navigator.clipboard.writeText(`${scope}${spec.title}\n${text}`)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1800)
    } catch {
      // Ignore clipboard failures in restricted contexts
    }
  }

  function askNextSteps() {
    if (!onFollowUp) return
    if (doneCount > 0 && uncheckedItems.length > 0) {
      const pending = uncheckedItems
        .slice(0, 4)
        .map((item) => item.text)
        .join('；')
      onFollowUp(
        `在「${spec.title}」中，我们尚有 ${uncheckedItems.length} 项待检查（包括：${pending}），请结合现行制度给出重点核查要点与整改建议。`,
      )
      return
    }
    onFollowUp(`请针对「${spec.title}」给出实务自查的关键核验材料与高发违规风险点。`)
  }

  return (
    <div className="chat-widget chat-widget-checklist" role="region" aria-label={spec.title}>
      <div className="chat-widget-head">
        <div className="chat-widget-title">{spec.title}</div>
        <div className="chat-checklist-meta">
          <span className="chat-checklist-progress">
            {doneCount} / {spec.items.length}
          </span>
          {sourceQuote && (
            <span className="chat-widget-hint">勾选仅记录阅读进度，不代表符合条件</span>
          )}
          <button
            type="button"
            className="chat-checklist-copy"
            disabled={sourceQuote?.live}
            onClick={copyList}
          >
            {copied ? (
              <Check size={12} aria-hidden="true" />
            ) : (
              <Copy size={12} aria-hidden="true" />
            )}
            <span>{copied ? '已复制' : '复制清单'}</span>
          </button>
          {onFollowUp && (
            <button type="button" className="chat-widget-followup" onClick={askNextSteps}>
              <MessageSquarePlus size={12} aria-hidden="true" />
              <span>{doneCount > 0 && uncheckedItems.length > 0 ? '未检项建议' : '核查建议'}</span>
            </button>
          )}
        </div>
      </div>
      <ul className="chat-checklist-list">
        {spec.items.map((item, index) => (
          <li
            key={`${index}-${item.text}`}
            className={`chat-checklist-item${checked[index] ? ' is-done' : ''}`}
          >
            <label>
              <input
                type="checkbox"
                className="ui-checkbox"
                checked={checked[index] ?? false}
                onChange={() => toggle(index)}
              />
              <span className="chat-checklist-text">{item.text}</span>
            </label>
            {item.basis && (
              <span className="chat-checklist-basis">依据：{renderBasis(item.basis)}</span>
            )}
          </li>
        ))}
      </ul>
    </div>
  )
}

function DocCardsWidget({
  spec,
  onFollowUp,
}: {
  spec: DocCardsSpec
  onFollowUp?: (question: string) => void
}) {
  return (
    <div
      className="chat-widget chat-widget-docs"
      role="region"
      aria-label={spec.title ?? '相关制度'}
    >
      {spec.title && <div className="chat-widget-title">{spec.title}</div>}
      <div className="chat-doc-card-list">
        {spec.items.map((item) => {
          const isRepealed = item.status?.includes('废止')
          return (
            <div
              key={`${item.title}-${item.number ?? ''}`}
              className={`chat-doc-card${isRepealed ? ' is-repealed' : ''}`}
            >
              <div className="chat-doc-card-head">
                <div className="chat-doc-card-title">
                  <FileText size={14} aria-hidden="true" />
                  <strong>{item.title}</strong>
                </div>
                <div className="chat-doc-card-head-right">
                  {item.status && (
                    <span className={`chat-doc-card-status${isRepealed ? ' is-repealed' : ''}`}>
                      {item.status}
                    </span>
                  )}
                  {onFollowUp && (
                    <button
                      type="button"
                      className="chat-widget-followup"
                      onClick={() =>
                        onFollowUp(`请总结《${item.title}》的核心监管要求与适用要点。`)
                      }
                    >
                      <MessageSquarePlus size={12} aria-hidden="true" />
                      <span>解读</span>
                    </button>
                  )}
                </div>
              </div>
              {(item.number || item.issuer || item.effective_date) && (
                <div className="chat-doc-card-meta">
                  {item.number && <span>{item.number}</span>}
                  {item.issuer && <span>{item.issuer}</span>}
                  {item.effective_date && <span>施行：{item.effective_date}</span>}
                </div>
              )}
              {item.summary && <p className="chat-doc-card-summary">{item.summary}</p>}
              {item.articles && (
                <div className="chat-doc-card-articles">
                  {item.articles.map((art) => (
                    <span key={art} className="chat-doc-article-pill">
                      {art}
                    </span>
                  ))}
                </div>
              )}
            </div>
          )
        })}
      </div>
    </div>
  )
}

function ComparisonWidget({ spec }: { spec: ComparisonSpec }) {
  return (
    <div
      className="chat-widget chat-widget-compare"
      role="region"
      aria-label={spec.title ?? '维度对比'}
    >
      {spec.title && <div className="chat-widget-title">{spec.title}</div>}
      <div className="chat-compare-grid">
        <div className="chat-compare-header">
          <span>对比维度</span>
          <strong>{spec.left_title}</strong>
          <strong>{spec.right_title}</strong>
        </div>
        {spec.rows.map((row) => (
          <div key={row.label} className="chat-compare-row">
            <span className="chat-compare-label">{row.label}</span>
            <span className="chat-compare-cell">{row.left}</span>
            <span
              className={`chat-compare-cell${row.right.includes('无库内依据') || row.right.includes('未收录') ? ' is-muted' : ''}`}
            >
              {row.right}
            </span>
          </div>
        ))}
      </div>
      {spec.takeaway && <div className="chat-compare-takeaway">{spec.takeaway}</div>}
    </div>
  )
}

function RelationCardsWidget({
  spec,
  onFollowUp,
}: {
  spec: RelationCardsSpec
  onFollowUp?: (question: string) => void
}) {
  return (
    <div
      className="chat-widget chat-widget-relations"
      role="region"
      aria-label={spec.title ?? '制度关系'}
    >
      {spec.title && <div className="chat-widget-title">{spec.title}</div>}
      <ul className="chat-rel-list">
        {spec.items.map((item) => (
          <li key={`${item.relation}-${item.target}`} className="chat-rel-item">
            <span className="chat-rel-source">{spec.source}</span>
            <span className="chat-rel-edge">
              <span className="chat-rel-badge">{item.relation}</span>
              <ArrowRight size={13} aria-hidden="true" />
            </span>
            <strong className="chat-rel-target">{item.target}</strong>
            <span className="chat-rel-tail">
              {item.note && <span className="chat-rel-note">{item.note}</span>}
              {item.status && (
                <span
                  className={`chat-rel-status${item.status.includes('未收录') ? ' is-missing' : ''}`}
                >
                  {item.status}
                </span>
              )}
              {onFollowUp && (
                <button
                  type="button"
                  className="chat-widget-followup"
                  onClick={() =>
                    onFollowUp(
                      `请深入分析《${spec.source}》与《${item.target}》之间的「${item.relation}」关系及关键衔接条文。`,
                    )
                  }
                >
                  <MessageSquarePlus size={12} aria-hidden="true" />
                  <span>分析关联</span>
                </button>
              )}
            </span>
          </li>
        ))}
      </ul>
    </div>
  )
}

function DeadlineWidget({ spec }: { spec: DeadlineSpec }) {
  if (spec.mode === 'span') {
    return (
      <div className="chat-widget chat-widget-deadline" role="region" aria-label={spec.title}>
        <div className="chat-deadline-span-title">{spec.title}</div>
        <div className="chat-deadline-span-track">
          <div className="chat-deadline-point">
            <span className="chat-deadline-dot" />
            <strong>{spec.start_date}</strong>
            {spec.start_label && <span>{spec.start_label}</span>}
          </div>
          <div className="chat-deadline-line" aria-hidden="true" />
          <div className="chat-deadline-point is-end">
            <span className="chat-deadline-dot" />
            <strong>{spec.end_date}</strong>
            {spec.end_label && <span>{spec.end_label}</span>}
          </div>
        </div>
        {spec.note && <div className="chat-widget-note">{spec.note}</div>}
      </div>
    )
  }
  return (
    <div
      className="chat-widget chat-widget-deadline"
      role="region"
      aria-label={spec.title ?? '法定截止日期'}
    >
      {spec.title && <div className="chat-widget-title">{spec.title}</div>}
      <div className="chat-deadline-list">
        {spec.items.map((item) => (
          <div key={`${item.month}-${item.day}-${item.title}`} className="chat-deadline-row">
            <div className="chat-calendar-badge">
              <span className="chat-calendar-month">{item.month}</span>
              <strong className="chat-calendar-day">{item.day}</strong>
            </div>
            <div className="chat-deadline-info">
              <strong>{item.title}</strong>
              {item.desc && <span>{item.desc}</span>}
            </div>
          </div>
        ))}
      </div>
      {spec.note && <div className="chat-widget-note">{spec.note}</div>}
    </div>
  )
}

function LayersWidget({ spec }: { spec: LayersSpec }) {
  return (
    <div
      className={`chat-widget chat-widget-layers mode-${spec.mode}`}
      role="region"
      aria-label={spec.title ?? '层级结构'}
    >
      {spec.title && <div className="chat-widget-title">{spec.title}</div>}
      <div className="chat-layers-list">
        {spec.items.map((item, idx) => (
          <div key={`${idx}-${item.title}`} className="chat-layer-wrap">
            {spec.mode === 'hierarchy' && idx > 0 && (
              <div className="chat-layer-connector" aria-hidden="true">
                <ArrowDown size={13} />
                {item.badge && <span>{item.badge}</span>}
              </div>
            )}
            <div className={`chat-layer-box tone-${item.tone ?? 'secondary'}`}>
              <div className="chat-layer-head">
                <strong>{item.title}</strong>
                {spec.mode === 'stack' && item.badge && (
                  <span className="chat-layer-badge">{item.badge}</span>
                )}
              </div>
              {item.desc && <span className="chat-layer-desc">{item.desc}</span>}
            </div>
          </div>
        ))}
      </div>
      {spec.note && <div className="chat-widget-note">{spec.note}</div>}
    </div>
  )
}

function QuizWidget({ spec }: { spec: QuizSpec }) {
  const [index, setIndex] = useState(0)
  const [picked, setPicked] = useState<Record<number, number>>({})
  const [submitted, setSubmitted] = useState<Record<number, boolean>>({})

  const current = spec.questions[index]
  const total = spec.questions.length
  const chosen = picked[index]
  const isSubmitted = Boolean(submitted[index])
  const completedCount = Object.values(submitted).filter(Boolean).length
  const correctCount = spec.questions.filter(
    (q, i) => submitted[i] && picked[i] === q.answer,
  ).length

  return (
    <div className="chat-widget chat-widget-quiz" role="region" aria-label={spec.title}>
      <div className="chat-widget-head">
        <div className="chat-widget-title">{spec.title}</div>
        <span className="chat-quiz-counter">
          {index + 1} / {total}
        </span>
      </div>
      <div className="chat-quiz-question">{current.question}</div>
      <div className="chat-quiz-options">
        {current.options.map((opt, optIdx) => {
          const isSelected = chosen === optIdx
          const isCorrectOpt = isSubmitted && optIdx === current.answer
          const isWrongPick = isSubmitted && isSelected && optIdx !== current.answer
          return (
            <button
              key={opt}
              type="button"
              disabled={isSubmitted}
              className={`chat-quiz-opt${isSelected ? ' is-selected' : ''}${isCorrectOpt ? ' is-correct' : ''}${isWrongPick ? ' is-wrong' : ''}`}
              onClick={() => setPicked((prev) => ({ ...prev, [index]: optIdx }))}
            >
              {opt}
            </button>
          )
        })}
      </div>
      {isSubmitted && (
        <div
          className={`chat-quiz-feedback${chosen === current.answer ? ' is-correct' : ' is-wrong'}`}
        >
          <strong>{chosen === current.answer ? '回答正确' : '回答有误'}</strong>
          {current.explanation && <span> · {current.explanation}</span>}
          {current.basis && <span className="chat-quiz-basis">（依据：{current.basis}）</span>}
        </div>
      )}
      <div className="chat-quiz-footer">
        <div className="chat-quiz-actions">
          <button
            type="button"
            className="chat-checklist-copy"
            disabled={index === 0}
            onClick={() => setIndex((i) => Math.max(0, i - 1))}
          >
            上一题
          </button>
          {!isSubmitted ? (
            <button
              type="button"
              className="chat-quiz-submit"
              disabled={chosen === undefined}
              onClick={() => setSubmitted((prev) => ({ ...prev, [index]: true }))}
            >
              提交答案
            </button>
          ) : (
            <button
              type="button"
              className="chat-quiz-submit"
              disabled={index >= total - 1}
              onClick={() => setIndex((i) => Math.min(total - 1, i + 1))}
            >
              下一题
            </button>
          )}
        </div>
        <span className="chat-quiz-score">
          已完成 {completedCount} 题 · 答对 {correctCount} 题
        </span>
      </div>
    </div>
  )
}

function VersionDiffWidget({
  spec,
  onFollowUp,
}: {
  spec: VersionDiffSpec
  onFollowUp?: (question: string) => void
}) {
  const [mode, setMode] = useState<'diff' | 'new' | 'old'>('diff')
  const changeLabels = { modified: '修订', added: '新增', removed: '删除' } as const

  return (
    <div
      className="chat-widget chat-widget-vdiff"
      role="region"
      aria-label={spec.title ?? '制度条文修订对比'}
    >
      <div className="chat-widget-head">
        <div className="chat-vdiff-head-left">
          <div className="chat-widget-title">{spec.title ?? '条文修订对比'}</div>
          {spec.summary && (
            <div className="chat-vdiff-summary">
              {spec.summary.modified > 0 && (
                <span className="chat-vdiff-stat is-modified">修订 {spec.summary.modified}</span>
              )}
              {spec.summary.added > 0 && (
                <span className="chat-vdiff-stat is-added">新增 {spec.summary.added}</span>
              )}
              {spec.summary.removed > 0 && (
                <span className="chat-vdiff-stat is-removed">删除 {spec.summary.removed}</span>
              )}
            </div>
          )}
        </div>
        <div className="chat-vdiff-tabs" role="tablist" aria-label="版本对比视图切换">
          {(
            [
              ['diff', '差异对比'],
              ['new', '仅看新版'],
              ['old', '仅看旧版'],
            ] as const
          ).map(([key, label]) => (
            <button
              key={key}
              type="button"
              role="tab"
              aria-selected={mode === key}
              className={`chat-vdiff-tab${mode === key ? ' is-active' : ''}`}
              onClick={() => setMode(key)}
            >
              {label}
            </button>
          ))}
        </div>
      </div>
      <div className="chat-vdiff-legend">
        <span className="chat-vdiff-ver is-old">旧：{spec.base_label}</span>
        <ArrowRight size={12} aria-hidden="true" />
        <span className="chat-vdiff-ver is-new">新：{spec.target_label}</span>
      </div>
      <div className="chat-vdiff-list">
        {spec.items.map((item) => {
          const segments =
            mode === 'diff' && item.change_type === 'modified' && item.old_text && item.new_text
              ? computeTextDiff(item.old_text, item.new_text)
              : null
          return (
            <div key={`${item.article}-${item.change_type}`} className="chat-vdiff-item">
              <div className="chat-vdiff-item-head">
                <div className="chat-vdiff-item-title">
                  <strong>{item.article}</strong>
                  <span className={`chat-vdiff-badge is-${item.change_type}`}>
                    {changeLabels[item.change_type]}
                  </span>
                </div>
                {onFollowUp && (
                  <button
                    type="button"
                    className="chat-widget-followup"
                    onClick={() =>
                      onFollowUp(
                        `请重点解读${spec.document ? `《${spec.document}》` : ''}${item.article}此次${changeLabels[item.change_type]}对金融机构的合规影响。`,
                      )
                    }
                  >
                    <MessageSquarePlus size={12} aria-hidden="true" />
                    <span>解读影响</span>
                  </button>
                )}
              </div>
              <div className="chat-vdiff-body">
                {mode === 'diff' && segments && (
                  <p className="chat-vdiff-text">
                    {segments.map((seg, i) =>
                      seg.kind === 'del' ? (
                        <del key={i} className="chat-vdiff-del">
                          {seg.text}
                        </del>
                      ) : seg.kind === 'add' ? (
                        <ins key={i} className="chat-vdiff-add">
                          {seg.text}
                        </ins>
                      ) : (
                        <span key={i}>{seg.text}</span>
                      ),
                    )}
                  </p>
                )}
                {mode === 'diff' && !segments && item.change_type === 'added' && (
                  <p className="chat-vdiff-text is-added-block">{item.new_text}</p>
                )}
                {mode === 'diff' && !segments && item.change_type === 'removed' && (
                  <p className="chat-vdiff-text is-removed-block">{item.old_text}</p>
                )}
                {mode === 'new' && (
                  <p className={`chat-vdiff-text${!item.new_text ? ' is-empty' : ''}`}>
                    {item.new_text ?? '该条文在新版中已删除'}
                  </p>
                )}
                {mode === 'old' && (
                  <p className={`chat-vdiff-text${!item.old_text ? ' is-empty' : ''}`}>
                    {item.old_text ?? '该条文为新版新增，旧版无对应条文'}
                  </p>
                )}
              </div>
            </div>
          )
        })}
      </div>
      {spec.truncated && (
        <div className="chat-widget-note">仅展示部分核心修订条文，可指定具体条号继续对比。</div>
      )}
    </div>
  )
}

const ARTICLE_MENTION_RE =
  /第\s*[0-9零〇一二两三四五六七八九十百千]+\s*条(?:之[0-9零〇一二两三四五六七八九十百千]+)?/g

function extractArticles(texts: readonly (string | undefined)[]): Set<string> {
  const out = new Set<string>()
  for (const text of texts) {
    if (!text) continue
    for (const match of text.matchAll(ARTICLE_MENTION_RE)) {
      out.add(match[0].replace(/\s+/g, ''))
    }
  }
  return out
}

/** 将卡片内提到的条号或制度名与本轮真实引用列表精确关联，支持点击直达右侧条文溯源面板。 */
export function matchWidgetCitations(
  spec: WidgetSpec,
  citations?: readonly ChatCitation[],
): ChatCitation[] {
  if (!citations?.length) return []
  const docNames = new Set<string>()
  const textPool: (string | undefined)[] = [spec.title]

  switch (spec.type) {
    case 'doc-card':
      for (const item of spec.items) {
        docNames.add(item.title)
        textPool.push(item.summary, ...(item.articles ?? []))
      }
      break
    case 'version-diff':
      if (spec.document) docNames.add(spec.document)
      for (const item of spec.items) textPool.push(item.article)
      break
    case 'relation-cards':
      docNames.add(spec.source)
      for (const item of spec.items) {
        docNames.add(item.target)
        textPool.push(item.note)
      }
      break
    case 'checklist':
      for (const item of spec.items) textPool.push(item.basis)
      break
    case 'quiz':
      for (const q of spec.questions) textPool.push(q.basis)
      break
    case 'metric-cards':
      for (const item of spec.items) textPool.push(item.label, item.sub)
      break
    case 'evidence-matrix':
      textPool.push(spec.note)
      for (const row of spec.rows) {
        for (const cell of row.cells) textPool.push(cell.note)
      }
      break
    case 'comparison':
      textPool.push(spec.takeaway)
      for (const row of spec.rows) textPool.push(row.left, row.right)
      break
    case 'timeline':
      for (const ev of spec.events) textPool.push(ev.title, ev.desc)
      break
    case 'chart':
      textPool.push(spec.note)
      for (const t of spec.thresholds ?? []) textPool.push(t.label)
      break
    default:
      break
  }

  const articles = extractArticles(textPool)
  if (!articles.size && !docNames.size) return []

  const matched: ChatCitation[] = []
  const seen = new Set<number>()
  for (const citation of citations) {
    if (seen.has(citation.number)) continue
    const artHit =
      citation.kind === 'chunk' &&
      Boolean(citation.article) &&
      articles.has(citation.article.replace(/\s+/g, ''))
    const ambiguousArticle =
      artHit &&
      citations.some(
        (other) =>
          other.kind === 'chunk' &&
          other.article.replace(/\s+/g, '') === citation.article.replace(/\s+/g, '') &&
          other.version.id !== citation.version.id,
      )
    if (docNames.size ? docNames.has(citation.document.title) : artHit && !ambiguousArticle) {
      seen.add(citation.number)
      matched.push(citation)
      if (matched.length >= 6) break
    }
  }
  return matched.sort((a, b) => a.number - b.number)
}

function EvidenceMatrixWidget({
  spec,
  onFollowUp,
}: {
  spec: EvidenceMatrixSpec
  onFollowUp?: (question: string) => void
}) {
  const statusMeta = {
    supported: { symbol: '✓', label: '有库内依据' },
    partial: { symbol: '◐', label: '部分依据' },
    missing: { symbol: '−', label: '缺少依据' },
  } as const

  const supportedCols = spec.columns.filter((_, colIdx) =>
    spec.rows.some((row) => row.cells[colIdx]?.status === 'supported'),
  )

  return (
    <div
      className="chat-widget chat-widget-matrix"
      role="region"
      aria-label={spec.title ?? '问题证据覆盖情况'}
    >
      <div className="chat-widget-head">
        <div className="chat-widget-title">{spec.title ?? '问题证据覆盖情况'}</div>
        {onFollowUp && supportedCols.length > 0 && (
          <button
            type="button"
            className="chat-widget-followup"
            onClick={() =>
              onFollowUp(
                `请仅基于知识库中已收录的「${supportedCols.join('、')}」制度原文，逐项展开各维度的具体条文要求。`,
              )
            }
          >
            <MessageSquarePlus size={12} aria-hidden="true" />
            <span>展开已覆盖项</span>
          </button>
        )}
      </div>
      <div className="chat-matrix-scroll">
        <table className="chat-matrix-table">
          <thead>
            <tr>
              <th scope="col">分析维度</th>
              {spec.columns.map((col) => (
                <th key={col} scope="col">
                  {col}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {spec.rows.map((row) => (
              <tr key={row.dimension}>
                <th scope="row">{row.dimension}</th>
                {row.cells.map((cell, idx) => {
                  const meta = statusMeta[cell.status]
                  return (
                    <td
                      key={`${row.dimension}-${idx}`}
                      className={`chat-matrix-cell is-${cell.status}`}
                    >
                      <span className="chat-matrix-pill">
                        <span aria-hidden="true">{meta.symbol}</span>
                        <span>{meta.label}</span>
                      </span>
                      {cell.note && <span className="chat-matrix-note">{cell.note}</span>}
                    </td>
                  )
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {spec.suggested_sources && spec.suggested_sources.length > 0 && (
        <div className="chat-matrix-sources">
          <span className="chat-matrix-sources-label">建议补充来源</span>
          <ul>
            {spec.suggested_sources.map((src) => (
              <li key={src.name}>
                <strong>{src.name}</strong>
                {src.desc && <span>：{src.desc}</span>}
              </li>
            ))}
          </ul>
        </div>
      )}
      {spec.note && <div className="chat-widget-note">{spec.note}</div>}
    </div>
  )
}

function ChartWidget({
  spec,
  onFollowUp,
}: {
  spec: ChartSpec
  onFollowUp?: (question: string) => void
}) {
  const [activeSeries, setActiveSeries] = useState<string>('__all__')
  const [hoverIdx, setHoverIdx] = useState<number | null>(null)
  const unit = spec.unit ?? ''

  const visibleSeries =
    activeSeries === '__all__' ? spec.series : spec.series.filter((s) => s.name === activeSeries)

  const allValues: number[] = []
  for (const s of visibleSeries) {
    for (const v of s.values) {
      if (v !== null) allValues.push(v)
    }
  }
  for (const t of spec.thresholds ?? []) allValues.push(t.value)

  const rawMin = allValues.length ? Math.min(0, ...allValues) : 0
  const rawMax = allValues.length ? Math.max(...allValues) : 100
  const yMin = rawMin < 0 ? Math.floor(rawMin * 1.1) : 0
  const yMax = rawMax <= yMin ? yMin + 10 : Math.ceil(rawMax * 1.12)
  const ySpan = yMax - yMin

  const width = 560
  const height = 220
  const padLeft = 44
  const padRight = 18
  const padTop = 18
  const padBottom = 30
  const plotW = width - padLeft - padRight
  const plotH = height - padTop - padBottom

  const xFor = (idx: number) => {
    if (spec.labels.length <= 1) return padLeft + plotW / 2
    if (spec.chart_type === 'bar') {
      const step = plotW / spec.labels.length
      return padLeft + step * idx + step / 2
    }
    return padLeft + (plotW * idx) / (spec.labels.length - 1)
  }
  const yFor = (val: number) => padTop + plotH - ((val - yMin) / ySpan) * plotH

  const ticks = [0, 0.25, 0.5, 0.75, 1].map((ratio) => {
    const val = yMin + ySpan * ratio
    return { val: Number(val.toFixed(1)), y: yFor(val) }
  })

  const seriesColor = (tone?: ChartSeries['tone']) => {
    if (tone === 'secondary') return '#1d5fa7'
    if (tone === 'accent') return '#b45309'
    if (tone === 'muted') return 'var(--ink-muted)'
    return 'var(--ink)'
  }

  const thresholdColor = (tone?: ChartThreshold['tone']) => {
    if (tone === 'warn') return '#b45309'
    if (tone === 'safe') return '#2f7d4a'
    return 'var(--danger)'
  }

  const latestSummary = visibleSeries.map((s) => {
    let latestVal: number | null = null
    let latestLabel = ''
    for (let i = s.values.length - 1; i >= 0; i--) {
      if (s.values[i] !== null) {
        latestVal = s.values[i]
        latestLabel = spec.labels[i] ?? ''
        break
      }
    }
    return { name: s.name, tone: s.tone, latestVal, latestLabel }
  })

  const inspectedIdx = hoverIdx !== null && hoverIdx < spec.labels.length ? hoverIdx : null

  return (
    <div
      className="chat-widget chat-widget-chart"
      role="region"
      aria-label={spec.title ?? '监管指标趋势图'}
    >
      <div className="chat-widget-head">
        <div className="chat-widget-title">{spec.title ?? '监管指标趋势图'}</div>
        {spec.series.length > 1 && (
          <div className="chat-vdiff-tabs" role="tablist" aria-label="指标系列筛选">
            <button
              type="button"
              role="tab"
              aria-selected={activeSeries === '__all__'}
              className={`chat-vdiff-tab${activeSeries === '__all__' ? ' is-active' : ''}`}
              onClick={() => setActiveSeries('__all__')}
            >
              全部指标
            </button>
            {spec.series.map((s) => (
              <button
                key={s.name}
                type="button"
                role="tab"
                aria-selected={activeSeries === s.name}
                className={`chat-vdiff-tab${activeSeries === s.name ? ' is-active' : ''}`}
                onClick={() => setActiveSeries(s.name)}
              >
                {s.name}
              </button>
            ))}
          </div>
        )}
      </div>

      <div className="chat-chart-legend">
        {visibleSeries.map((s) => (
          <span key={s.name} className="chat-chart-legend-item">
            <span
              className="chat-chart-swatch"
              style={{ background: seriesColor(s.tone) }}
              aria-hidden="true"
            />
            <span>{s.name}</span>
          </span>
        ))}
        {(spec.thresholds ?? []).map((t) => (
          <span key={t.label} className="chat-chart-legend-item is-threshold">
            <span
              className="chat-chart-swatch is-dashed"
              style={{ borderColor: thresholdColor(t.tone) }}
              aria-hidden="true"
            />
            <span>{t.label}</span>
          </span>
        ))}
      </div>

      <div className="chat-chart-canvas" onMouseLeave={() => setHoverIdx(null)}>
        <svg
          viewBox={`0 0 ${width} ${height}`}
          className="chat-chart-svg"
          role="img"
          aria-label={`${spec.title ?? '监管指标图'}（共 ${spec.labels.length} 个刻度）`}
        >
          {ticks.map((tick) => (
            <g key={tick.val}>
              <line
                x1={padLeft}
                y1={tick.y}
                x2={width - padRight}
                y2={tick.y}
                className="chat-chart-gridline"
              />
              <text x={padLeft - 6} y={tick.y + 3} textAnchor="end" className="chat-chart-axis">
                {tick.val}
                {unit}
              </text>
            </g>
          ))}

          {(spec.thresholds ?? []).map((t) => {
            const ty = yFor(t.value)
            const color = thresholdColor(t.tone)
            return (
              <g key={t.label}>
                <line
                  x1={padLeft}
                  y1={ty}
                  x2={width - padRight}
                  y2={ty}
                  stroke={color}
                  strokeWidth={1.5}
                  strokeDasharray="5 4"
                />
                <text
                  x={width - padRight - 2}
                  y={Math.max(padTop + 10, ty - 4)}
                  textAnchor="end"
                  fill={color}
                  className="chat-chart-threshold-label"
                >
                  {t.label}
                </text>
              </g>
            )
          })}

          {spec.chart_type === 'bar'
            ? spec.labels.map((label, idx) => {
                const groupW = Math.min(54, (plotW / spec.labels.length) * 0.72)
                const barW = Math.max(8, groupW / visibleSeries.length - 3)
                const groupLeft =
                  xFor(idx) - (barW * visibleSeries.length + 3 * (visibleSeries.length - 1)) / 2
                return (
                  <g key={label} onMouseEnter={() => setHoverIdx(idx)}>
                    {visibleSeries.map((s, sIdx) => {
                      const val = s.values[idx]
                      if (val === null) return null
                      const yTop = yFor(Math.max(val, 0))
                      const yZero = yFor(0)
                      const barH = Math.max(2, Math.abs(yZero - yTop))
                      return (
                        <rect
                          key={s.name}
                          x={groupLeft + sIdx * (barW + 3)}
                          y={val >= 0 ? yTop : yZero}
                          width={barW}
                          height={barH}
                          fill={seriesColor(s.tone)}
                          opacity={inspectedIdx === null || inspectedIdx === idx ? 0.9 : 0.45}
                        />
                      )
                    })}
                  </g>
                )
              })
            : visibleSeries.map((s) => {
                const color = seriesColor(s.tone)
                const points = s.values
                  .map((v, idx) => (v !== null ? { idx, x: xFor(idx), y: yFor(v), val: v } : null))
                  .filter(
                    (p): p is { idx: number; x: number; y: number; val: number } => p !== null,
                  )
                const path = points
                  .map((p, i) => `${i === 0 ? 'M' : 'L'} ${p.x.toFixed(1)} ${p.y.toFixed(1)}`)
                  .join(' ')
                return (
                  <g key={s.name}>
                    {points.length > 1 && (
                      <path
                        d={path}
                        fill="none"
                        stroke={color}
                        strokeWidth={2.2}
                        strokeLinejoin="miter"
                      />
                    )}
                    {points.map((p) => (
                      <circle
                        key={`${s.name}-${p.idx}`}
                        cx={p.x}
                        cy={p.y}
                        r={inspectedIdx === p.idx ? 5 : 3.5}
                        fill="var(--surface)"
                        stroke={color}
                        strokeWidth={2}
                        className="chat-chart-point"
                        onMouseEnter={() => setHoverIdx(p.idx)}
                      />
                    ))}
                  </g>
                )
              })}

          {spec.labels.map((label, idx) => (
            <text
              key={`${label}-${idx}`}
              x={xFor(idx)}
              y={height - 8}
              textAnchor="middle"
              className={`chat-chart-axis${inspectedIdx === idx ? ' is-active' : ''}`}
            >
              {label}
            </text>
          ))}
        </svg>

        {inspectedIdx !== null && (
          <div className="chat-chart-readout" role="status">
            <strong>{spec.labels[inspectedIdx]}</strong>
            {visibleSeries.map((s) => (
              <span key={s.name}>
                {s.name}：
                <b>{s.values[inspectedIdx] !== null ? `${s.values[inspectedIdx]}${unit}` : '—'}</b>
              </span>
            ))}
          </div>
        )}
      </div>

      <div className="chat-chart-footer">
        <div className="chat-chart-latest">
          {latestSummary.map((item) => (
            <span key={item.name} className="chat-chart-latest-pill">
              <span>{item.name}</span>
              <strong>{item.latestVal !== null ? `${item.latestVal}${unit}` : '—'}</strong>
              {item.latestLabel && <small>（{item.latestLabel}）</small>}
            </span>
          ))}
        </div>
        {onFollowUp && (
          <button
            type="button"
            className="chat-widget-followup"
            onClick={() => {
              const summaryText = latestSummary
                .filter((i) => i.latestVal !== null)
                .map((i) => `${i.name}最新为 ${i.latestVal}${unit}（${i.latestLabel}）`)
                .join('、')
              onFollowUp(
                `结合图表趋势（${summaryText}），请依据现行监管制度分析潜在风险及可能触发的监管措施。`,
              )
            }}
          >
            <MessageSquarePlus size={12} aria-hidden="true" />
            <span>分析风险与措施</span>
          </button>
        )}
      </div>
      {spec.note && <div className="chat-widget-note">{spec.note}</div>}
    </div>
  )
}

export function ChatWidgetBlock({
  spec,
  sourceQuote,
  citations,
  onFollowUp,
  onSelectCitation,
}: {
  spec: WidgetSpec
  sourceQuote?: SourceQuote
  citations?: readonly ChatCitation[]
  onFollowUp?: (question: string) => void
  onSelectCitation?: (citation: ChatCitation) => void
}) {
  const linkedCitations = onSelectCitation ? matchWidgetCitations(spec, citations) : []
  let content: ReactNode
  switch (spec.type) {
    case 'metric-cards':
      content = <MetricCardsWidget spec={spec} />
      break
    case 'tier-list':
      content = <TierListWidget spec={spec} />
      break
    case 'calculator':
      content = (
        <>
          <CalculatorWidget spec={spec} onFollowUp={onFollowUp} />
          <div className="chat-widget-hint">调整仅供试算，复制与导出保留原始数据。</div>
        </>
      )
      break
    case 'timeline':
      content = <TimelineWidget spec={spec} />
      break
    case 'checklist':
      content = (
        <ChecklistWidget
          spec={spec}
          sourceQuote={sourceQuote}
          citations={citations}
          onSelectCitation={onSelectCitation}
          onFollowUp={onFollowUp}
        />
      )
      break
    case 'doc-card':
      content = <DocCardsWidget spec={spec} onFollowUp={onFollowUp} />
      break
    case 'comparison':
      content = <ComparisonWidget spec={spec} />
      break
    case 'relation-cards':
      content = <RelationCardsWidget spec={spec} onFollowUp={onFollowUp} />
      break
    case 'deadline':
      content = <DeadlineWidget spec={spec} />
      break
    case 'layers':
      content = <LayersWidget spec={spec} />
      break
    case 'quiz':
      content = <QuizWidget spec={spec} />
      break
    case 'version-diff':
      content = <VersionDiffWidget spec={spec} onFollowUp={onFollowUp} />
      break
    case 'evidence-matrix':
      content = <EvidenceMatrixWidget spec={spec} onFollowUp={onFollowUp} />
      break
    case 'chart':
      content = <ChartWidget spec={spec} onFollowUp={onFollowUp} />
      break
  }

  if (!linkedCitations.length || !onSelectCitation) return content

  return (
    <div className="chat-widget-shell">
      {content}
      <div className="chat-widget-citations" aria-label="卡片制度依据">
        <span className="chat-widget-citations-label">卡片依据</span>
        {linkedCitations.map((citation) => (
          <button
            key={`${citation.kind}-${citation.number}`}
            type="button"
            className="chat-widget-cite-btn"
            data-citation-link={citation.number}
            onClick={() => onSelectCitation(citation)}
          >
            <span>[{citation.number}]</span>
            <span>
              {citation.kind === 'chunk' && citation.article
                ? `${citation.document.title}·${citation.article}`
                : citation.document.title}
            </span>
          </button>
        ))}
      </div>
    </div>
  )
}
