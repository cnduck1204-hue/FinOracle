import { useState, type FormEvent } from 'react'
import { Clock, ExternalLink, Globe, History, Play, Plus, RotateCw, Sparkles } from 'lucide-react'
import { Link } from 'react-router-dom'
import { useAuth } from '../auth/AuthProvider'
import { Dialog } from '../components/Dialog'
import {
  ConfirmDialog,
  LoadFailure,
  LoadingState,
  Pagination,
  Tag,
} from '../components/IngestionUi'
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
  pbc: '中国人民银行 (PBC)',
  safe: '国家外汇管理局 (SAFE)',
  flk: '国家法律法规数据库 (FLK)',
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
    respect_robots: false,
    schedule_preset: '1440',
    custom_minutes: '1440',
    default_issuer: '国务院及各部委',
    default_category: '宏观经济与财金政策',
    default_tags: '国务院政策库,国民经济管理,国有资产监管,财政金融审计',
  }
}

function szseJudicialPresetForm(): SourceFormState {
  return {
    ...szsePresetForm(),
    name: '金融证券司法解释（SZSE）',
    seeds: 'https://investor.szse.cn/lawrules/rules/judicial/index.html',
    link_pattern: String.raw`^https://investor\.szse\.cn/lawrules/rules/judicial/.*\.pdf(?:\?|$)`,
    max_tasks: 10,
    default_issuer: '最高人民法院、最高人民检察院',
    default_category: '司法解释',
    default_tags: '深交所汇编,司法解释',
  }
}

function csrcGuidePresetForm(): SourceFormState {
  return {
    ...szsePresetForm(),
    name: '证监会监管规则适用指引（SZSE汇编）',
    seeds: 'https://investor.szse.cn/lawrules/csrcrules/guide/index.html',
    link_pattern: String.raw`^https://investor\.szse\.cn/lawrules/csrcrules/guide/.*\.pdf(?:\?|$)`,
    max_tasks: 10,
    default_issuer: '中国证券监督管理委员会',
    default_category: '监管指引',
    default_tags: '证监会,监管规则适用指引',
  }
}

function govCnPbcPresetForm(): SourceFormState {
  return {
    ...govCnPresetForm(),
    name: '人民银行与金融规章（国务院政策库）',
    seeds:
      'https://sousuo.www.gov.cn/zcwjk/policyDocumentLibrary?q=%E4%B8%AD%E5%9B%BD%E4%BA%BA%E6%B0%91%E9%93%B6%E8%A1%8C%E4%BB%A4&t=zhengcelibrary_gw_bm&childtype=1081',
    max_tasks: 10,
    default_issuer: '中国人民银行',
    default_category: '央行与金融监管',
    default_tags: '国务院政策库,中国人民银行',
  }
}

function govCnMofPresetForm(): SourceFormState {
  return {
    ...govCnPresetForm(),
    name: '财政部财会与金融规章（国务院政策库）',
    seeds:
      'https://sousuo.www.gov.cn/zcwjk/policyDocumentLibrary?q=%E8%B4%A2%E6%94%BF%E9%83%A8%E4%BB%A4&t=zhengcelibrary_gw_bm&childtype=1081',
    title_include_pattern: String.raw`(?=.*(?:金融|银行|保险|证券|基金|期货|信托|外汇|支付|会计|审计|资产评估|担保|信贷|融资|票据|债))(?=.*(?:条例|办法|规定|规则|细则|准则|指引|指南|规范|章程))`,
    title_exclude_pattern: String.raw`(?:(?<!》)的通知$|批复|复函|名单|抽样调查|普查|人事|任免|领导小组|快报|备案情况表|答记者问|工作要点|年度报告|公告|通告|补贴|补助|以旧换新|采购)`,
    max_tasks: 10,
    default_issuer: '财政部',
    default_category: '财政与会计制度',
    default_tags: '国务院政策库,财政部',
  }
}

function pbcPresetForm(): SourceFormState {
  return {
    name: '中国人民银行部门规章（PBC）',
    adapter: 'pbc',
    enabled: true,
    allowed_hosts: 'www.pbc.gov.cn',
    seeds: 'http://www.pbc.gov.cn/tiaofasi/144941/144957/index.html',
    link_pattern: String.raw`^https?://www\.pbc\.gov\.cn/tiaofasi/144941/\d+/\d+/index\.html$`,
    title_include_pattern: '',
    title_exclude_pattern: String.raw`(?:关于(?:修改|修订|废止|清理).*的决定|法规目录|失效.*目录|废止.*目录|答记者问|征求意见)`,
    max_depth: 1,
    max_tasks: 10,
    interval_seconds: 2,
    timeout_seconds: 25,
    respect_robots: false,
    schedule_preset: '1440',
    custom_minutes: '1440',
    default_issuer: '中国人民银行',
    default_category: '央行规章',
    default_tags: '中国人民银行,部门规章',
  }
}

function safePresetForm(): SourceFormState {
  return {
    name: '国家外汇管理局政策法规（SAFE）',
    adapter: 'safe',
    enabled: true,
    allowed_hosts: 'www.safe.gov.cn',
    seeds: 'https://www.safe.gov.cn/safe/zcfg/index.html',
    link_pattern: String.raw`^https://www\.safe\.gov\.cn/safe/\d{4}/\d{4}/\d+\.html$`,
    title_include_pattern: '',
    title_exclude_pattern: String.raw`(?:关于(?:修改|修订|废止|清理).*的决定|法规目录|失效.*目录|废止.*目录|答记者问|征求意见)`,
    max_depth: 1,
    max_tasks: 10,
    interval_seconds: 2,
    timeout_seconds: 25,
    respect_robots: true,
    schedule_preset: '1440',
    custom_minutes: '1440',
    default_issuer: '国家外汇管理局',
    default_category: '外汇管理',
    default_tags: '国家外汇管理局,外汇政策法规',
  }
}

function nfraNormativePresetForm(): SourceFormState {
  return {
    ...nfraPresetForm(),
    name: '国家金融监督管理总局规范性文件（NFRA）',
    seeds: 'https://www.nfra.gov.cn/cn/view/pages/zhengwuxinxi/guizhang.html?itemId=928',
    link_pattern: String.raw`^https://www\.nfra\.gov\.cn/cbircweb/download/downloadPdf\?docId=`,
    title_exclude_pattern: String.raw`(?:答记者问|征求意见|批复|复函|人事|任免)`,
    max_tasks: 20,
    default_issuer: '国家金融监督管理总局',
    default_category: '银行保险规范性文件',
    default_tags: '国家金融监管总局,规范性文件,银行,保险',
  }
}

function pbcNormativePresetForm(): SourceFormState {
  return {
    ...pbcPresetForm(),
    name: '中国人民银行规范性文件（PBC）',
    seeds: 'https://www.pbc.gov.cn/tiaofasi/144941/3581332/index.html',
    default_category: '央行规范性文件',
    default_tags: '中国人民银行,规范性文件',
  }
}

function flkPresetForm(): SourceFormState {
  return {
    name: '国家金融与商事法律（国家法律法规数据库 FLK）',
    adapter: 'flk',
    enabled: true,
    allowed_hosts: 'flk.npc.gov.cn\nflkoss.obs-bj2.cucloud.cn',
    seeds: 'https://flk.npc.gov.cn/?sxx=3',
    link_pattern: String.raw`^https://flk\.npc\.gov\.cn/law-search/download/pc\?format=pdf&bbbs=`,
    title_include_pattern: String.raw`(?:银行|证券|保险|基金|期货|信托|票据|反洗钱|公司|破产|担保|外商投资|会计|审计|价格|数据安全|个人信息保护|网络安全|民法典|行政处罚|行政许可|行政复议)`,
    title_exclude_pattern: String.raw`(?:修正案|修改.*的决定|废止)`,
    max_depth: 1,
    max_tasks: 25,
    interval_seconds: 2,
    timeout_seconds: 25,
    respect_robots: false,
    schedule_preset: '10080',
    custom_minutes: '10080',
    default_issuer: '全国人民代表大会及其常务委员会',
    default_category: '国家法律',
    default_tags: '国家法律法规数据库,国家法律,现行有效',
  }
}

function flkAdminRegPresetForm(): SourceFormState {
  return {
    ...flkPresetForm(),
    name: '国务院金融行政法规（国家法律法规数据库 FLK）',
    seeds: 'https://flk.npc.gov.cn/?flfgCodeId=210&sxx=3',
    title_include_pattern: String.raw`(?:存款保险|非法集资|私募投资基金|非银行支付机构|外汇管理|融资担保|征信业|证券公司|期货交易|金融|银行|保险|信托|票据|现金管理|人民币管理|储蓄管理|国库券|企业债券|上市公司监督)`,
    title_exclude_pattern: String.raw`(?:修正案|修改.*的决定|废止|批复)`,
    max_tasks: 30,
    default_issuer: '国务院',
    default_category: '行政法规',
    default_tags: '国家法律法规数据库,行政法规,现行有效',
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

function parseSeedLines(raw: string): string[] {
  return raw
    .split(/\r?\n+/)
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
    const seeds = parseSeedLines(form.seeds)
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

      {notice && <Notice kind="success">{notice}</Notice>}
      {actionError != null && (
        <Notice kind="error" error={actionError}>
          {errorMessage(actionError)}
        </Notice>
      )}

      <section className="admin-list crawler-section" aria-labelledby="crawl-sources-heading">
        <div className="admin-section-heading">
          <h2 id="crawl-sources-heading">
            <Globe size={17} aria-hidden="true" />
            采集源配置
          </h2>
          <button
            type="button"
            className="text-button"
            onClick={() => {
              sourcesRes.reload()
              runsRes.reload()
            }}
          >
            <RotateCw size={13} aria-hidden="true" />
            刷新列表
          </button>
        </div>

        {sourcesRes.error ? (
          <LoadFailure error={sourcesRes.error} onRetry={sourcesRes.reload} />
        ) : sourcesRes.loading && !sourcesRes.data ? (
          <LoadingState>正在加载采集源…</LoadingState>
        ) : sources.length === 0 ? (
          <div className="crawler-empty">
            <p>尚未配置采集源。可点击右上角「新建采集源」，或一键载入深交所行政法规预置模板。</p>
            <button
              type="button"
              className="btn btn-ink btn-sm"
              onClick={() => {
                setEditingSource(null)
                setForm(szsePresetForm())
                setFormError('')
                setEditorOpen(true)
              }}
            >
              <Sparkles size={14} aria-hidden="true" />
              使用深交所预置模板新建
            </button>
          </div>
        ) : (
          <div className="admin-table-wrap" tabIndex={0} aria-label="采集源列表，可横向滚动">
            <table className="admin-table crawler-sources-table">
              <thead>
                <tr>
                  <th scope="col" className="row-index">
                    序号
                  </th>
                  <th scope="col" className="crawler-source-cell">
                    采集源
                  </th>
                  <th scope="col">适配器 / 范围</th>
                  <th scope="col">定时策略</th>
                  <th scope="col">最近同步</th>
                  <th scope="col">操作</th>
                </tr>
              </thead>
              <tbody>
                {sources.map((source, index) => {
                  const active = source.last_status === 'queued' || source.last_status === 'running'
                  const busy = busySourceId === source.id
                  return (
                    <tr key={source.id}>
                      <td className="row-index">{String(index + 1).padStart(2, '0')}</td>
                      <td>
                        <strong>{source.name}</strong>
                        <small>
                          {source.default_issuer || '未设置默认机构'}
                          {source.default_category ? ` · ${source.default_category}` : ''}
                        </small>
                      </td>
                      <td>
                        <div className="crawler-tags">
                          <Tag tone="neutral">{ADAPTER_LABELS[source.adapter]}</Tag>
                          <Tag tone={source.enabled ? 'good' : 'neutral'}>
                            {source.enabled ? '已启用' : '已停用'}
                          </Tag>
                        </div>
                        <small>
                          {source.allowed_hosts.join(', ')} · 深度 {source.max_depth} · 上限{' '}
                          {source.max_tasks}
                        </small>
                      </td>
                      <td>
                        <span className="crawler-schedule">
                          <Clock size={13} aria-hidden="true" />
                          {formatSchedule(source.schedule_interval_minutes)}
                        </span>
                        {source.next_run_at && (
                          <small>下次：{formatDateTime(source.next_run_at)}</small>
                        )}
                      </td>
                      <td>
                        <Tag tone={SOURCE_STATUS[source.last_status].tone}>
                          {SOURCE_STATUS[source.last_status].label}
                        </Tag>
                        <small>
                          {source.last_run_at ? formatDateTime(source.last_run_at) : '—'}
                        </small>
                      </td>
                      <td>
                        <div className="crawler-source-actions">
                          <button
                            type="button"
                            className="btn btn-ink btn-sm"
                            disabled={busy || active}
                            onClick={() => triggerSync(source)}
                          >
                            <Play size={12} aria-hidden="true" />
                            立即同步
                          </button>
                          <div className="admin-row-actions">
                            <button
                              type="button"
                              className="text-button"
                              disabled={busy}
                              onClick={() => openEdit(source)}
                            >
                              编辑
                            </button>
                            <button
                              type="button"
                              className="text-button"
                              disabled={busy}
                              onClick={() => toggleEnabled(source)}
                            >
                              {source.enabled ? '停用' : '启用'}
                            </button>
                            <button
                              type="button"
                              className="text-button danger-link"
                              disabled={busy || active}
                              onClick={() => setDeletingSource(source)}
                            >
                              删除
                            </button>
                          </div>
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

      <section className="admin-list crawler-section" aria-labelledby="crawl-runs-heading">
        <div className="admin-section-heading">
          <h2 id="crawl-runs-heading">
            <History size={17} aria-hidden="true" />
            同步历史
          </h2>
          <div className="crawler-section-tools">
            <Select
              id="run-source-filter"
              size="sm"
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
              size="sm"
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
          <div className="admin-state">
            暂无同步记录。点击采集源右侧「立即同步」即可发起首次增量采集。
          </div>
        ) : (
          <>
            <div className="admin-table-wrap" tabIndex={0} aria-label="同步历史列表，可横向滚动">
              <table className="admin-table">
                <thead>
                  <tr>
                    <th scope="col" className="row-index">
                      序号
                    </th>
                    <th scope="col">采集源</th>
                    <th scope="col">触发方式</th>
                    <th scope="col">状态</th>
                    <th scope="col">发现 / 新增 / 更新 / 未变 / 失败</th>
                    <th scope="col">开始 / 完成时间</th>
                    <th scope="col">操作</th>
                  </tr>
                </thead>
                <tbody>
                  {runsRes.data.items.map((run, index) => (
                    <tr key={run.id}>
                      <td className="row-index">
                        {String(
                          (runsRes.data!.page - 1) * runsRes.data!.page_size + index + 1,
                        ).padStart(2, '0')}
                      </td>
                      <td>
                        <strong>{run.source_name}</strong>
                      </td>
                      <td>{run.trigger === 'scheduled' ? '定时调度' : '手动触发'}</td>
                      <td>
                        <Tag tone={RUN_STATUS[run.status].tone}>{RUN_STATUS[run.status].label}</Tag>
                        {run.error_message && (
                          <span className="crawler-cell-error">{run.error_message}</span>
                        )}
                      </td>
                      <td>
                        <span className="crawler-stats">
                          <span>{run.discovered_count}</span>
                          <span className="crawler-stat-sep">/</span>
                          <span
                            className={run.created_count > 0 ? 'crawler-stat-created' : undefined}
                          >
                            +{run.created_count}
                          </span>
                          <span className="crawler-stat-sep">/</span>
                          <span
                            className={run.updated_count > 0 ? 'crawler-stat-updated' : undefined}
                          >
                            ~{run.updated_count}
                          </span>
                          <span className="crawler-stat-sep">/</span>
                          <span>{run.unchanged_count}</span>
                          <span className="crawler-stat-sep">/</span>
                          <span
                            className={run.failed_count > 0 ? 'crawler-stat-failed' : undefined}
                          >
                            {run.failed_count}
                          </span>
                        </span>
                      </td>
                      <td>
                        <div>{formatDateTime(run.started_at ?? run.created_at)}</div>
                        <small>
                          {run.finished_at ? formatDateTime(run.finished_at) : '进行中…'}
                        </small>
                      </td>
                      <td>
                        <div className="admin-row-actions">
                          <button
                            type="button"
                            className="text-button"
                            onClick={() => openRunDetail(run.id)}
                          >
                            查看明细
                          </button>
                        </div>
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
          wide
          busy={saving}
          onClose={() => setEditorOpen(false)}
        >
          <form className="crawler-form" onSubmit={submitSource}>
            {!editingSource && (
              <div className="crawler-presets" role="group" aria-label="快捷预置模板">
                <span className="crawler-presets-label">
                  <Sparkles size={12} aria-hidden="true" /> 预置模板
                </span>
                <button
                  type="button"
                  className="lib-chip"
                  onClick={() => setForm(szsePresetForm())}
                >
                  深交所（SZSE）
                </button>
                <button
                  type="button"
                  className="lib-chip"
                  onClick={() => setForm(nfraPresetForm())}
                >
                  金融监管总局（NFRA）
                </button>
                <button
                  type="button"
                  className="lib-chip"
                  onClick={() => setForm(csrcPresetForm())}
                >
                  证监会（CSRC）
                </button>
                <button
                  type="button"
                  className="lib-chip"
                  onClick={() => setForm(govCnPresetForm())}
                >
                  国务院政策库（GOV.CN）
                </button>
                <button
                  type="button"
                  className="lib-chip"
                  onClick={() => setForm(pbcPresetForm())}
                >
                  中国人民银行（PBC）
                </button>
                <button
                  type="button"
                  className="lib-chip"
                  onClick={() => setForm(safePresetForm())}
                >
                  国家外汇管理局（SAFE）
                </button>
                <button
                  type="button"
                  className="lib-chip"
                  onClick={() => setForm(szseJudicialPresetForm())}
                >
                  金融司法解释
                </button>
                <button
                  type="button"
                  className="lib-chip"
                  onClick={() => setForm(csrcGuidePresetForm())}
                >
                  证监会适用指引
                </button>
                <button
                  type="button"
                  className="lib-chip"
                  onClick={() => setForm(govCnPbcPresetForm())}
                >
                  人民银行规章
                </button>
                <button
                  type="button"
                  className="lib-chip"
                  onClick={() => setForm(govCnMofPresetForm())}
                >
                  财政部规章
                </button>
                <button
                  type="button"
                  className="lib-chip"
                  onClick={() => setForm(nfraNormativePresetForm())}
                >
                  NFRA 规范性文件
                </button>
                <button
                  type="button"
                  className="lib-chip"
                  onClick={() => setForm(pbcNormativePresetForm())}
                >
                  PBC 规范性文件
                </button>
                <button
                  type="button"
                  className="lib-chip"
                  onClick={() => setForm(flkPresetForm())}
                >
                  国家金融法律 (FLK)
                </button>
                <button
                  type="button"
                  className="lib-chip"
                  onClick={() => setForm(flkAdminRegPresetForm())}
                >
                  金融行政法规 (FLK)
                </button>
              </div>
            )}

            {formError && <Notice kind="error">{formError}</Notice>}

            <div className="crawler-grid-title">
              <div className="form-field">
                <label htmlFor="crawl-name">采集源名称 *</label>
                <div className="input-wrap">
                  <input
                    id="crawl-name"
                    type="text"
                    required
                    value={form.name}
                    onChange={(e) => setForm({ ...form, name: e.target.value })}
                    placeholder="例如：深交所行政法规"
                  />
                </div>
              </div>
              <div className="form-field">
                <label htmlFor="source-adapter">解析适配器</label>
                <Select
                  id="source-adapter"
                  value={form.adapter}
                  options={[
                    { value: 'szse', label: '深交所 (SZSE)' },
                    { value: 'nfra', label: '国家金融监管总局 (NFRA)' },
                    { value: 'csrc', label: '中国证监会 (CSRC)' },
                    { value: 'gov_cn', label: '国务院政策文件库 (GOV.CN)' },
                    { value: 'pbc', label: '中国人民银行 (PBC)' },
                    { value: 'safe', label: '国家外汇管理局 (SAFE)' },
                    { value: 'flk', label: '国家法律法规数据库 (FLK)' },
                    { value: 'generic', label: '通用 HTML / PDF' },
                  ]}
                  onChange={(next) => setForm({ ...form, adapter: next as CrawlAdapter })}
                />
              </div>
            </div>

            <div className="form-field">
              <label htmlFor="crawl-hosts">允许域名白名单（每行或逗号分隔，仅填主机名）*</label>
              <textarea
                id="crawl-hosts"
                rows={2}
                required
                value={form.allowed_hosts}
                onChange={(e) => setForm({ ...form, allowed_hosts: e.target.value })}
                placeholder="investor.szse.cn"
              />
            </div>

            <div className="form-field">
              <label htmlFor="crawl-seeds">种子页面 URL（每行一个，须属于允许域名）*</label>
              <textarea
                id="crawl-seeds"
                rows={2}
                required
                value={form.seeds}
                onChange={(e) => setForm({ ...form, seeds: e.target.value })}
                placeholder="https://investor.szse.cn/lawrules/rules/regu/index.html"
              />
            </div>

            <div className="form-field">
              <label htmlFor="crawl-link-pattern">目标链接正则（匹配需要跟进或下载的链接）</label>
              <div className="input-wrap">
                <input
                  id="crawl-link-pattern"
                  type="text"
                  required
                  value={form.link_pattern}
                  onChange={(e) => setForm({ ...form, link_pattern: e.target.value })}
                />
              </div>
            </div>

            <div className="crawler-grid-2">
              <div className="form-field">
                <label htmlFor="crawl-title-include">标题白名单正则（可选）</label>
                <div className="input-wrap">
                  <input
                    id="crawl-title-include"
                    type="text"
                    value={form.title_include_pattern}
                    onChange={(e) => setForm({ ...form, title_include_pattern: e.target.value })}
                    placeholder="例如：(?:条例|办法|规定|规则|细则)"
                  />
                </div>
              </div>
              <div className="form-field">
                <label htmlFor="crawl-title-exclude">标题黑名单正则（可选）</label>
                <div className="input-wrap">
                  <input
                    id="crawl-title-exclude"
                    type="text"
                    value={form.title_exclude_pattern}
                    onChange={(e) => setForm({ ...form, title_exclude_pattern: e.target.value })}
                    placeholder="例如：(?:通知|批复|复函|名单|抽样调查)"
                  />
                </div>
              </div>
            </div>

            <div className="crawler-grid-4">
              <div className="form-field">
                <label htmlFor="crawl-depth">最大深度</label>
                <div className="input-wrap">
                  <input
                    id="crawl-depth"
                    type="number"
                    min={0}
                    max={5}
                    value={form.max_depth}
                    onChange={(e) => setForm({ ...form, max_depth: Number(e.target.value) })}
                  />
                </div>
              </div>
              <div className="form-field">
                <label htmlFor="crawl-max-tasks">单次任务上限</label>
                <div className="input-wrap">
                  <input
                    id="crawl-max-tasks"
                    type="number"
                    min={1}
                    max={2000}
                    value={form.max_tasks}
                    onChange={(e) => setForm({ ...form, max_tasks: Number(e.target.value) })}
                  />
                </div>
              </div>
              <div className="form-field">
                <label htmlFor="crawl-interval">请求间隔 (秒)</label>
                <div className="input-wrap">
                  <input
                    id="crawl-interval"
                    type="number"
                    min={0}
                    max={60}
                    step={0.5}
                    value={form.interval_seconds}
                    onChange={(e) => setForm({ ...form, interval_seconds: Number(e.target.value) })}
                  />
                </div>
              </div>
              <div className="form-field">
                <label htmlFor="crawl-timeout">超时 (秒)</label>
                <div className="input-wrap">
                  <input
                    id="crawl-timeout"
                    type="number"
                    min={3}
                    max={120}
                    value={form.timeout_seconds}
                    onChange={(e) => setForm({ ...form, timeout_seconds: Number(e.target.value) })}
                  />
                </div>
              </div>
            </div>

            <div className="crawler-grid-2">
              <div className="form-field">
                <label htmlFor="source-schedule">定时增量同步周期</label>
                <Select
                  id="source-schedule"
                  value={form.schedule_preset}
                  options={SCHEDULE_PRESETS}
                  onChange={(next) => setForm({ ...form, schedule_preset: next })}
                />
              </div>
              {form.schedule_preset === 'custom' && (
                <div className="form-field">
                  <label htmlFor="crawl-custom-minutes">自定义分钟数（≥ 15）</label>
                  <div className="input-wrap">
                    <input
                      id="crawl-custom-minutes"
                      type="number"
                      min={15}
                      max={43200}
                      value={form.custom_minutes}
                      onChange={(e) => setForm({ ...form, custom_minutes: e.target.value })}
                    />
                  </div>
                </div>
              )}
            </div>

            <div className="crawler-grid-3">
              <div className="form-field">
                <label htmlFor="crawl-issuer">默认发布机构</label>
                <div className="input-wrap">
                  <input
                    id="crawl-issuer"
                    type="text"
                    value={form.default_issuer}
                    onChange={(e) => setForm({ ...form, default_issuer: e.target.value })}
                    placeholder="例如：深圳证券交易所"
                  />
                </div>
              </div>
              <div className="form-field">
                <label htmlFor="crawl-category">默认制度分类</label>
                <div className="input-wrap">
                  <input
                    id="crawl-category"
                    type="text"
                    value={form.default_category}
                    onChange={(e) => setForm({ ...form, default_category: e.target.value })}
                    placeholder="例如：证券法规"
                  />
                </div>
              </div>
              <div className="form-field">
                <label htmlFor="crawl-tags">默认标签（逗号分隔）</label>
                <div className="input-wrap">
                  <input
                    id="crawl-tags"
                    type="text"
                    value={form.default_tags}
                    onChange={(e) => setForm({ ...form, default_tags: e.target.value })}
                    placeholder="深交所, 行政法规"
                  />
                </div>
              </div>
            </div>

            <div className="crawler-checks">
              <label className="lib-toggle">
                <input
                  type="checkbox"
                  className="ui-checkbox"
                  checked={form.respect_robots}
                  onChange={(e) => setForm({ ...form, respect_robots: e.target.checked })}
                />
                <span>遵守 robots.txt</span>
              </label>
              <label className="lib-toggle">
                <input
                  type="checkbox"
                  className="ui-checkbox"
                  checked={form.enabled}
                  onChange={(e) => setForm({ ...form, enabled: e.target.checked })}
                />
                <span>启用采集源</span>
              </label>
            </div>

            {formError && <Notice kind="error">{formError}</Notice>}

            <div className="profile-actions">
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
        <ConfirmDialog
          danger
          title="确认删除采集源？"
          target={deletingSource.name}
          impact="该操作会移除采集源及其历史同步日志，但保留所有已入库的金融制度与版本。"
          confirmLabel={deleting ? '删除中…' : '确认删除'}
          busy={deleting}
          error={null}
          onConfirm={() => void confirmDelete()}
          onClose={() => setDeletingSource(null)}
        />
      )}

      {selectedRunId && (
        <Dialog
          title={runDetail ? `同步明细 · ${runDetail.source_name}` : '同步明细'}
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
            <div className="crawler-detail-body">
              <div className="crawler-detail-bar">
                <Tag tone={RUN_STATUS[runDetail.status].tone}>
                  {RUN_STATUS[runDetail.status].label}
                </Tag>
                <span>
                  发现 {runDetail.discovered_count} · 新增 {runDetail.created_count} · 更新{' '}
                  {runDetail.updated_count} · 未变 {runDetail.unchanged_count} · 失败{' '}
                  {runDetail.failed_count}
                </span>
              </div>
              {runDetail.items.length === 0 ? (
                <div className="admin-state">本次同步未产生可展示的明细条目。</div>
              ) : (
                <div className="crawler-detail-table">
                  <table className="admin-table">
                    <thead>
                      <tr>
                        <th scope="col">结果</th>
                        <th scope="col">制度标题 / 下载地址</th>
                        <th scope="col">快捷跳转</th>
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
                            <strong>{item.title || '未提取标题'}</strong>
                            <a
                              href={item.download_url}
                              target="_blank"
                              rel="noreferrer"
                              className="crawler-detail-url"
                            >
                              {item.download_url}
                              <ExternalLink size={11} aria-hidden="true" />
                            </a>
                            {item.last_error && (
                              <span className="crawler-cell-error">{item.last_error}</span>
                            )}
                          </td>
                          <td>
                            <div className="admin-row-actions">
                              {item.document_id && (
                                <Link
                                  to={`/admin/documents/${item.document_id}/versions`}
                                  className="text-button"
                                >
                                  审核/版本
                                </Link>
                              )}
                              {item.latest_job_id && (
                                <Link
                                  to={`/admin/imports/${item.latest_job_id}`}
                                  className="text-button"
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
