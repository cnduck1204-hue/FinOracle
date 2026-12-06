import { useState } from 'react'
import { ArrowDown, ArrowRight, Check, Copy, FileText } from 'lucide-react'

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
  inputs: Record<string, number>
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

function asString(value: unknown): string | undefined {
  return typeof value === 'string' && value.trim() ? value.trim() : undefined
}

function asNumber(value: unknown, fallback = 0): number {
  const num = typeof value === 'number' ? value : Number(value)
  return Number.isFinite(num) && num >= 0 ? num : fallback
}

export function parseWidgetBlock(language: string, raw: string): WidgetSpec | null {
  const normalized = language.replace(/^language-/, '').trim().toLowerCase()
  if (!normalized.startsWith('ui:')) return null
  const kind = normalized.slice(3)
  let parsed: unknown
  try {
    parsed = JSON.parse(raw)
  } catch {
    return null
  }
  if (!parsed || typeof parsed !== 'object') return null
  const data = parsed as Record<string, unknown>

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
    if (!items.length) return null
    return { type: 'metric-cards', title: asString(data.title), items }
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
    if (!items.length) return null
    return { type: 'tier-list', title: asString(data.title), items }
  }

  if (kind === 'calculator' && data.inputs && typeof data.inputs === 'object') {
    const calcKind =
      data.kind === 'solvency'
        ? 'solvency'
        : data.kind === 'overdue_classification'
          ? 'overdue_classification'
          : 'capital_adequacy'
    const rawInputs = data.inputs as Record<string, unknown>
    const inputs: Record<string, number> = {}
    for (const [k, v] of Object.entries(rawInputs)) {
      inputs[k] = asNumber(v, 0)
    }
    return {
      type: 'calculator',
      kind: calcKind,
      title: asString(data.title),
      unit: asString(data.unit) ?? (calcKind === 'overdue_classification' ? '天' : '亿元'),
      buffer_pct: asNumber(data.buffer_pct, 2.5),
      inputs,
      risk_rating: asString(data.risk_rating) ?? null,
    }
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
        row.status === 'current' ||
        row.status === 'repealed' ||
        row.status === 'upcoming'
          ? row.status
          : 'past'
      events.push({ date, title, desc: asString(row.desc), status })
    }
    if (!events.length) return null
    return { type: 'timeline', title: asString(data.title), events }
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
    if (!items.length) return null
    return {
      type: 'checklist',
      title: asString(data.title) ?? '合规自查清单',
      items,
    }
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
    if (!items.length) return null
    return { type: 'doc-card', title: asString(data.title), items }
  }

  if (kind === 'comparison' && Array.isArray(data.rows)) {
    const left_title = asString(data.left_title)
    const right_title = asString(data.right_title)
    if (!left_title || !right_title) return null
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
    if (!rows.length) return null
    return {
      type: 'comparison',
      title: asString(data.title),
      left_title,
      right_title,
      rows,
      takeaway: asString(data.takeaway),
    }
  }

  if (kind === 'relation-cards' && Array.isArray(data.items)) {
    const source = asString(data.source)
    if (!source) return null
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
    if (!items.length) return null
    return { type: 'relation-cards', title: asString(data.title), source, items }
  }

  if (kind === 'deadline') {
    if (data.mode === 'span') {
      const start_date = asString(data.start_date)
      const end_date = asString(data.end_date)
      if (!start_date || !end_date) return null
      return {
        type: 'deadline',
        mode: 'span',
        title: asString(data.title) ?? '法定期限区间',
        start_date,
        start_label: asString(data.start_label),
        end_date,
        end_label: asString(data.end_label),
        note: asString(data.note),
      }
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
      if (!items.length) return null
      return {
        type: 'deadline',
        mode: 'calendar',
        title: asString(data.title),
        items,
        note: asString(data.note),
      }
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
    if (!items.length) return null
    return {
      type: 'layers',
      mode,
      title: asString(data.title),
      items,
      note: asString(data.note),
    }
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
    if (!questions.length) return null
    return {
      type: 'quiz',
      title: asString(data.title) ?? '金融制度知识测验',
      questions,
    }
  }

  return null
}

export function stripWidgetBlocksForCopy(markdown: string): string {
  return markdown.replace(
    /```ui:[a-z0-9_-]+\s*\n([\s\S]*?)\n```/gi,
    (full, body: string) => {
      const langMatch = /^```(ui:[a-z0-9_-]+)/i.exec(full)
      const spec = langMatch ? parseWidgetBlock(langMatch[1], body) : null
      if (!spec) return ''
      if (spec.type === 'metric-cards') {
        return spec.items.map((i) => `- ${i.label}：${i.value}${i.sub ? `（${i.sub}）` : ''}`).join('\n')
      }
      if (spec.type === 'tier-list') {
        return spec.items
          .map((i) => `- ${i.label}${i.tag ? ` [${i.tag}]` : ''}：${i.desc}`)
          .join('\n')
      }
      if (spec.type === 'timeline') {
        return spec.events.map((e) => `- ${e.date} ${e.title}${e.desc ? `：${e.desc}` : ''}`).join('\n')
      }
      if (spec.type === 'checklist') {
        return spec.items
          .map((i) => `- [ ] ${i.text}${i.basis ? `（依据：${i.basis}）` : ''}`)
          .join('\n')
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
        return spec.rows
          .map((r) => `- ${r.label}｜${spec.left_title}：${r.left}；${spec.right_title}：${r.right}`)
          .join('\n')
      }
      if (spec.type === 'relation-cards') {
        return spec.items
          .map((i) => `- ${spec.source} —[${i.relation}]→ ${i.target}${i.note ? `（${i.note}）` : ''}`)
          .join('\n')
      }
      if (spec.type === 'deadline') {
        if (spec.mode === 'span') {
          return `${spec.title}：${spec.start_date} 至 ${spec.end_date}`
        }
        return spec.items.map((i) => `- ${i.month}${i.day}日 ${i.title}`).join('\n')
      }
      if (spec.type === 'layers') {
        return spec.items
          .map((i) => `- ${i.title}${i.desc ? `（${i.desc}）` : ''}`)
          .join('\n')
      }
      if (spec.type === 'quiz') {
        return spec.questions.map((q, idx) => `${idx + 1}. ${q.question}`).join('\n')
      }
      return spec.title ?? '指标测算'
    },
  )
}

export function computeCapitalAdequacy(
  inputs: { cet1: number; tier1: number; total: number; rwa: number },
  bufferPct: number,
) {
  const safeRwa = inputs.rwa > 0 ? inputs.rwa : 0
  const calc = (val: number) => (safeRwa > 0 ? Number(((val / safeRwa) * 100).toFixed(2)) : 0)
  const rows = [
    { key: 'cet1', label: '核心一级资本充足率', value: calc(inputs.cet1), min: 5, maxScale: 14 },
    { key: 'tier1', label: '一级资本充足率', value: calc(inputs.tier1), min: 6, maxScale: 15 },
    { key: 'total', label: '资本充足率', value: calc(inputs.total), min: 8, maxScale: 16 },
  ].map((row) => {
    const withBuffer = Number((row.min + bufferPct).toFixed(2))
    const meetsMin = row.value >= row.min
    const meetsBuffer = row.value >= withBuffer
    const status = meetsBuffer
      ? '达标'
      : meetsMin
        ? '储备资本不足'
        : '未达最低要求'
    const tone: 'success' | 'warn' | 'danger' = meetsBuffer
      ? 'success'
      : meetsMin
        ? 'warn'
        : 'danger'
    return { ...row, withBuffer, meetsMin, meetsBuffer, status, tone }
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
  inputs: { core: number; actual: number; minimum: number },
  riskRating?: string | null,
) {
  const safeMin = inputs.minimum > 0 ? inputs.minimum : 0
  const calc = (val: number) => (safeMin > 0 ? Number(((val / safeMin) * 100).toFixed(2)) : 0)
  const rows = [
    { key: 'core', label: '核心偿付能力充足率', value: calc(inputs.core), min: 50, maxScale: 200 },
    {
      key: 'actual',
      label: '综合偿付能力充足率',
      value: calc(inputs.actual),
      min: 100,
      maxScale: 250,
    },
  ].map((row) => {
    const meetsMin = row.value >= row.min
    return {
      ...row,
      meetsMin,
      status: meetsMin ? '达标' : '未达监管底线',
      tone: (meetsMin ? 'success' : 'danger') as 'success' | 'danger',
    }
  })
  const rating = (riskRating ?? '').trim().toUpperCase()
  const ratingOk = rating ? rating.startsWith('A') || rating.startsWith('B') : null
  const ratiosOk = rows.every((r) => r.meetsMin)
  const conclusion =
    safeMin <= 0
      ? '请输入大于 0 的最低资本'
      : ratiosOk && ratingOk === true
        ? '三项偿付能力监管指标均达标'
        : ratiosOk && ratingOk === false
          ? `充足率达标，但风险综合评级（${rating}）未达 B 类及以上`
          : ratiosOk
            ? '充足率指标达标（还须满足风险综合评级 B 类及以上）'
            : '偿付能力充足率未达监管底线'
  return { rows, conclusion, rating, ratingOk }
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
        conclusion: '可不因逾期划为关注类（正常类）',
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
    conclusion: '正常类',
  }
}

function MetricCardsWidget({ spec }: { spec: MetricCardsSpec }) {
  return (
    <div className="chat-widget chat-widget-metrics" role="region" aria-label={spec.title ?? '核心指标'}>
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
    <div className="chat-widget chat-widget-tiers" role="region" aria-label={spec.title ?? '分级标准'}>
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

function CalculatorWidget({ spec }: { spec: CalculatorSpec }) {
  const [values, setValues] = useState<Record<string, number>>(() => ({ ...spec.inputs }))
  const [rating, setRating] = useState(spec.risk_rating ?? '')

  function setField(key: string, raw: string) {
    const num = Number(raw)
    setValues((prev) => ({ ...prev, [key]: Number.isFinite(num) && num >= 0 ? num : 0 }))
  }

  if (spec.kind === 'overdue_classification') {
    const days = values.days ?? 0
    const technical = (values.technical ?? 0) > 0
    const res = computeOverdueClassification(days, technical)
    const segments = ['正常', '关注', '次级', '可疑', '损失']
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
            <span>0</span>
            <span>90</span>
            <span>270</span>
            <span>360+</span>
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
          仅按逾期天数判断的分类下限：
          <span className={`chat-calc-status tone-${res.tone}`}> {res.conclusion}</span>
          <span className="chat-overdue-rule">（{res.rule}）</span>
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
      <div className="chat-widget chat-widget-calc" role="region" aria-label={spec.title ?? '偿付能力测算'}>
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
          <label className="chat-calc-field">
            <span>风险综合评级</span>
            <input
              type="text"
              placeholder="A / B / C / D"
              maxLength={4}
              value={rating}
              onChange={(e) => setRating(e.target.value)}
            />
          </label>
        </div>
        <div className="chat-calc-bars">
          {result.rows.map((row) => {
            const pct = Math.min(100, (row.value / row.maxScale) * 100)
            const minPos = Math.min(100, (row.min / row.maxScale) * 100)
            return (
              <div key={row.key} className="chat-calc-row">
                <div className="chat-calc-row-top">
                  <span>{row.label}</span>
                  <strong>{row.value.toFixed(2)}%</strong>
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
        <div className="chat-calc-conclusion">测算结论：{result.conclusion}</div>
      </div>
    )
  }

  const result = computeCapitalAdequacy(
    {
      cet1: values.cet1 ?? 0,
      tier1: values.tier1 ?? 0,
      total: values.total ?? 0,
      rwa: values.rwa ?? 0,
    },
    spec.buffer_pct,
  )

  return (
    <div className="chat-widget chat-widget-calc" role="region" aria-label={spec.title ?? '资本充足率测算'}>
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
                <strong>{row.value.toFixed(2)}%</strong>
              </div>
              <div className="chat-calc-track">
                <div className={`chat-calc-fill tone-${row.tone}`} style={{ width: `${pct}%` }} />
                <span className="chat-calc-marker min" style={{ left: `${minPos}%` }} title={`最低 ${row.min}%`} />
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
      <div className="chat-calc-conclusion">测算结论：{result.conclusion}</div>
    </div>
  )
}

function TimelineWidget({ spec }: { spec: TimelineSpec }) {
  return (
    <div className="chat-widget chat-widget-timeline" role="region" aria-label={spec.title ?? '制度沿革时间轴'}>
      {spec.title && <div className="chat-widget-title">{spec.title}</div>}
      <ol className="chat-timeline-list">
        {spec.events.map((event) => (
          <li key={`${event.date}-${event.title}`} className={`chat-timeline-item status-${event.status ?? 'past'}`}>
            <span className="chat-timeline-dot" aria-hidden="true" />
            <div className="chat-timeline-body">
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

function ChecklistWidget({ spec }: { spec: ChecklistSpec }) {
  const [checked, setChecked] = useState<boolean[]>(() => spec.items.map(() => false))
  const [copied, setCopied] = useState(false)
  const doneCount = checked.filter(Boolean).length

  function toggle(index: number) {
    setChecked((prev) => prev.map((v, i) => (i === index ? !v : v)))
  }

  async function copyList() {
    const text = spec.items
      .map((item, i) => `- [${checked[i] ? 'x' : ' '}] ${item.text}${item.basis ? `（依据：${item.basis}）` : ''}`)
      .join('\n')
    try {
      await navigator.clipboard.writeText(`${spec.title}\n${text}`)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1800)
    } catch {
      // Ignore clipboard failures in restricted contexts
    }
  }

  return (
    <div className="chat-widget chat-widget-checklist" role="region" aria-label={spec.title}>
      <div className="chat-widget-head">
        <div className="chat-widget-title">{spec.title}</div>
        <div className="chat-checklist-meta">
          <span className="chat-checklist-progress">
            {doneCount} / {spec.items.length}
          </span>
          <button type="button" className="chat-checklist-copy" onClick={copyList}>
            {copied ? <Check size={12} aria-hidden="true" /> : <Copy size={12} aria-hidden="true" />}
            <span>{copied ? '已复制' : '复制清单'}</span>
          </button>
        </div>
      </div>
      <ul className="chat-checklist-list">
        {spec.items.map((item, index) => (
          <li key={`${index}-${item.text}`} className={`chat-checklist-item${checked[index] ? ' is-done' : ''}`}>
            <label>
              <input
                type="checkbox"
                className="ui-checkbox"
                checked={checked[index] ?? false}
                onChange={() => toggle(index)}
              />
              <span className="chat-checklist-text">{item.text}</span>
              {item.basis && <span className="chat-checklist-basis">依据：{item.basis}</span>}
            </label>
          </li>
        ))}
      </ul>
    </div>
  )
}

function DocCardsWidget({ spec }: { spec: DocCardsSpec }) {
  return (
    <div className="chat-widget chat-widget-docs" role="region" aria-label={spec.title ?? '相关制度'}>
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
                {item.status && (
                  <span className={`chat-doc-card-status${isRepealed ? ' is-repealed' : ''}`}>
                    {item.status}
                  </span>
                )}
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
    <div className="chat-widget chat-widget-compare" role="region" aria-label={spec.title ?? '维度对比'}>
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

function RelationCardsWidget({ spec }: { spec: RelationCardsSpec }) {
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

export function ChatWidgetBlock({ spec }: { spec: WidgetSpec }) {
  switch (spec.type) {
    case 'metric-cards':
      return <MetricCardsWidget spec={spec} />
    case 'tier-list':
      return <TierListWidget spec={spec} />
    case 'calculator':
      return <CalculatorWidget spec={spec} />
    case 'timeline':
      return <TimelineWidget spec={spec} />
    case 'checklist':
      return <ChecklistWidget spec={spec} />
    case 'doc-card':
      return <DocCardsWidget spec={spec} />
    case 'comparison':
      return <ComparisonWidget spec={spec} />
    case 'relation-cards':
      return <RelationCardsWidget spec={spec} />
    case 'deadline':
      return <DeadlineWidget spec={spec} />
    case 'layers':
      return <LayersWidget spec={spec} />
    case 'quiz':
      return <QuizWidget spec={spec} />
  }
}
