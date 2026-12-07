import { useEffect, useRef, useState, type FormEvent } from 'react'
import {
  AlertTriangle,
  ArrowLeft,
  Check,
  Download,
  ExternalLink,
  LoaderCircle,
  Pencil,
} from 'lucide-react'
import Markdown from 'react-markdown'
import { Link, useNavigate, useParams } from 'react-router-dom'
import remarkGfm from 'remark-gfm'
import { useAuth } from '../auth/AuthProvider'
import { MetadataFields } from '../components/IngestionForms'
import { Dialog } from '../components/Dialog'
import {
  JobProgress,
  JobStatusTag,
  LoadFailure,
  LoadingState,
  Pagination,
  Tag,
  ValidityTag,
  VersionStatusTag,
} from '../components/IngestionUi'
import { Notice } from '../components/Notice'
import { VersionActions } from '../components/VersionActions'
import { errorMessage } from '../lib/api'
import { formatDate, formatDateTime } from '../lib/dates'
import {
  CHUNKER_OPTIONS,
  JOB_KIND_LABELS,
  PARSE_STATUS_LABELS,
  articlePath,
  canEditChunks,
  decodeTextBuffer,
  formatBytes,
  isJobActive,
  isVersionBusy,
  metadataForm,
  metadataPatch,
  pageLabel,
  pipelineSteps,
  previewKind,
  validateMetadata,
} from '../lib/ingestion'
import type { ChunkUpdate, DocumentChunk, DocumentVersion } from '../lib/types'
import { useResource } from '../lib/useResource'

const CHUNK_PAGE_SIZE = 20

function Pipeline({ version }: { version: DocumentVersion }) {
  return (
    <ol className="pipeline" aria-label="处理流程">
      {pipelineSteps(version).map((step, index) => (
        <li key={step.label} data-state={step.state}>
          <span className="pipeline-dot" aria-hidden="true">
            {step.state === 'done' ? <Check size={12} strokeWidth={2.4} /> : index + 1}
          </span>
          <span>{step.label}</span>
          {step.state === 'failed' && <span className="tag tag-bad">失败</span>}
        </li>
      ))}
    </ol>
  )
}

function SourcePreview({ version, page }: { version: DocumentVersion; page: number | null }) {
  const { client } = useAuth()
  const kind = previewKind(version)
  const [url, setUrl] = useState<string | null>(null)
  const [text, setText] = useState<string | null>(null)
  const [markdownMode, setMarkdownMode] = useState<'rendered' | 'raw'>('rendered')
  const [error, setError] = useState<unknown>(null)
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    setMarkdownMode('rendered')
  }, [version.id])

  useEffect(() => {
    if (!kind) return
    let active = true
    let created: string | null = null
    setUrl(null)
    setText(null)
    setError(null)
    client
      .fetchVersionFile(version.id, kind === 'pdf' ? 'pdf' : 'original')
      .then(async (blob) => {
        if (!active) return
        if (kind === 'text' || kind === 'markdown') {
          const decoded = decodeTextBuffer(await blob.arrayBuffer())
          if (active) setText(decoded)
          return
        }
        created = URL.createObjectURL(blob)
        setUrl(created)
      })
      .catch((caught) => {
        if (active) setError(caught)
      })
    return () => {
      active = false
      if (created) URL.revokeObjectURL(created)
    }
  }, [client, version.id, version.has_pdf, kind, attempt])

  if (!kind) {
    const canConvert = ['docx', 'tif', 'tiff'].includes(version.file_type)
    return (
      <div className="admin-state source-empty">
        {canConvert
          ? '当前版本暂未生成预览 PDF，可以重新解析生成预览，或下载原件对照。'
          : `${version.file_type.toUpperCase()} 格式暂不支持在页面中预览，可以下载原件对照。`}
      </div>
    )
  }
  if (error) return <LoadFailure error={error} onRetry={() => setAttempt((value) => value + 1)} />
  if (kind === 'text' || kind === 'markdown') {
    if (text === null) return <LoadingState>正在读取原文…</LoadingState>
    if (kind === 'text') {
      return (
        <div className="source-doc-scroll" aria-label={`原文预览：${version.file_name}`}>
          <pre className="source-text">{text}</pre>
        </div>
      )
    }
    return (
      <>
        <div className="source-mode-bar" role="tablist" aria-label="Markdown 视图切换">
          <button
            type="button"
            role="tab"
            aria-selected={markdownMode === 'rendered'}
            className="source-mode-btn"
            data-active={markdownMode === 'rendered' || undefined}
            onClick={() => setMarkdownMode('rendered')}
          >
            排版预览
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={markdownMode === 'raw'}
            className="source-mode-btn"
            data-active={markdownMode === 'raw' || undefined}
            onClick={() => setMarkdownMode('raw')}
          >
            原始源码
          </button>
        </div>
        <div className="source-doc-scroll" aria-label={`原文预览：${version.file_name}`}>
          {markdownMode === 'raw' ? (
            <pre className="source-text">{text}</pre>
          ) : (
            <article className="source-markdown">
              <Markdown remarkPlugins={[remarkGfm]}>{text}</Markdown>
            </article>
          )}
        </div>
      </>
    )
  }
  if (!url) return <LoadingState>正在读取原文…</LoadingState>
  return kind === 'pdf' ? (
    <>
      <iframe
        key={page ?? 0}
        className="source-frame"
        title={`原文预览：${version.file_name}`}
        src={page ? `${url}#page=${page}` : url}
      />
      <a className="text-button source-open" href={url} target="_blank" rel="noreferrer">
        <ExternalLink size={12} aria-hidden="true" />
        在新标签页打开 PDF
      </a>
    </>
  ) : (
    <img className="source-image" src={url} alt={`原文预览：${version.file_name}`} />
  )
}

function ChunkEditor({
  version,
  chunk,
  onCancel,
  onSaved,
}: {
  version: DocumentVersion
  chunk: DocumentChunk
  onCancel: () => void
  onSaved: (revertedFromReady: boolean) => void
}) {
  const { client } = useAuth()
  const [chapter, setChapter] = useState(chunk.chapter)
  const [section, setSection] = useState(chunk.section)
  const [article, setArticle] = useState(chunk.article)
  const [heading, setHeading] = useState(chunk.heading)
  const [content, setContent] = useState(chunk.content)
  const [busy, setBusy] = useState(false)
  const [problem, setProblem] = useState('')
  const [error, setError] = useState<unknown>(null)

  async function save(event: FormEvent) {
    event.preventDefault()
    const trimmedContent = content.trim()
    if (!trimmedContent) {
      setProblem('切片正文不能为空。')
      return
    }
    setProblem('')
    const patch: ChunkUpdate = {}
    if (chapter.trim() !== chunk.chapter) patch.chapter = chapter.trim()
    if (section.trim() !== chunk.section) patch.section = section.trim()
    if (article.trim() !== chunk.article) patch.article = article.trim()
    if (heading.trim() !== chunk.heading) patch.heading = heading.trim()
    if (trimmedContent !== chunk.content) patch.content = trimmedContent
    if (!Object.keys(patch).length) {
      onCancel()
      return
    }
    setBusy(true)
    setError(null)
    try {
      await client.updateChunk(version.id, chunk.id, patch)
      onSaved(version.status === 'ready')
    } catch (caught) {
      setError(caught)
    } finally {
      setBusy(false)
    }
  }

  const rows = Math.min(14, Math.max(4, Math.ceil(content.length / 40) + 1))
  return (
    <form className="chunk-editor" onSubmit={(event) => void save(event)} noValidate>
      <div className="chunk-editor-grid">
        <label>
          <span>章</span>
          <input
            type="text"
            value={chapter}
            disabled={busy}
            placeholder="例如：第一章 总则"
            onChange={(event) => setChapter(event.target.value)}
          />
        </label>
        <label>
          <span>节</span>
          <input
            type="text"
            value={section}
            disabled={busy}
            placeholder="可选"
            onChange={(event) => setSection(event.target.value)}
          />
        </label>
        <label>
          <span>条号</span>
          <input
            type="text"
            value={article}
            disabled={busy}
            placeholder="例如：第一条"
            onChange={(event) => setArticle(event.target.value)}
          />
        </label>
        <label>
          <span>标题</span>
          <input
            type="text"
            value={heading}
            disabled={busy}
            placeholder="可选"
            onChange={(event) => setHeading(event.target.value)}
          />
        </label>
      </div>
      <label className="chunk-editor-body">
        <span>切片正文</span>
        <textarea
          rows={rows}
          value={content}
          disabled={busy}
          onChange={(event) => setContent(event.target.value)}
        />
      </label>
      {version.status === 'ready' && (
        <p className="chunk-editor-hint">
          当前版本已完成向量化，保存修改后将回退为「待批准」，全部修订完成后请重新批准向量化。
        </p>
      )}
      {problem && <Notice kind="error">{problem}</Notice>}
      {Boolean(error) && (
        <Notice kind="error" error={error}>
          {errorMessage(error)}
        </Notice>
      )}
      <div className="chunk-editor-actions">
        <button type="button" className="btn btn-sm" disabled={busy} onClick={onCancel}>
          取消
        </button>
        <button type="submit" className="btn btn-sm btn-primary" disabled={busy}>
          {busy && <LoaderCircle size={13} className="spinner" />}
          保存切片
        </button>
      </div>
    </form>
  )
}

function EditMetadata({
  version,
  onClose,
  onSaved,
}: {
  version: DocumentVersion
  onClose: () => void
  onSaved: () => void
}) {
  const { client } = useAuth()
  const [form, setForm] = useState(() => metadataForm(version))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [problem, setProblem] = useState('')

  async function save(event: FormEvent) {
    event.preventDefault()
    const invalid = validateMetadata(form)
    setProblem(invalid ?? '')
    if (invalid) return
    const patch = metadataPatch(version, form)
    if (!Object.keys(patch).length) {
      onClose()
      return
    }
    setBusy(true)
    setError(null)
    try {
      await client.updateVersion(version.id, patch)
      onSaved()
    } catch (caught) {
      setError(caught)
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog title="修改登记信息" busy={busy} wide onClose={onClose}>
      <form onSubmit={(event) => void save(event)} noValidate>
        <MetadataFields idPrefix="edit" value={form} onChange={setForm} />
        {problem && (
          <div className="admin-inline-notice">
            <Notice kind="error">{problem}</Notice>
          </div>
        )}
        {Boolean(error) && (
          <div className="admin-inline-notice">
            <Notice kind="error" error={error}>
              {errorMessage(error)}
            </Notice>
          </div>
        )}
        <div className="profile-actions">
          <button type="button" className="btn" disabled={busy} onClick={onClose}>
            取消
          </button>
          <button className="btn btn-primary" type="submit" disabled={busy}>
            {busy && <LoaderCircle size={14} className="spinner" />}
            保存
          </button>
        </div>
      </form>
    </Dialog>
  )
}

export function AdminImportDetailPage() {
  const { client } = useAuth()
  const navigate = useNavigate()
  const { jobId = '' } = useParams()
  const [notice, setNotice] = useState('')
  const [actionError, setActionError] = useState<unknown>(null)
  const [editing, setEditing] = useState(false)
  const [editingChunkId, setEditingChunkId] = useState<number | null>(null)
  const [chunkPage, setChunkPage] = useState(1)
  const [sourcePage, setSourcePage] = useState<number | null>(null)
  const [downloading, setDownloading] = useState(false)
  const sourcePane = useRef<HTMLElement>(null)

  const { data, error, loading, reload } = useResource(
    async () => {
      const job = await client.getJob(jobId)
      const [version, document] = await Promise.all([
        client.getVersion(job.version_id),
        client.getDocument(job.document_id),
      ])
      return { job, version, document }
    },
    [client, jobId],
    // 解析成功后会自动转入向量化，因此按版本状态而不是这一个任务决定是否继续刷新。
    (value) =>
      isVersionBusy(value.version.status) ||
      isJobActive((value.version.latest_job ?? value.job).status),
  )
  const version = data?.version
  const chunks = useResource(
    () =>
      version
        ? client.listChunks(version.id, { page: chunkPage, page_size: CHUNK_PAGE_SIZE })
        : Promise.resolve(null),
    [client, version?.id, version?.status, version?.chunk_count, chunkPage],
  )
  useEffect(() => {
    setChunkPage(1)
    setSourcePage(null)
    setEditingChunkId(null)
    setNotice('')
    setActionError(null)
  }, [jobId])

  function changed(message: string) {
    setNotice(message)
    setActionError(null)
    reload()
  }

  async function downloadOriginal(target: DocumentVersion) {
    setDownloading(true)
    setActionError(null)
    try {
      const blob = await client.fetchVersionFile(target.id, 'original')
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = target.file_name
      link.click()
      setTimeout(() => URL.revokeObjectURL(url), 1000)
    } catch (caught) {
      setActionError(caught)
    } finally {
      setDownloading(false)
    }
  }

  if (loading) return <LoadingState>正在加载任务…</LoadingState>
  if (!data || !version)
    return (
      <>
        <Link className="back-link" to="/admin/imports">
          <ArrowLeft size={14} aria-hidden="true" />
          返回导入任务
        </Link>
        <LoadFailure error={error} onRetry={reload} />
      </>
    )

  const job = version.latest_job ?? data.job
  const mismatch =
    version.expected_articles !== null &&
    version.parse_status !== null &&
    version.expected_articles !== version.chunk_count
  const warnings = version.parse_warnings ?? []
  const stats = version.parse_stats ?? {}
  const chunker = String(stats.chunker ?? version.parse_options.chunker ?? '')
  const usedOcr = Number(stats.ocr_targets ?? 0) > 0
  return (
    <>
      <Link className="back-link" to="/admin/imports">
        <ArrowLeft size={14} aria-hidden="true" />
        返回导入任务
      </Link>
      <header className="page-heading">
        <div className="page-heading-text">
          <h1>{data.document.title}</h1>
          <p>
            {version.file_name} · {formatBytes(version.size_bytes)}
          </p>
        </div>
        <div className="heading-actions">
          <VersionStatusTag status={version.status} />
          <ValidityTag status={version.validity_status} />
          <Link className="btn btn-sm" to={`/admin/documents/${version.document_id}/versions`}>
            版本管理
          </Link>
        </div>
      </header>

      <Pipeline version={version} />

      {notice && <Notice kind="success">{notice}</Notice>}
      {Boolean(actionError) && (
        <Notice kind="error" error={actionError}>
          {errorMessage(actionError)}
        </Notice>
      )}

      <section className="review-panel" aria-label="当前任务">
        <div className="review-job">
          <JobStatusTag status={job.status} />
          <strong>{JOB_KIND_LABELS[job.kind]}任务</strong>
          <JobProgress job={job} />
          <small>
            尝试 {job.attempts} / {job.max_attempts} · 更新于 {formatDateTime(job.updated_at)}
          </small>
        </div>
        <VersionActions
          version={version}
          replaces={data.document.published_version}
          onChanged={changed}
          onError={setActionError}
          onDeleted={() => navigate(`/admin/documents/${version.document_id}/versions`)}
        />
      </section>
      {job.status === 'failed' && (
        <Notice kind="error">
          失败原因：{job.error_message || '未知错误'}
          {job.error_code && <code className="job-code">{job.error_code}</code>}
        </Notice>
      )}
      {version.parse_status === 'needs_ocr' && (
        <div className="review-warning">
          <AlertTriangle size={15} aria-hidden="true" />
          有图片内容没有识别，默认不会自动批准。建议换一种 OCR 方式重新解析。
        </div>
      )}
      {mismatch && (
        <div className="review-warning">
          <AlertTriangle size={15} aria-hidden="true" />
          登记应有 {version.expected_articles} 条，实际切出 {version.chunk_count}
          个切片。切片可能包含标题或被拆分的长条文，请对照原文核对。
        </div>
      )}
      {warnings.map((warning) => (
        <div className="review-warning" key={warning}>
          <AlertTriangle size={15} aria-hidden="true" />
          {warning}
        </div>
      ))}

      <section className="review-card">
        <div className="admin-section-heading">
          <h2>解析与登记信息</h2>
          <button type="button" className="text-button" onClick={() => setEditing(true)}>
            <Pencil size={13} aria-hidden="true" />
            修改登记信息
          </button>
        </div>
        <dl className="review-facts">
          <div>
            <dt>解析结果</dt>
            <dd>
              {version.parse_status
                ? (PARSE_STATUS_LABELS[version.parse_status] ?? version.parse_status)
                : '尚未完成'}
            </dd>
          </div>
          <div>
            <dt>页数 / 切片</dt>
            <dd>
              {version.page_count ?? '无分页'} / {version.chunk_count}
            </dd>
          </div>
          <div>
            <dt>切片方式</dt>
            <dd>
              {CHUNKER_OPTIONS.find((option) => option.value === chunker)?.label ||
                chunker ||
                '未知'}
            </dd>
          </div>
          <div>
            <dt>OCR</dt>
            <dd>{usedOcr ? String(stats.ocr_provider ?? '已使用') : '未使用'}</dd>
          </div>
          <div>
            <dt>向量模型</dt>
            <dd>{version.index_model ?? '尚未向量化'}</dd>
          </div>
          <div>
            <dt>文号</dt>
            <dd>{version.document_number || '未填写'}</dd>
          </div>
          <div>
            <dt>版本说明</dt>
            <dd>{version.version_note || '未填写'}</dd>
          </div>
          <div>
            <dt>发布 / 生效日期</dt>
            <dd>
              {formatDate(version.published_date)} / {formatDate(version.effective_date)}
            </dd>
          </div>
        </dl>
      </section>

      <div className="review-columns">
        <section aria-labelledby="chunk-heading">
          <div className="admin-section-heading">
            <h2 id="chunk-heading">切片（{version.chunk_count}）</h2>
          </div>
          {chunks.loading && <LoadingState>正在加载切片…</LoadingState>}
          {Boolean(chunks.error) && <LoadFailure error={chunks.error} onRetry={chunks.reload} />}
          {chunks.data && (
            <>
              <ol className="chunk-list">
                {chunks.data.items.map((chunk) => {
                  const isEditingChunk = editingChunkId === chunk.id
                  const editable = canEditChunks(version)
                  return (
                    <li
                      key={chunk.id}
                      className="chunk-card"
                      data-editing={isEditingChunk || undefined}
                    >
                      <div className="chunk-head">
                        <strong>{articlePath(chunk)}</strong>
                        <div className="chunk-head-actions">
                          {chunk.page_start !== null ? (
                            <button
                              type="button"
                              className="text-button"
                              aria-label={`在原文中查看${pageLabel(chunk.page_start, chunk.page_end)}`}
                              onClick={() => {
                                setSourcePage(chunk.page_start)
                                // 窄屏时原文在切片下方；双栏时原文已吸顶，nearest 不会滚动。
                                sourcePane.current?.scrollIntoView({ block: 'nearest' })
                              }}
                            >
                              {pageLabel(chunk.page_start, chunk.page_end)}
                            </button>
                          ) : (
                            <small>{pageLabel(null, null)}</small>
                          )}
                          {editable && !isEditingChunk && (
                            <button
                              type="button"
                              className="text-button"
                              onClick={() => {
                                setEditingChunkId(chunk.id)
                                if (chunk.page_start !== null) setSourcePage(chunk.page_start)
                              }}
                            >
                              <Pencil size={12} aria-hidden="true" />
                              编辑
                            </button>
                          )}
                        </div>
                      </div>
                      {isEditingChunk ? (
                        <ChunkEditor
                          version={version}
                          chunk={chunk}
                          onCancel={() => setEditingChunkId(null)}
                          onSaved={(revertedFromReady) => {
                            setEditingChunkId(null)
                            chunks.reload()
                            changed(
                              revertedFromReady
                                ? '切片已保存，版本已回退为待批准，请修订完成后重新批准向量化。'
                                : '切片已保存。',
                            )
                          }}
                        />
                      ) : (
                        <p>{chunk.content}</p>
                      )}
                      <div className="chunk-tags">
                        {chunk.part_count > 1 && (
                          <Tag tone="neutral">
                            拆分 {chunk.part} / {chunk.part_count}
                          </Tag>
                        )}
                        {chunk.sources.includes('ocr') && <Tag tone="warn">OCR 识别，请核对</Tag>}
                      </div>
                    </li>
                  )
                })}
              </ol>
              {!chunks.data.items.length && (
                <div className="admin-state">
                  {isVersionBusy(version.status) ? '解析完成后显示切片。' : '没有切片。'}
                </div>
              )}
              {chunks.data.total > CHUNK_PAGE_SIZE && (
                <Pagination
                  total={chunks.data.total}
                  page={chunks.data.page}
                  pageSize={chunks.data.page_size}
                  unit="个切片"
                  onPage={setChunkPage}
                />
              )}
            </>
          )}
        </section>
        <section ref={sourcePane} className="source-pane" aria-labelledby="source-heading">
          <div className="admin-section-heading">
            <h2 id="source-heading">原文对照</h2>
            <button
              type="button"
              className="text-button"
              disabled={downloading}
              onClick={() => void downloadOriginal(version)}
            >
              <Download size={13} aria-hidden="true" />
              下载原件
            </button>
          </div>
          <SourcePreview version={version} page={sourcePage} />
        </section>
      </div>

      {editing && (
        <EditMetadata
          version={version}
          onClose={() => setEditing(false)}
          onSaved={() => {
            setEditing(false)
            changed('登记信息已更新。')
          }}
        />
      )}
    </>
  )
}
