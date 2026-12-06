import { useEffect, useState } from 'react'
import { ArrowLeft, Layers, Pencil, Plus, RotateCw, Trash2 } from 'lucide-react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { useAuth } from '../auth/AuthProvider'
import { EditDocumentDialog } from '../components/IngestionForms'
import {
  ConfirmDialog,
  JobProgress,
  JobStatusTag,
  LoadFailure,
  LoadingState,
  ValidityTag,
  VersionStatusTag,
} from '../components/IngestionUi'
import { Notice } from '../components/Notice'
import { VersionActions } from '../components/VersionActions'
import { VersionPipelines } from '../components/VersionPipelines'
import { errorMessage } from '../lib/api'
import { formatDateTime } from '../lib/dates'
import {
  PARSE_STATUS_LABELS,
  deleteDocumentImpact,
  formatBytes,
  isJobActive,
  isVersionBusy,
  versionName,
} from '../lib/ingestion'
import { useResource } from '../lib/useResource'

export function AdminDocumentVersionsPage() {
  const { client } = useAuth()
  const navigate = useNavigate()
  const { documentId = '' } = useParams()
  const [notice, setNotice] = useState('')
  const [actionError, setActionError] = useState<unknown>(null)
  const [editing, setEditing] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const [deleteBusy, setDeleteBusy] = useState(false)
  const [deleteError, setDeleteError] = useState<unknown>(null)
  const { data, error, loading, reload } = useResource(
    async () => {
      const [document, versions] = await Promise.all([
        client.getDocument(documentId),
        client.listVersions(documentId),
      ])
      return { document, versions }
    },
    [client, documentId],
    (value) =>
      value.versions.some(
        (version) =>
          isVersionBusy(version.status) ||
          (version.latest_job && isJobActive(version.latest_job.status)),
      ),
  )
  useEffect(() => {
    setNotice('')
    setActionError(null)
    setDeleting(false)
    setDeleteError(null)
  }, [documentId])

  function changed(message: string) {
    setNotice(message)
    setActionError(null)
    reload()
  }

  async function confirmDeleteDocument() {
    if (!data || deleteBusy) return
    setDeleteBusy(true)
    setDeleteError(null)
    try {
      await client.deleteDocument(data.document.id)
      navigate('/library?view=manage', { replace: true })
    } catch (caught) {
      setDeleteError(caught)
    } finally {
      setDeleteBusy(false)
    }
  }

  const hasBusyVersion = Boolean(
    data?.versions.some(
      (version) =>
        isVersionBusy(version.status) ||
        (version.latest_job && isJobActive(version.latest_job.status)),
    ),
  )

  return (
    <>
      <Link className="back-link" to="/library?view=manage">
        <ArrowLeft size={14} aria-hidden="true" />
        返回制度库
      </Link>
      {loading && <LoadingState>正在加载版本…</LoadingState>}
      {Boolean(error) && !data && <LoadFailure error={error} onRetry={reload} />}
      {data && (
        <>
          <header className="page-heading">
            <div className="page-heading-text">
              <h1>{data.document.title}</h1>
              <p>{data.document.issuer || '未填写发文机构'}</p>
              {data.document.tags && data.document.tags.length > 0 && (
                <div className="lib-admin-tags">
                  {data.document.tags.map((tag) => (
                    <span key={tag} className="lib-tag-pill">
                      #{tag}
                    </span>
                  ))}
                </div>
              )}
            </div>
            <div className="heading-actions">
              <button
                type="button"
                className="text-button danger-link"
                disabled={hasBusyVersion}
                title={hasBusyVersion ? '存在进行中的处理任务，请等待任务结束后再删除' : undefined}
                onClick={() => {
                  setDeleteError(null)
                  setDeleting(true)
                }}
              >
                <Trash2 size={14} aria-hidden="true" />
                删除制度
              </button>
              <button type="button" className="btn" onClick={() => setEditing(true)}>
                <Pencil size={14} aria-hidden="true" />
                修改信息
              </button>
              <Link
                className="btn btn-primary"
                to={`/admin/imports/new?document_id=${data.document.id}`}
              >
                <Plus size={15} aria-hidden="true" />
                上传新版本
              </Link>
            </div>
          </header>

          {notice && <Notice kind="success">{notice}</Notice>}
          {Boolean(actionError) && (
            <Notice kind="error" error={actionError}>
              {errorMessage(actionError)}
            </Notice>
          )}

          <section className="admin-list" aria-labelledby="version-list-heading">
            <div className="admin-section-heading">
              <h2 id="version-list-heading">
                <Layers size={17} aria-hidden="true" />
                版本（{data.versions.length}）
              </h2>
              <button type="button" className="text-button" onClick={reload}>
                <RotateCw size={13} aria-hidden="true" />
                刷新
              </button>
            </div>
            <ol className="version-list" role="list">
              {data.versions.map((version, index) => (
                <li key={version.id} className="version-card">
                  <div className="version-card-head">
                    <div>
                      <h3>
                        <span className="version-index" aria-hidden="true">
                          {String(index + 1).padStart(2, '0')}
                        </span>
                        {versionName(version)}
                      </h3>
                      <small>
                        {version.file_name} · {formatBytes(version.size_bytes)}
                      </small>
                    </div>
                    <div className="version-tags">
                      <VersionStatusTag status={version.status} />
                      <ValidityTag status={version.validity_status} />
                    </div>
                  </div>
                  <dl className="version-facts">
                    <div>
                      <dt>文号</dt>
                      <dd>{version.document_number || '未填写'}</dd>
                    </div>
                    <div>
                      <dt>解析结果</dt>
                      <dd>
                        {version.parse_status
                          ? `${PARSE_STATUS_LABELS[version.parse_status] ?? version.parse_status} · ${version.chunk_count} 个切片`
                          : '尚未完成'}
                      </dd>
                    </div>
                    <div>
                      <dt>上传时间</dt>
                      <dd>{formatDateTime(version.created_at)}</dd>
                    </div>
                    <div>
                      <dt>发布时间</dt>
                      <dd>{formatDateTime(version.published_at)}</dd>
                    </div>
                  </dl>
                  {version.latest_job && (
                    <div className="version-job">
                      <JobStatusTag status={version.latest_job.status} />
                      <JobProgress job={version.latest_job} />
                      {version.latest_job.error_message && (
                        <span className="job-error">{version.latest_job.error_message}</span>
                      )}
                    </div>
                  )}
                  <VersionPipelines
                    version={version}
                    onChanged={changed}
                    onError={setActionError}
                  />
                  <div className="version-card-foot">
                    {version.latest_job && (
                      <Link className="text-button" to={`/admin/imports/${version.latest_job.id}`}>
                        解析校验
                      </Link>
                    )}
                    <VersionActions
                      version={version}
                      replaces={data.document.published_version}
                      onChanged={changed}
                      onError={setActionError}
                      onDeleted={() => changed('版本已删除。')}
                    />
                  </div>
                </li>
              ))}
            </ol>
            {!data.versions.length && <div className="admin-state">这份制度还没有版本。</div>}
          </section>

          {editing && (
            <EditDocumentDialog
              document={data.document}
              title="修改制度信息"
              onClose={() => setEditing(false)}
              onSaved={() => {
                setEditing(false)
                changed('制度信息已更新。')
              }}
            />
          )}
          {deleting && (
            <ConfirmDialog
              danger
              title="确认删除整份制度？"
              target={data.document.title}
              impact={deleteDocumentImpact({
                hasPublished: Boolean(data.document.published_version),
                versionCount: data.versions.length,
              })}
              confirmLabel={deleteBusy ? '正在删除…' : '确认删除'}
              busy={deleteBusy}
              error={deleteError}
              onConfirm={() => void confirmDeleteDocument()}
              onClose={() => setDeleting(false)}
            />
          )}
        </>
      )}
    </>
  )
}
