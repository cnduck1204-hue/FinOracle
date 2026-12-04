import { useState, type FormEvent } from 'react'
import {
  Clock,
  ExternalLink,
  Eye,
  Play,
  Plus,
  Pencil,
  Power,
  RotateCw,
  Sparkles,
  Trash2,
} from 'lucide-react'
import { Link } from 'react-router-dom'
import { useAuth } from '../auth/AuthProvider'
import { Dialog } from '../components/Dialog'
import { LoadFailure, LoadingState, Pagination, Tag } from '../components/IngestionUi'
import { Notice } from '../components/Notice'
import { Select } from '../components/Select'
import { errorMessage } from '../lib/api'
import { formatDateTime } from '../lib/dates'
import type { Tone } from '../lib/ingestion'
import type {
  CrawlAdapter,
  CrawlItemStatus,
  CrawlRunDetail,
  CrawlRunStatus,
  CrawlSource,
  CrawlSourcePayload,
  CrawlSourceStatus,
} from '../lib/types'
import { useResource } from '../lib/useResource'

const RUNS_PAGE_SIZE = 10

const ADAPTER_LABELS: Record<CrawlAdapter, string> = {
  szse: '深交所 (SZSE)',
  nfra: '国家金融监管总局 (NFRA)',
  csrc: '中国证监会 (CSRC)',
  gov_cn: '国务院政策文件库 (GOV.CN)',
  generic: '通用 HTML / PDF',
}

interface StatusBadge {
  label: string
  tone: Tone
}

const SOURCE_STATUS: Record<CrawlSourceStatus, StatusBadge> = {
  idle: { label: '未同步', tone: 'neutral' },
  queued: { label: '排队中', tone: 'active' },
  running: { label: '采集中', tone: 'active' },
  succeeded: { label: '同步成功', tone: 'good' },
  failed: { label: '同步失败', tone: 'bad' },
}

const RUN_STATUS: Record<CrawlRunStatus, StatusBadge> = {
  queued: { label: '排队中', tone: 'active' },
  running: { label: '采集中', tone: 'active' },
  succeeded: { label: '已完成', tone: 'good' },
  failed: { label: '失败', tone: 'bad' },
}

const ITEM_STATUS: Record<CrawlItemStatus, StatusBadge> = {
  created: { label: '新增制度', tone: 'good' },
  updated: { label: '版本更新', tone: 'active' },
  unchanged: { label: '未变更', tone: 'neutral' },
  failed: { label: '失败', tone: 'bad' },
}

const SCHEDULE_PRESETS = [
  { value: '', label: '仅手动触发' },
  { value: '15', label: '每 15 分钟' },
  { value: '60', label: '每小时' },
  { value: '360', label: '每 6 小时' },
  { value: '1440', label: '每天一次' },
  { value: '10080', label: '每周一次' },
  { value: 'custom', label: '自定义分钟' },
]

interface SourceFormState {
  name: string
  adapter: CrawlAdapter
  enabled: boolean
  allowed_hosts: string
  seeds: string
  link_pattern: string
  title_include_pattern: string
  title_exclude_pattern: string
  max_depth: number
  max_tasks: number
  interval_seconds: number
  timeout_seconds: number
  respect_robots: boolean
  schedule_preset: string
  custom_minutes: string
  default_issuer: string
  default_category: string
  default_tags: string
}

function emptyForm(): SourceFormState {
  return {
    name: '',
    adapter: 'generic',
    enabled: true,
    allowed_hosts: '',
    seeds: '',
    link_pattern: String.raw`\.pdf($|\?)`,
    title_include_pattern: '',
    title_exclude_pattern: '',
    max_depth: 1,
    max_tasks: 20,
    interval_seconds: 2,
    timeout_seconds: 25,
    respect_robots: true,
    schedule_preset: '',
    custom_minutes: '60',
    default_issuer: '',
    default_category: '',
    default_tags: '',
  }
}

function szsePresetForm(): SourceFormState {
  return {
    name: '深交所行政法规（SZSE）',
    adapter: 'szse',
    enabled: true,
    allowed_hosts: 'investor.szse.cn',
    seeds: 'https://investor.szse.cn/lawrules/rules/regu/index.html',
    link_pattern: String.raw`^https://investor\.szse\.cn/lawrules/rules/.*\.pdf(?:\?|$)`,
    title_include_pattern: '',
    title_exclude_pattern: '',
    max_depth: 1,
    max_tasks: 20,
    interval_seconds: 2,
    timeout_seconds: 25,
    respect_robots: true,
    schedule_preset: '1440',
    custom_minutes: '1440',
    default_issuer: '深圳证券交易所',
    default_category: '证券法规',
    default_tags: '深交所,行政法规',
  }
}

function nfraPresetForm(): SourceFormState {
  return {
    name: '国家金融监督管理总局规章库（NFRA）',
    adapter: 'nfra',
    enabled: true,
    allowed_hosts: 'www.nfra.gov.cn',
    seeds: 'https://www.nfra.gov.cn/cn/view/pages/zhengwuxinxi/guizhang.html',
    link_pattern: String.raw`^https://www\.nfra\.gov\.cn/cbircweb/download/downloadguizPdf\?docId=`,
    title_include_pattern: '',
    title_exclude_pattern: '',
    max_depth: 1,
    max_tasks: 20,
    interval_seconds: 2,
    timeout_seconds: 25,
    respect_robots: true,
    schedule_preset: '1440',
    custom_minutes: '1440',
    default_issuer: '国家金融监督管理总局',
    default_category: '部门规章',
    default_tags: '国家金融监管总局,部门规章',
  }
}

function csrcPresetForm(): SourceFormState {
  return {
    name: '中国证监会政策规章（CSRC）',
    adapter: 'csrc',
    enabled: true,
    allowed_hosts: 'www.csrc.gov.cn',
    seeds: 'https://www.csrc.gov.cn/csrc/c106256/fg.shtml',
    link_pattern: String.raw`^https://www\.csrc\.gov\.cn/csrc/.*\.pdf(?:\?|$)`,
    title_include_pattern: '',
    title_exclude_pattern: '',
    max_depth: 1,
    max_tasks: 20,
    interval_seconds: 2,
    timeout_seconds: 25,
    respect_robots: true,
    schedule_preset: '1440',
    custom_minutes: '1440',
    default_issuer: '中国证券监督管理委员会',
    default_category: '证券法规',
    default_tags: '中国证监会,部门规章',
  }
}

function govCnPresetForm(): SourceFormState {
  return {
    name: '国务院政策文件库（经济/国资/财金审计）',
    adapter: 'gov_cn',
    enabled: true,
    allowed_hosts: 'sousuo.www.gov.cn\nwww.gov.cn',
    seeds: [
      'https://sousuo.www.gov.cn/zcwjk/policyDocumentLibrary?q=&t=zhengcelibrary_gw_bm&childtype=1080',
      'https://sousuo.www.gov.cn/zcwjk/policyDocumentLibrary?q=&t=zhengcelibrary_gw_bm&childtype=1081',
    ].join('\n'),
    link_pattern: String.raw`^https://www\.gov\.cn/zhengce/.*(?:\.htm|\.pdf)(?:\?|$)`,
    title_include_pattern: String.raw`(?:条例|办法|规定|规则|细则|准则|指引|指南|规范|章程)`,
    title_exclude_pattern: String.raw`(?:(?<!》)的通知$|批复|复函|名单|抽样调查|普查|人事|任免|领导小组|快报|备案情况表|答记者问|工作要点|年度报告|公告|通告)`,
    max_depth: 1,
    max_tasks: 22,
    interval_seconds: 2,
    timeout_seconds: 25,
    respect_robots: true,
    schedule_preset: '1440',
    custom_minutes: '1440',
    default_issuer: '国务院及各部委',
    default_category: '宏观经济与财金政策',
    default_tags: '国务院政策库,国民经济管理,国有资产监管,财政金融审计',
  }
}

function formFromSource(source: CrawlSource): SourceFormState {
  const minutes = source.schedule_interval_minutes
  const presetValues = new Set(['15', '60', '360', '1440', '10080'])
  const schedule_preset =
    minutes == null ? '' : presetValues.has(String(minutes)) ? String(minutes) : 'custom'
  return {
    name: source.name,
    adapter: source.adapter,
    enabled: source.enabled,
    allowed_hosts: source.allowed_hosts.join('\n'),
    seeds: source.seeds.join('\n'),
    link_pattern: source.link_pattern,
    title_include_pattern: source.title_include_pattern ?? '',
    title_exclude_pattern: source.title_exclude_pattern ?? '',
    max_depth: source.max_depth,
    max_tasks: source.max_tasks,
    interval_seconds: source.interval_seconds,
    timeout_seconds: source.timeout_seconds,
    respect_robots: source.respect_robots,
    schedule_preset,
    custom_minutes: minutes != null ? String(minutes) : '60',
    default_issuer: source.default_issuer ?? '',
    default_category: source.default_category ?? '',
    default_tags: (source.default_tags ?? []).join(', '),
  }
}

function formatSchedule(minutes: number | null): string {
  if (minutes == null) return '仅手动'
  if (minutes % 10080 === 0) return `每 ${minutes / 10080} 周`
  if (minutes % 1440 === 0) return `每 ${minutes / 1440} 天`
  if (minutes % 60 === 0) return `每 ${minutes / 60} 小时`
  return `每 ${minutes} 分钟`
}

function parseLines(raw: string): string[] {
  return raw
    .split(/[\n,]+/)
    .map((item) => item.trim())
    .filter(Boolean)
}

export function AdminCrawlerPage() {
  const { client } = useAuth()
  const [notice, setNotice] = useState('')
  const [actionError, setActionError] = useState<unknown>(null)
  const [busySourceId, setBusySourceId] = useState<string | null>(null)

  const [runSourceFilter, setRunSourceFilter] = useState('')
  const [runStatusFilter, setRunStatusFilter] = useState<CrawlRunStatus | ''>('')
  const [runsPage, setRunsPage] = useState(1)

  // 新建/编辑弹窗状态
  const [editorOpen, setEditorOpen] = useState(false)
  const [editingSource, setEditingSource] = useState<CrawlSource | null>(null)
  const [form, setForm] = useState<SourceFormState>(emptyForm)
  const [saving, setSaving] = useState(false)
  const [formError, setFormError] = useState('')

  // 删除确认弹窗
  const [deletingSource, setDeletingSource] = useState<CrawlSource | null>(null)
  const [deleting, setDeleting] = useState(false)

  // 运行明细弹窗
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null)
  const [runDetail, setRunDetail] = useState<CrawlRunDetail | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState<unknown>(null)

  const sourcesRes = useResource(
    () => client.listCrawlSources(),
    [client],
    (items) => items.some((s) => s.last_status === 'queued' || s.last_status === 'running'),
  )

  const runsRes = useResource(
    () =>
      client.listCrawlRuns({
        source_id: runSourceFilter || undefined,
        status: runStatusFilter || undefined,
        page: runsPage,
        page_size: RUNS_PAGE_SIZE,
      }),
    [client, runSourceFilter, runStatusFilter, runsPage],
    (page) => page.items.some((r) => r.status === 'queued' || r.status === 'running'),
  )

  function openCreate() {
    setEditingSource(null)
    setForm(emptyForm())
    setFormError('')
    setEditorOpen(true)
  }

  function openEdit(source: CrawlSource) {
    setEditingSource(source)
    setForm(formFromSource(source))
    setFormError('')
    setEditorOpen(true)
  }

  async function submitSource(event: FormEvent) {
    event.preventDefault()
    setFormError('')
    const allowed_hosts = parseLines(form.allowed_hosts)
    const seeds = parseLines(form.seeds)
    if (!form.name.trim()) {
      setFormError('请填写采集源名称。')
      return
    }
    if (!allowed_hosts.length) {
      setFormError('请至少填写一个允许域名。')
      return
    }
    if (!seeds.length) {
      setFormError('请至少填写一个种子 URL。')
      return
    }
    let schedule_interval_minutes: number | null = null
    if (form.schedule_preset === 'custom') {
      const parsed = Number(form.custom_minutes)
      if (!Number.isInteger(parsed) || parsed < 15) {
        setFormError('自定义同步周期必须为不小于 15 的整数分钟。')
        return
      }
      schedule_interval_minutes = parsed
    } else if (form.schedule_preset) {
      schedule_interval_minutes = Number(form.schedule_preset)
    }

    const tags = parseLines(form.default_tags)
    const payload: CrawlSourcePayload = {
      name: form.name.trim(),
      adapter: form.adapter,
      enabled: form.enabled,
      allowed_hosts,
      seeds,
      link_pattern: form.link_pattern.trim(),
      title_include_pattern: form.title_include_pattern.trim() || null,
      title_exclude_pattern: form.title_exclude_pattern.trim() || null,
      max_depth: Number(form.max_depth),
      max_tasks: Number(form.max_tasks),
      interval_seconds: Number(form.interval_seconds),
      timeout_seconds: Number(form.timeout_seconds),
      respect_robots: form.respect_robots,
      default_issuer: form.default_issuer.trim() || null,
      default_category: form.default_category.trim() || null,
      default_tags: tags.length ? tags : null,
      schedule_interval_minutes,
    }

    setSaving(true)
    try {
      if (editingSource) {
        await client.updateCrawlSource(editingSource.id, payload)
        setNotice(`已更新采集源「${payload.name}」。`)
      } else {
        await client.createCrawlSource(payload)
        setNotice(`已创建采集源「${payload.name}」。`)
      }
      setEditorOpen(false)
      sourcesRes.reload()
    } catch (caught) {
      setFormError(errorMessage(caught))
    } finally {
      setSaving(false)
    }
  }

  async function triggerSync(source: CrawlSource) {
    setBusySourceId(source.id)
    setActionError(null)
    setNotice('')
    try {
      await client.triggerCrawlSource(source.id)
      setNotice(`已为「${source.name}」触发增量同步，后台 worker 正在处理。`)
      sourcesRes.reload()
      runsRes.reload()
    } catch (caught) {
      setActionError(caught)
    } finally {
      setBusySourceId(null)
    }
  }

  async function toggleEnabled(source: CrawlSource) {
    setBusySourceId(source.id)
    setActionError(null)
    setNotice('')
    try {
      await client.updateCrawlSource(source.id, { enabled: !source.enabled })
      setNotice(`已${source.enabled ? '停用' : '启用'}采集源「${source.name}」。`)
      sourcesRes.reload()
    } catch (caught) {
      setActionError(caught)
    } finally {
      setBusySourceId(null)
    }
  }

  async function confirmDelete() {
    if (!deletingSource) return
    setDeleting(true)
    setActionError(null)
    try {
      await client.deleteCrawlSource(deletingSource.id)
      setNotice(`已删除采集源「${deletingSource.name}」，已入库制度不受影响。`)
      setDeletingSource(null)
      sourcesRes.reload()
      runsRes.reload()
    } catch (caught) {
      setActionError(caught)
      setDeletingSource(null)
    } finally {
      setDeleting(false)
    }
  }

  async function openRunDetail(runId: string) {
    setSelectedRunId(runId)
    setRunDetail(null)
    setDetailError(null)
    setDetailLoading(true)
    try {
      const detail = await client.getCrawlRun(runId)
      setRunDetail(detail)
    } catch (caught) {
      setDetailError(caught)
    } finally {
      setDetailLoading(false)
    }
  }

  const sources = sourcesRes.data ?? []

  return (
    <>
      <header className="page-heading">
        <div className="page-heading-text">
          <span className="page-kicker">Incremental Ingestion</span>
          <h1>增量采集</h1>
          <p>
            管理监管网站采集源并定时或手动增量同步 PDF
            原件。新增与更新版本自动进入解析与知识图谱流水线，审核后发布上线。
          </p>
        </div>
        <button type="button" className="btn btn-primary" onClick={openCreate}>
          <Plus size={15} aria-hidden="true" />
          新建采集源
        </button>
      </header>

      {notice && <Notice kind="info">{notice}</Notice>}
      {actionError != null && <Notice kind="error">{errorMessage(actionError)}</Notice>}

      <section aria-labelledby="crawl-sources-heading" style={{ marginBottom: '2rem' }}>
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            marginBottom: '0.75rem',
          }}
        >
          <h2 id="crawl-sources-heading" style={{ margin: 0, fontSize: '1.05rem' }}>
            采集源配置
          </h2>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => {
              sourcesRes.reload()
              runsRes.reload()
            }}
          >
            <RotateCw size={14} aria-hidden="true" />
            刷新
          </button>
        </div>

        {sourcesRes.error ? (
          <LoadFailure error={sourcesRes.error} onRetry={sourcesRes.reload} />
        ) : sourcesRes.loading && !sourcesRes.data ? (
          <LoadingState>正在加载采集源…</LoadingState>
        ) : sources.length === 0 ? (
          <div className="empty-state">
            <p>尚未配置采集源。可点击右上角「新建采集源」，一键载入深交所行政法规预置模板。</p>
            <button
              type="button"
              className="btn btn-primary"
              onClick={() => {
                setEditingSource(null)
                setForm(szsePresetForm())
                setFormError('')
                setEditorOpen(true)
              }}
            >
              <Sparkles size={15} aria-hidden="true" />
              使用深交所预置模板新建
            </button>
          </div>
        ) : (
          <div className="admin-table-wrap">
            <table className="admin-table">
              <thead>
                <tr>
                  <th>采集源</th>
                  <th>适配器 / 范围</th>
                  <th>定时策略</th>
                  <th>最近同步</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {sources.map((source) => {
                  const active = source.last_status === 'queued' || source.last_status === 'running'
                  const busy = busySourceId === source.id
                  return (
                    <tr key={source.id}>
                      <td>
                        <div style={{ fontWeight: 600 }}>{source.name}</div>
                        <div style={{ fontSize: '0.8rem', opacity: 0.75 }}>
                          {source.default_issuer || '未设置默认机构'}
                          {source.default_category ? ` · ${source.default_category}` : ''}
                        </div>
                      </td>
                      <td>
                        <div style={{ display: 'flex', gap: '0.35rem', flexWrap: 'wrap' }}>
                          <Tag tone="neutral">{ADAPTER_LABELS[source.adapter]}</Tag>
                          <Tag tone={source.enabled ? 'good' : 'neutral'}>
                            {source.enabled ? '已启用' : '已停用'}
                          </Tag>
                        </div>
                        <div style={{ fontSize: '0.78rem', opacity: 0.75, marginTop: '0.25rem' }}>
                          {source.allowed_hosts.join(', ')} · 深度 {source.max_depth} · 上限{' '}
                          {source.max_tasks}
                        </div>
                      </td>
                      <td>
                        <div style={{ display: 'flex', alignItems: 'center', gap: '0.3rem' }}>
                          <Clock size={13} aria-hidden="true" />
                          <span>{formatSchedule(source.schedule_interval_minutes)}</span>
                        </div>
                        {source.next_run_at && (
                          <div style={{ fontSize: '0.78rem', opacity: 0.75 }}>
                            下次：{formatDateTime(source.next_run_at)}
                          </div>
                        )}
                      </td>
                      <td>
                        <Tag tone={SOURCE_STATUS[source.last_status].tone}>
                          {SOURCE_STATUS[source.last_status].label}
                        </Tag>
                        <div style={{ fontSize: '0.78rem', opacity: 0.75, marginTop: '0.25rem' }}>
                          {source.last_run_at ? formatDateTime(source.last_run_at) : '—'}
                        </div>
                      </td>
                      <td>
                        <div style={{ display: 'flex', gap: '0.35rem', flexWrap: 'wrap' }}>
                          <button
                            type="button"
                            className="btn btn-ink btn-sm"
                            disabled={busy || active}
                            onClick={() => triggerSync(source)}
                          >
                            <Play size={13} aria-hidden="true" />
                            立即同步
                          </button>
                          <button
                            type="button"
                            className="btn btn-sm"
                            disabled={busy}
                            onClick={() => openEdit(source)}
                          >
                            <Pencil size={13} aria-hidden="true" />
                            编辑
                          </button>
                          <button
                            type="button"
                            className="btn btn-sm"
                            disabled={busy}
                            onClick={() => toggleEnabled(source)}
                          >
                            <Power size={13} aria-hidden="true" />
                            {source.enabled ? '停用' : '启用'}
                          </button>
                          <button
                            type="button"
                            className="btn btn-sm"
                            disabled={busy || active}
                            onClick={() => setDeletingSource(source)}
                          >
                            <Trash2 size={13} aria-hidden="true" />
                            删除
                          </button>
                        </div>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section aria-labelledby="crawl-runs-heading">
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            flexWrap: 'wrap',
            gap: '0.75rem',
            marginBottom: '0.75rem',
          }}
        >
          <h2 id="crawl-runs-heading" style={{ margin: 0, fontSize: '1.05rem' }}>
            同步历史
          </h2>
          <div style={{ display: 'flex', gap: '0.5rem', alignItems: 'center' }}>
            <Select
              id="run-source-filter"
              inline
              value={runSourceFilter}
              options={[
                { value: '', label: '全部采集源' },
                ...sources.map((s) => ({ value: s.id, label: s.name })),
              ]}
              onChange={(next) => {
                setRunSourceFilter(next)
                setRunsPage(1)
              }}
            />
            <Select
              id="run-status-filter"
              inline
              value={runStatusFilter}
              options={[
                { value: '', label: '全部状态' },
                ...(Object.keys(RUN_STATUS) as CrawlRunStatus[]).map((s) => ({
                  value: s,
                  label: RUN_STATUS[s].label,
                })),
              ]}
              onChange={(next) => {
                setRunStatusFilter(next as CrawlRunStatus | '')
                setRunsPage(1)
              }}
            />
          </div>
        </div>

        {runsRes.error ? (
          <LoadFailure error={runsRes.error} onRetry={runsRes.reload} />
        ) : runsRes.loading && !runsRes.data ? (
          <LoadingState>正在加载同步历史…</LoadingState>
        ) : !runsRes.data || runsRes.data.items.length === 0 ? (
          <div className="empty-state">
            <p>暂无同步记录。点击数据源右侧「立即同步」即可发起首次增量采集。</p>
          </div>
        ) : (
          <>
            <div className="admin-table-wrap">
              <table className="admin-table">
                <thead>
                  <tr>
                    <th>采集源</th>
                    <th>触发方式</th>
                    <th>状态</th>
                    <th>统计（发现 / 新增 / 更新 / 未变 / 失败）</th>
                    <th>开始 / 完成时间</th>
                    <th>明细</th>
                  </tr>
                </thead>
                <tbody>
                  {runsRes.data.items.map((run) => (
                    <tr key={run.id}>
                      <td style={{ fontWeight: 500 }}>{run.source_name}</td>
                      <td>{run.trigger === 'scheduled' ? '定时调度' : '手动触发'}</td>
                      <td>
                        <Tag tone={RUN_STATUS[run.status].tone}>{RUN_STATUS[run.status].label}</Tag>
                        {run.error_message && (
                          <div
                            style={{
                              fontSize: '0.78rem',
                              color: 'var(--color-danger, #c62828)',
                              marginTop: '0.25rem',
                            }}
                          >
                            {run.error_message}
                          </div>
                        )}
                      </td>
                      <td style={{ fontVariantNumeric: 'tabular-nums', whiteSpace: 'nowrap' }}>
                        {run.discovered_count} /{' '}
                        <span style={{ fontWeight: 600, color: 'var(--color-success, #2e7d32)' }}>
                          +{run.created_count}
                        </span>{' '}
                        /{' '}
                        <span style={{ fontWeight: 600, color: 'var(--color-accent, #1565c0)' }}>
                          ~{run.updated_count}
                        </span>{' '}
                        / {run.unchanged_count} /{' '}
                        <span
                          style={{
                            color:
                              run.failed_count > 0 ? 'var(--color-danger, #c62828)' : undefined,
                          }}
                        >
                          {run.failed_count}
                        </span>
                      </td>
                      <td style={{ fontSize: '0.82rem' }}>
                        <div>{formatDateTime(run.started_at ?? run.created_at)}</div>
                        <div style={{ opacity: 0.7 }}>
                          {run.finished_at ? formatDateTime(run.finished_at) : '进行中…'}
                        </div>
                      </td>
                      <td>
                        <button
                          type="button"
                          className="btn btn-sm"
                          onClick={() => openRunDetail(run.id)}
                        >
                          <Eye size={13} aria-hidden="true" />
                          查看明细
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <Pagination
              page={runsRes.data.page}
              pageSize={runsRes.data.page_size}
              total={runsRes.data.total}
              unit="条记录"
              onPage={setRunsPage}
            />
          </>
        )}
      </section>

      {editorOpen && (
        <Dialog
          title={editingSource ? '编辑采集源' : '新建采集源'}
          kicker="Crawl Source"
          wide
          busy={saving}
          onClose={() => setEditorOpen(false)}
        >
          <form onSubmit={submitSource} style={{ display: 'grid', gap: '0.85rem' }}>
            {!editingSource && (
              <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap' }}>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => setForm(szsePresetForm())}
                >
                  <Sparkles size={13} aria-hidden="true" />
                  填充深交所行政法规（SZSE 预置）
                </button>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => setForm(nfraPresetForm())}
                >
                  <Sparkles size={13} aria-hidden="true" />
                  填充金融监管总局规章库（NFRA 预置）
                </button>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => setForm(csrcPresetForm())}
                >
                  <Sparkles size={13} aria-hidden="true" />
                  填充证监会政策规章（CSRC 预置）
                </button>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => setForm(govCnPresetForm())}
                >
                  <Sparkles size={13} aria-hidden="true" />
                  填充国务院政策库：经济/国资/财金（GOV.CN 预置）
                </button>
              </div>
            )}

            {formError && <Notice kind="error">{formError}</Notice>}

            <div style={{ display: 'grid', gridTemplateColumns: '2fr 1fr', gap: '0.75rem' }}>
              <label style={{ display: 'grid', gap: '0.25rem' }}>
                <span>采集源名称 *</span>
                <input
                  type="text"
                  required
                  value={form.name}
                  onChange={(e) => setForm({ ...form, name: e.target.value })}
                  placeholder="例如：深交所行政法规"
                />
              </label>
              <label style={{ display: 'grid', gap: '0.25rem' }}>
                <span>解析适配器</span>
                <Select
                  id="source-adapter"
                  value={form.adapter}
                  options={[
                    { value: 'szse', label: '深交所 (SZSE)' },
                    { value: 'nfra', label: '国家金融监管总局 (NFRA)' },
                    { value: 'csrc', label: '中国证监会 (CSRC)' },
                    { value: 'gov_cn', label: '国务院政策文件库 (GOV.CN)' },
                    { value: 'generic', label: '通用 HTML / PDF' },
                  ]}
                  onChange={(next) => setForm({ ...form, adapter: next as CrawlAdapter })}
                />
              </label>
            </div>

            <label style={{ display: 'grid', gap: '0.25rem' }}>
              <span>允许域名白名单（每行或逗号分隔，仅填主机名）*</span>
              <textarea
                rows={2}
                required
                value={form.allowed_hosts}
                onChange={(e) => setForm({ ...form, allowed_hosts: e.target.value })}
                placeholder="investor.szse.cn"
              />
            </label>

            <label style={{ display: 'grid', gap: '0.25rem' }}>
              <span>种子页面 URL（每行一个，须属于允许域名）*</span>
              <textarea
                rows={2}
                required
                value={form.seeds}
                onChange={(e) => setForm({ ...form, seeds: e.target.value })}
                placeholder="https://investor.szse.cn/lawrules/rules/regu/index.html"
              />
            </label>

            <label style={{ display: 'grid', gap: '0.25rem' }}>
              <span>目标链接正则（匹配需要跟进或下载的 PDF 链接）</span>
              <input
                type="text"
                required
                value={form.link_pattern}
                onChange={(e) => setForm({ ...form, link_pattern: e.target.value })}
              />
            </label>

            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '0.75rem' }}>
              <label style={{ display: 'grid', gap: '0.25rem' }}>
                <span>标题白名单正则（可选，留空不限）</span>
                <input
                  type="text"
                  value={form.title_include_pattern}
                  onChange={(e) => setForm({ ...form, title_include_pattern: e.target.value })}
                  placeholder="例如：(?:条例|办法|规定|规则|细则)"
                />
              </label>
              <label style={{ display: 'grid', gap: '0.25rem' }}>
                <span>标题黑名单正则（可选，命中则排除）</span>
                <input
                  type="text"
                  value={form.title_exclude_pattern}
                  onChange={(e) => setForm({ ...form, title_exclude_pattern: e.target.value })}
                  placeholder="例如：(?:通知|批复|复函|名单|抽样调查)"
                />
              </label>
            </div>

            <div
              style={{
                display: 'grid',
                gridTemplateColumns: 'repeat(4, minmax(0, 1fr))',
                gap: '0.65rem',
              }}
            >
              <label style={{ display: 'grid', gap: '0.25rem' }}>
                <span>最大深度</span>
                <input
                  type="number"
                  min={0}
                  max={5}
                  value={form.max_depth}
                  onChange={(e) => setForm({ ...form, max_depth: Number(e.target.value) })}
                />
              </label>
              <label style={{ display: 'grid', gap: '0.25rem' }}>
                <span>单次任务上限</span>
                <input
                  type="number"
                  min={1}
                  max={2000}
                  value={form.max_tasks}
                  onChange={(e) => setForm({ ...form, max_tasks: Number(e.target.value) })}
                />
              </label>
              <label style={{ display: 'grid', gap: '0.25rem' }}>
                <span>请求间隔 (秒)</span>
                <input
                  type="number"
                  min={0}
                  max={60}
                  step={0.5}
                  value={form.interval_seconds}
                  onChange={(e) => setForm({ ...form, interval_seconds: Number(e.target.value) })}
                />
              </label>
              <label style={{ display: 'grid', gap: '0.25rem' }}>
                <span>超时 (秒)</span>
                <input
                  type="number"
                  min={3}
                  max={120}
                  value={form.timeout_seconds}
                  onChange={(e) => setForm({ ...form, timeout_seconds: Number(e.target.value) })}
                />
              </label>
            </div>

            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '0.75rem' }}>
              <label style={{ display: 'grid', gap: '0.25rem' }}>
                <span>定时增量同步周期</span>
                <Select
                  id="source-schedule"
                  value={form.schedule_preset}
                  options={SCHEDULE_PRESETS}
                  onChange={(next) => setForm({ ...form, schedule_preset: next })}
                />
              </label>
              {form.schedule_preset === 'custom' && (
                <label style={{ display: 'grid', gap: '0.25rem' }}>
                  <span>自定义分钟数（≥ 15）</span>
                  <input
                    type="number"
                    min={15}
                    max={43200}
                    value={form.custom_minutes}
                    onChange={(e) => setForm({ ...form, custom_minutes: e.target.value })}
                  />
                </label>
              )}
            </div>

            <div
              style={{
                display: 'grid',
                gridTemplateColumns: 'repeat(3, minmax(0, 1fr))',
                gap: '0.65rem',
              }}
            >
              <label style={{ display: 'grid', gap: '0.25rem' }}>
                <span>默认发布机构</span>
                <input
                  type="text"
                  value={form.default_issuer}
                  onChange={(e) => setForm({ ...form, default_issuer: e.target.value })}
                  placeholder="例如：深圳证券交易所"
                />
              </label>
              <label style={{ display: 'grid', gap: '0.25rem' }}>
                <span>默认制度分类</span>
                <input
                  type="text"
                  value={form.default_category}
                  onChange={(e) => setForm({ ...form, default_category: e.target.value })}
                  placeholder="例如：证券法规"
                />
              </label>
              <label style={{ display: 'grid', gap: '0.25rem' }}>
                <span>默认标签（逗号分隔）</span>
                <input
                  type="text"
                  value={form.default_tags}
                  onChange={(e) => setForm({ ...form, default_tags: e.target.value })}
                  placeholder="深交所, 行政法规"
                />
              </label>
            </div>

            <div style={{ display: 'flex', gap: '1.25rem', alignItems: 'center' }}>
              <label style={{ display: 'flex', alignItems: 'center', gap: '0.4rem' }}>
                <input
                  type="checkbox"
                  checked={form.respect_robots}
                  onChange={(e) => setForm({ ...form, respect_robots: e.target.checked })}
                />
                <span>遵守 robots.txt</span>
              </label>
              <label style={{ display: 'flex', alignItems: 'center', gap: '0.4rem' }}>
                <input
                  type="checkbox"
                  checked={form.enabled}
                  onChange={(e) => setForm({ ...form, enabled: e.target.checked })}
                />
                <span>启用采集源</span>
              </label>
            </div>

            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '0.5rem' }}>
              <button
                type="button"
                className="btn"
                disabled={saving}
                onClick={() => setEditorOpen(false)}
              >
                取消
              </button>
              <button type="submit" className="btn btn-primary" disabled={saving}>
                {saving ? '保存中…' : editingSource ? '保存修改' : '创建采集源'}
              </button>
            </div>
          </form>
        </Dialog>
      )}

      {deletingSource && (
        <Dialog
          title="删除采集源"
          kicker="Confirm Delete"
          busy={deleting}
          onClose={() => setDeletingSource(null)}
        >
          <p>
            确认删除采集源「{deletingSource.name}」吗？该操作会移除采集源及其历史同步日志，但
            <strong>保留所有已入库的金融制度与版本</strong>。
          </p>
          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '0.5rem' }}>
            <button
              type="button"
              className="btn"
              disabled={deleting}
              onClick={() => setDeletingSource(null)}
            >
              取消
            </button>
            <button
              type="button"
              className="btn btn-primary"
              disabled={deleting}
              onClick={confirmDelete}
            >
              {deleting ? '删除中…' : '确认删除'}
            </button>
          </div>
        </Dialog>
      )}

      {selectedRunId && (
        <Dialog
          title={runDetail ? `同步明细 · ${runDetail.source_name}` : '同步明细'}
          kicker="Crawl Run Detail"
          wide
          busy={false}
          onClose={() => {
            setSelectedRunId(null)
            setRunDetail(null)
          }}
        >
          {detailLoading ? (
            <LoadingState>正在加载同步明细…</LoadingState>
          ) : detailError ? (
            <LoadFailure error={detailError} onRetry={() => openRunDetail(selectedRunId)} />
          ) : runDetail ? (
            <div style={{ display: 'grid', gap: '0.75rem' }}>
              <div
                style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap', alignItems: 'center' }}
              >
                <Tag tone={RUN_STATUS[runDetail.status].tone}>
                  {RUN_STATUS[runDetail.status].label}
                </Tag>
                <span style={{ fontSize: '0.85rem' }}>
                  发现 {runDetail.discovered_count} · 新增 {runDetail.created_count} · 更新{' '}
                  {runDetail.updated_count} · 未变 {runDetail.unchanged_count} · 失败{' '}
                  {runDetail.failed_count}
                </span>
              </div>
              {runDetail.items.length === 0 ? (
                <p style={{ opacity: 0.75 }}>本次同步未产生可展示的明细条目。</p>
              ) : (
                <div className="admin-table-wrap" style={{ maxHeight: '55vh', overflowY: 'auto' }}>
                  <table className="admin-table">
                    <thead>
                      <tr>
                        <th>结果</th>
                        <th>制度标题 / 下载地址</th>
                        <th>快捷跳转</th>
                      </tr>
                    </thead>
                    <tbody>
                      {runDetail.items.map((item) => (
                        <tr key={item.id}>
                          <td>
                            <Tag tone={ITEM_STATUS[item.last_status].tone}>
                              {ITEM_STATUS[item.last_status].label}
                            </Tag>
                          </td>
                          <td>
                            <div style={{ fontWeight: 500 }}>{item.title || '未提取标题'}</div>
                            <a
                              href={item.download_url}
                              target="_blank"
                              rel="noreferrer"
                              style={{
                                fontSize: '0.78rem',
                                wordBreak: 'break-all',
                                display: 'inline-flex',
                                alignItems: 'center',
                                gap: '0.2rem',
                              }}
                            >
                              {item.download_url}
                              <ExternalLink size={11} aria-hidden="true" />
                            </a>
                            {item.last_error && (
                              <div
                                style={{
                                  fontSize: '0.78rem',
                                  color: 'var(--color-danger, #c62828)',
                                }}
                              >
                                {item.last_error}
                              </div>
                            )}
                          </td>
                          <td>
                            <div style={{ display: 'flex', gap: '0.4rem', flexWrap: 'wrap' }}>
                              {item.document_id && (
                                <Link
                                  to={`/admin/documents/${item.document_id}/versions`}
                                  className="btn btn-sm"
                                >
                                  审核/版本
                                </Link>
                              )}
                              {item.latest_job_id && (
                                <Link
                                  to={`/admin/imports/${item.latest_job_id}`}
                                  className="btn btn-sm"
                                >
                                  解析进度
                                </Link>
                              )}
                            </div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          ) : null}
        </Dialog>
      )}
    </>
  )
}
