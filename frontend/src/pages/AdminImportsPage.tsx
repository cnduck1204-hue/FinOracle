import { useEffect, useState, type FormEvent } from 'react'
import { Check, CheckCheck, ListChecks, LoaderCircle, Plus, RotateCw, Search } from 'lucide-react'
import { Link, useSearchParams } from 'react-router-dom'
import { useAuth } from '../auth/AuthProvider'
import {
  ConfirmDialog,
  JobProgress,
  JobStatusTag,
  LoadFailure,
  LoadingState,
  Pagination,
  Tag,
  VersionStatusTag,
} from '../components/IngestionUi'
import { Notice } from '../components/Notice'
import { Select } from '../components/Select'
import { errorMessage } from '../lib/api'
import { formatDateTime } from '../lib/dates'
import { VERSION_STATUS_LABELS, isJobActive, isVersionBusy, type Tone } from '../lib/ingestion'
import type { ImportJob, ImportTask, VersionStatus } from '../lib/types'
import { useResource } from '../lib/useResource'

const PAGE_SIZE = 20

const VERSION_STATUS_OPTIONS: VersionStatus[] = [
  'uploaded',
  'parsing',
  'parsed',
  'indexing',
  'ready',
  'published',
  'archived',
  'failed',
]

type PhaseState = 'done' | 'active' | 'warn' | 'failed' | 'pending'

function parsePhaseState(task: ImportTask): PhaseState {
  const job = task.parse_job
  if (job) {
    if (job.status === 'succeeded') return 'done'
    if (job.status === 'failed') return 'failed'
    if (isJobActive(job.status)) return 'active'
  }
  if (['parsed', 'indexing', 'ready', 'published', 'archived'].includes(task.version_status)) {
    return 'done'
  }
  if (task.version_status === 'failed') return 'failed'
  if (task.version_status === 'uploaded' || task.version_status === 'parsing') return 'active'
  return 'pending'
}

function indexPhaseState(task: ImportTask): PhaseState {
  const job = task.index_job
  if (job) {
    if (job.status === 'succeeded') return 'done'
    if (job.status === 'failed') return 'failed'
    if (isJobActive(job.status)) return 'active'
  }
  if (['ready', 'published', 'archived'].includes(task.version_status)) return 'done'
  if (task.version_status === 'parsed') return 'warn'
  if (task.version_status === 'indexing') return 'active'
  return 'pending'
}

function publishPhaseState(task: ImportTask): PhaseState {
  if (task.version_status === 'published') return 'done'
  if (task.version_status === 'ready') return 'warn'
  return 'pending'
}

function phaseBadge(
  label: string,
  state: PhaseState,
  job: ImportJob | null,
  fallbackText: string,
  fallbackTone: Tone,
) {
  return (
    <div className="import-phase" data-state={state}>
      <div className="import-phase-head">
        <span className="import-phase-dot" aria-hidden="true">
          {state === 'done' ? <Check size={10} strokeWidth={2.6} /> : null}
        </span>
        <span className="import-phase-name">{label}</span>
        {job ? <JobStatusTag status={job.status} /> : <Tag tone={fallbackTone}>{fallbackText}</Tag>}
      </div>
      {job && (job.stage || job.progress_total !== null || job.status === 'running') && (
        <JobProgress job={job} />
      )}
    </div>
  )
}

export function AdminImportsPage() {
  const { client } = useAuth()
  const [params, setParams] = useSearchParams()
  const status = (params.get('status') ?? '') as VersionStatus | ''
  const q = params.get('q') ?? ''
  const page = Math.max(1, Number(params.get('page')) || 1)
  const [statusFilter, setStatusFilter] = useState(status)
  const [textFilter, setTextFilter] = useState(q)
  const [notice, setNotice] = useState('')
  const [actionError, setActionError] = useState<unknown>(null)
  const [busyVersionId, setBusyVersionId] = useState<string | null>(null)
  const [confirmPublishTask, setConfirmPublishTask] = useState<ImportTask | null>(null)
  const [confirmPublishAll, setConfirmPublishAll] = useState(false)
  const [publishingAll, setPublishingAll] = useState(false)
  const [dialogError, setDialogError] = useState<unknown>(null)

  useEffect(() => {
    setStatusFilter(status)
    setTextFilter(q)
  }, [status, q])

  const { data, error, loading, reload } = useResource(
    () =>
      client.listImportTasks({
        page,
        page_size: PAGE_SIZE,
        status: status || undefined,
        q: q || undefined,
      }),
    [client, status, q, page],
    (value) =>
      value.items.some((task) => task.has_active_job || isVersionBusy(task.version_status)),
  )

  function filter(event: FormEvent) {
    event.preventDefault()
    const next = new URLSearchParams()
    if (textFilter.trim()) next.set('q', textFilter.trim())
    if (statusFilter) next.set('status', statusFilter)
    setParams(next)
  }

  function goTo(nextPage: number) {
    const next = new URLSearchParams(params)
    next.set('page', String(nextPage))
    setParams(next)
  }

  async function retryTask(task: ImportTask) {
    setBusyVersionId(task.version_id)
    setActionError(null)
    setNotice('')
    try {
      await client.retryJob(task.latest_job_id)
      setNotice(`${task.file_name} 已重新排队。`)
      reload()
    } catch (caught) {
      setActionError(caught)
    } finally {
      setBusyVersionId(null)
    }
  }

  async function approveTask(task: ImportTask) {
    setBusyVersionId(task.version_id)
    setActionError(null)
    setNotice('')
    try {
      await client.approveVersion(task.version_id)
      setNotice(`已批准“${task.document_title}”进入向量化。`)
      reload()
    } catch (caught) {
      setActionError(caught)
    } finally {
      setBusyVersionId(null)
    }
  }

  async function publishTask(task: ImportTask, fromDialog = false) {
    setBusyVersionId(task.version_id)
    if (fromDialog) setDialogError(null)
    else setActionError(null)
    setNotice('')
    try {
      await client.publishVersion(task.version_id)
      setConfirmPublishTask(null)
      setNotice(`已发布“${task.document_title}”。`)
      reload()
    } catch (caught) {
      if (fromDialog) setDialogError(caught)
      else setActionError(caught)
    } finally {
      setBusyVersionId(null)
    }
  }

  async function publishAll() {
    setPublishingAll(true)
    setDialogError(null)
    setActionError(null)
    setNotice('')
    try {
      const result = await client.publishAllReadyVersions()
      setConfirmPublishAll(false)
      if (result.published_count === 0) {
        setNotice('当前没有可发布的待发布版本。')
      } else {
        const parts = [`已一键发布 ${result.published_count} 个版本`]
        if (result.skipped_count > 0)
          parts.push(`跳过 ${result.skipped_count} 个同制度旧待发布版本`)
        if (result.failed_count > 0) parts.push(`${result.failed_count} 个发布失败`)
        setNotice(`${parts.join('，')}。`)
      }
      reload()
    } catch (caught) {
      setDialogError(caught)
    } finally {
      setPublishingAll(false)
    }
  }

  const readyCount = data?.ready_count ?? 0

  return (
    <>
      <header className="page-heading">
        <div className="page-heading-text">
          <h1>导入任务</h1>
          <p>每个文件按一条任务展示解析、向量化与发布进度，可直接发布或一键发布全部待发布版本。</p>
        </div>
        <div className="heading-actions">
          <button
            type="button"
            className="btn btn-ink"
            disabled={readyCount === 0 || publishingAll}
            onClick={() => {
              setDialogError(null)
              setConfirmPublishAll(true)
            }}
          >
            <CheckCheck size={15} aria-hidden="true" />
            一键全部发布{readyCount > 0 ? `（${readyCount}）` : ''}
          </button>
          <Link className="btn btn-primary" to="/admin/imports/new">
            <Plus size={15} aria-hidden="true" />
            导入文档
          </Link>
        </div>
      </header>

      <form className="admin-filter-form" onSubmit={filter} aria-label="任务筛选">
        <fieldset className="admin-filters jobs-filters">
          <div>
            <label htmlFor="job-q">文件 / 制度</label>
            <div className="input-wrap">
              <Search size={15} aria-hidden="true" />
              <input
                id="job-q"
                type="search"
                value={textFilter}
                maxLength={255}
                placeholder="搜索文件名或制度标题…"
                onChange={(event) => setTextFilter(event.target.value)}
              />
            </div>
          </div>
          <div>
            <label htmlFor="job-status">处理状态</label>
            <Select
              id="job-status"
              value={statusFilter}
              options={[
                { value: '', label: '全部状态' },
                ...VERSION_STATUS_OPTIONS.map((value) => ({
                  value,
                  label: VERSION_STATUS_LABELS[value],
                })),
              ]}
              onChange={(next) => setStatusFilter(next as VersionStatus | '')}
            />
          </div>
          <div className="admin-filter-actions">
            <button className="btn btn-ink" type="submit">
              查询
            </button>
            <button
              type="button"
              className="text-button text-button-muted"
              onClick={() => {
                setTextFilter('')
                setStatusFilter('')
                setParams({})
              }}
            >
              重置
            </button>
          </div>
        </fieldset>
      </form>

      {notice && <Notice kind="success">{notice}</Notice>}
      {Boolean(actionError) && (
        <Notice kind="error" error={actionError}>
          {errorMessage(actionError)}
        </Notice>
      )}

      <section className="admin-list" aria-labelledby="job-list-heading">
        <div className="admin-section-heading">
          <h2 id="job-list-heading">
            <ListChecks size={17} aria-hidden="true" />
            任务列表
          </h2>
          <button type="button" className="text-button" onClick={reload}>
            <RotateCw size={13} aria-hidden="true" />
            刷新列表
          </button>
        </div>
        {loading && !data && <LoadingState>正在加载任务…</LoadingState>}
        {Boolean(error) && !data && <LoadFailure error={error} onRetry={reload} />}
        {data && (
          <>
            <div className="import-list-heading" aria-hidden="true">
              <span>序号</span>
              <span>文件 / 制度</span>
              <span>解析 → 向量化 → 发布</span>
              <span>操作</span>
            </div>
            <ol className="import-list" role="list" aria-label="导入任务列表">
              {data.items.map((task, index) => {
                const rowNumber = (data.page - 1) * data.page_size + index + 1
                const busy = busyVersionId === task.version_id
                const pState = parsePhaseState(task)
                const iState = indexPhaseState(task)
                const pubState = publishPhaseState(task)
                const indexFallback =
                  task.version_status === 'parsed'
                    ? { text: '待批准', tone: 'warn' as Tone }
                    : ['ready', 'published', 'archived'].includes(task.version_status)
                      ? { text: '已完成', tone: 'good' as Tone }
                      : { text: '等待解析', tone: 'neutral' as Tone }
                const publishFallback =
                  task.version_status === 'published'
                    ? { text: '已发布', tone: 'good' as Tone }
                    : task.version_status === 'ready'
                      ? { text: '待发布', tone: 'warn' as Tone }
                      : task.version_status === 'archived'
                        ? { text: '已归档', tone: 'neutral' as Tone }
                        : { text: '未发布', tone: 'neutral' as Tone }
                const errorText =
                  (task.index_job?.status === 'failed' && task.index_job.error_message) ||
                  (task.parse_job?.status === 'failed' && task.parse_job.error_message) ||
                  ''

                return (
                  <li key={task.version_id} className="import-row">
                    <span className="import-row-index" aria-hidden="true">
                      {String(rowNumber).padStart(2, '0')}
                    </span>
                    <div className="import-file">
                      <strong>{task.file_name}</strong>
                      <small>{task.document_title}</small>
                      <div className="import-file-meta">
                        <VersionStatusTag status={task.version_status} />
                        <time dateTime={task.updated_at}>{formatDateTime(task.updated_at)}</time>
                      </div>
                    </div>
                    <div className="import-task-progress">
                      <div className="import-phase-track">
                        {phaseBadge(
                          '解析',
                          pState,
                          task.parse_job,
                          pState === 'done' ? '已完成' : '排队中',
                          pState === 'done' ? 'good' : 'neutral',
                        )}
                        {phaseBadge(
                          '向量化',
                          iState,
                          task.index_job,
                          indexFallback.text,
                          indexFallback.tone,
                        )}
                        <div className="import-phase" data-state={pubState}>
                          <div className="import-phase-head">
                            <span className="import-phase-dot" aria-hidden="true">
                              {pubState === 'done' ? <Check size={10} strokeWidth={2.6} /> : null}
                            </span>
                            <span className="import-phase-name">发布</span>
                            <Tag tone={publishFallback.tone}>{publishFallback.text}</Tag>
                          </div>
                          {task.published_at && task.version_status === 'published' && (
                            <small className="import-phase-note">
                              {formatDateTime(task.published_at)}
                            </small>
                          )}
                        </div>
                      </div>
                      {task.pipeline_jobs.length > 0 && (
                        <div className="import-pipeline-notes">
                          {task.pipeline_jobs.map((pj) => (
                            <span key={pj.id} className="import-pipeline-chip">
                              方案 {pj.ingest ?? '附加'}：<JobStatusTag status={pj.status} />
                            </span>
                          ))}
                        </div>
                      )}
                      {errorText && <span className="job-error">{errorText}</span>}
                    </div>
                    <div className="import-row-actions">
                      {task.can_publish && (
                        <button
                          type="button"
                          className="btn btn-primary btn-sm"
                          disabled={busy}
                          onClick={() => {
                            if (task.replaces_published) {
                              setDialogError(null)
                              setConfirmPublishTask(task)
                            } else {
                              void publishTask(task)
                            }
                          }}
                        >
                          {busy && <LoaderCircle size={13} className="spinner" />}
                          发布
                        </button>
                      )}
                      {task.can_approve && task.version_status === 'parsed' && (
                        <button
                          type="button"
                          className="btn btn-sm btn-ink"
                          disabled={busy}
                          onClick={() => void approveTask(task)}
                        >
                          {busy && <LoaderCircle size={13} className="spinner" />}
                          批准向量化
                        </button>
                      )}
                      {task.can_retry && (
                        <button
                          type="button"
                          className="btn btn-sm"
                          disabled={busy}
                          onClick={() => void retryTask(task)}
                        >
                          {busy && <LoaderCircle size={13} className="spinner" />}
                          重试
                        </button>
                      )}
                      <Link className="text-button" to={`/admin/imports/${task.latest_job_id}`}>
                        查看校验
                      </Link>
                    </div>
                  </li>
                )
              })}
            </ol>
            {!data.items.length && <div className="admin-state">没有符合条件的导入任务。</div>}
            <Pagination
              total={data.total}
              page={data.page}
              pageSize={data.page_size}
              unit="个文件"
              onPage={goTo}
            />
          </>
        )}
      </section>

      {confirmPublishTask && (
        <ConfirmDialog
          title="确认发布并替换当前版本？"
          target={`${confirmPublishTask.document_title}（${confirmPublishTask.file_name}）`}
          impact="该制度已有已发布版本。发布后，新版本将进入检索，原已发布版本会自动归档。"
          confirmLabel={busyVersionId === confirmPublishTask.version_id ? '正在发布…' : '确认发布'}
          busy={busyVersionId === confirmPublishTask.version_id}
          error={dialogError}
          onClose={() => setConfirmPublishTask(null)}
          onConfirm={() => void publishTask(confirmPublishTask, true)}
        />
      )}

      {confirmPublishAll && (
        <ConfirmDialog
          title="确认一键发布全部待发布版本？"
          target={`共 ${readyCount} 个待发布制度`}
          impact="将把当前全部处于“待发布”且无进行中任务的版本发布上线。若同一制度存在多个待发布版本，仅发布最新一个；已有已发布版本的制度会自动归档旧版本。"
          confirmLabel={publishingAll ? '正在发布…' : '确认全部发布'}
          busy={publishingAll}
          error={dialogError}
          onClose={() => setConfirmPublishAll(false)}
          onConfirm={() => void publishAll()}
        />
      )}
    </>
  )
}
