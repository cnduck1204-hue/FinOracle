import { useEffect, useState, type FormEvent } from 'react'
import { CheckCheck, LoaderCircle, Network, Plus, RotateCw, Search } from 'lucide-react'
import { Link, useSearchParams } from 'react-router-dom'
import { useAuth } from '../auth/AuthProvider'
import { Dialog } from '../components/Dialog'
import { RelationGlyph } from '../components/GraphExplorer'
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
import {
  METHOD_LABELS,
  RELATION_LABELS,
  RELATION_TYPES,
  REVIEW_LABELS,
  type AdminRelation,
  type GraphEdge,
  type RelationReviewInput,
  type RelationType,
  type ReviewStatus,
} from '../lib/graph'
import type { Tone } from '../lib/ingestion'
import { useResource } from '../lib/useResource'

const PAGE_SIZE = 20
// 与后端 ATTENTION_CONFIDENCE 一致：低于它的自动关系建议优先复核
const ATTENTION_BELOW = 70
const REVIEW_TONES: Record<ReviewStatus, Tone> = {
  auto: 'active',
  confirmed: 'good',
  rejected: 'bad',
}

type Quick = '' | 'auto' | 'attention' | 'unresolved' | 'confirmed' | 'rejected'

interface PickedDocument {
  id: string
  title: string
}

/** 搜索并选择一部制度；提交搜索后列出结果，避免每敲一个字就请求一次。 */
function DocumentPicker({
  id,
  label,
  value,
  onChange,
  publishedOnly,
}: {
  id: string
  label: string
  value: PickedDocument | null
  onChange: (document: PickedDocument) => void
  publishedOnly?: boolean
}) {
  const { client } = useAuth()
  const [text, setText] = useState('')
  const [query, setQuery] = useState('')
  const results = useResource(
    () =>
      query
        ? client.listDocuments({
            q: query,
            page_size: 6,
            published: publishedOnly ? true : undefined,
          })
        : Promise.resolve(null),
    [client, query, publishedOnly],
  )

  function search(event: FormEvent) {
    event.preventDefault()
    setQuery(text.trim())
  }

  return (
    <div className="kg-picker">
      <label htmlFor={id}>{label}</label>
      {value && (
        <p className="kg-picked">
          已选：<strong>{value.title}</strong>
        </p>
      )}
      <form className="kg-picker-search" onSubmit={search}>
        <div className="input-wrap">
          <Search size={15} aria-hidden="true" />
          <input
            id={id}
            type="search"
            value={text}
            maxLength={255}
            placeholder="输入制度标题关键词后回车"
            onChange={(event) => setText(event.target.value)}
          />
        </div>
        <button type="submit" className="btn btn-sm">
          搜索
        </button>
      </form>
      {query && results.loading && (
        <p className="chat-source-meta" role="status">
          正在搜索…
        </p>
      )}
      {Boolean(results.error) && (
        <Notice kind="error" error={results.error}>
          {errorMessage(results.error)}
        </Notice>
      )}
      {results.data && (
        <ul className="kg-picker-results">
          {results.data.items.map((document) => (
            <li key={document.id}>
              <button
                type="button"
                className={`kg-picker-item${value?.id === document.id ? ' active' : ''}`}
                onClick={() => onChange({ id: document.id, title: document.title })}
              >
                {document.title}
                {!document.published_version && <small>未发布</small>}
              </button>
            </li>
          ))}
          {results.data.items.length === 0 && <li className="chat-source-meta">没有找到制度。</li>}
        </ul>
      )}
    </div>
  )
}

function LinkTargetDialog({
  relation,
  onClose,
  onDone,
}: {
  relation: AdminRelation
  onClose: () => void
  onDone: (message: string) => void
}) {
  const { client } = useAuth()
  const [target, setTarget] = useState<PickedDocument | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)

  async function save() {
    if (!target || busy) return
    setBusy(true)
    setError(null)
    try {
      await client.reviewGraphRelation(relation.id, { target_document_id: target.id })
      onDone(`已把“${relation.target_title}”连接到《${target.title}》，并标记为已确认。`)
    } catch (caught) {
      setError(caught)
      setBusy(false)
    }
  }

  return (
    <Dialog title="连接到库内制度" busy={busy} onClose={onClose}>
      <p className="chat-source-meta">
        条文里写的是“{relation.target_title}”。选择它实际指向的库内制度，系统会记为人工确认。
      </p>
      <DocumentPicker id="kg-link-target" label="目标制度" value={target} onChange={setTarget} />
      {Boolean(error) && (
        <Notice kind="error" error={error}>
          {errorMessage(error)}
        </Notice>
      )}
      <div className="profile-actions">
        <button type="button" className="btn" disabled={busy} onClick={onClose}>
          取消
        </button>
        <button
          type="button"
          className="btn btn-primary"
          disabled={busy || !target}
          onClick={() => void save()}
        >
          {busy && <LoaderCircle size={14} className="spinner" />}
          连接
        </button>
      </div>
    </Dialog>
  )
}

function AddRelationDialog({
  onClose,
  onDone,
}: {
  onClose: () => void
  onDone: (message: string) => void
}) {
  const { client } = useAuth()
  const [source, setSource] = useState<PickedDocument | null>(null)
  const [target, setTarget] = useState<PickedDocument | null>(null)
  const [type, setType] = useState<RelationType>('cites')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)

  async function save() {
    if (!source || !target || busy) return
    setBusy(true)
    setError(null)
    try {
      await client.createGraphRelation({
        source_document_id: source.id,
        target_document_id: target.id,
        relation_type: type,
      })
      onDone(`已添加：《${source.title}》${RELATION_LABELS[type]}《${target.title}》。`)
    } catch (caught) {
      setError(caught)
      setBusy(false)
    }
  }

  return (
    <Dialog title="手工添加关系" busy={busy} onClose={onClose} wide>
      <p className="chat-source-meta">
        用于补充系统没有识别到的关系。来源制度须有已发布的版本，方向是“来源 → 对方”。
      </p>
      <DocumentPicker
        id="kg-add-source"
        label="来源制度（发出关系的一方）"
        value={source}
        onChange={setSource}
        publishedOnly
      />
      <div className="kg-picker">
        <label htmlFor="kg-add-type">关系类型</label>
        <Select
          id="kg-add-type"
          value={type}
          options={RELATION_TYPES.map((value) => ({ value, label: RELATION_LABELS[value] }))}
          onChange={(value) => setType(value as RelationType)}
        />
      </div>
      <DocumentPicker id="kg-add-target" label="对方制度" value={target} onChange={setTarget} />
      {Boolean(error) && (
        <Notice kind="error" error={error}>
          {errorMessage(error)}
        </Notice>
      )}
      <div className="profile-actions">
        <button type="button" className="btn" disabled={busy} onClick={onClose}>
          取消
        </button>
        <button
          type="button"
          className="btn btn-primary"
          disabled={busy || !source || !target}
          onClick={() => void save()}
        >
          {busy && <LoaderCircle size={14} className="spinner" />}
          添加
        </button>
      </div>
    </Dialog>
  )
}

function RelationRow({
  relation,
  busy,
  onReview,
  onLink,
  onDelete,
}: {
  relation: AdminRelation
  busy: boolean
  onReview: (input: RelationReviewInput, message: string) => void
  onLink: () => void
  onDelete: () => void
}) {
  const target = relation.target_document_title ?? relation.target_title
  const rejected = relation.review_status === 'rejected'
  return (
    <li className={`kg-review-row${rejected ? ' rejected' : ''}`}>
      <div className="kg-review-main">
        <p className="kg-review-line">
          <strong>{relation.source.title}</strong>
          <span className={`kg-relation-pill kg-type-${relation.relation_type}`}>
            <RelationGlyph type={relation.relation_type} />
            {RELATION_LABELS[relation.relation_type]}
          </span>
          <strong>{target}</strong>
          {relation.target_document_id === null && <Tag tone="warn">未连接到库内制度</Tag>}
          {relation.target_document_id !== null && !relation.target_published && (
            <Tag tone="neutral">对方未发布</Tag>
          )}
        </p>
        <p className="kg-review-meta">
          <Tag tone={REVIEW_TONES[relation.review_status]}>
            {REVIEW_LABELS[relation.review_status]}
          </Tag>
          <span>{METHOD_LABELS[relation.method as GraphEdge['method']] ?? relation.method}</span>
          <span>置信度 {relation.confidence}</span>
          <span>提及 {relation.mentions} 次</span>
          {relation.article && <span>{relation.article}</span>}
          {relation.target_number && <span>{relation.target_number}</span>}
          {!relation.source.published && <span>来源版本未发布，用户暂不可见</span>}
          {relation.reviewed_at && (
            <time dateTime={relation.reviewed_at}>{formatDateTime(relation.reviewed_at)}</time>
          )}
        </p>
        {relation.excerpt && (
          <details className="kg-review-excerpt">
            <summary>原文摘录</summary>
            <blockquote>{relation.excerpt}</blockquote>
          </details>
        )}
      </div>
      <div className="kg-review-actions">
        <div className="kg-review-actions-row">
          {relation.review_status !== 'confirmed' && (
            <button
              type="button"
              className="btn btn-sm btn-ink"
              disabled={busy}
              onClick={() => onReview({ review_status: 'confirmed' }, '已确认。')}
            >
              确认
            </button>
          )}
          {relation.review_status !== 'rejected' && (
            <button
              type="button"
              className="btn btn-sm"
              disabled={busy}
              onClick={() =>
                onReview({ review_status: 'rejected' }, '已驳回，用户不再看到这条关系。')
              }
            >
              驳回
            </button>
          )}
          <Select
            id={`kg-type-${relation.id}`}
            size="sm"
            value={relation.relation_type}
            options={RELATION_TYPES.map((value) => ({ value, label: RELATION_LABELS[value] }))}
            onChange={(value) =>
              value !== relation.relation_type &&
              onReview(
                { relation_type: value as RelationType },
                `关系类型已改为“${RELATION_LABELS[value as RelationType]}”。`,
              )
            }
          />
        </div>
        <div className="kg-review-actions-row">
          {relation.review_status !== 'auto' && (
            <button
              type="button"
              className="text-button"
              disabled={busy}
              onClick={() => onReview({ review_status: 'auto' }, '已恢复为待复核。')}
            >
              恢复待复核
            </button>
          )}
          <button type="button" className="text-button" disabled={busy} onClick={onLink}>
            连接制度…
          </button>
          {relation.method === 'manual' && (
            <button
              type="button"
              className="text-button danger-link"
              disabled={busy}
              onClick={onDelete}
            >
              删除
            </button>
          )}
        </div>
      </div>
    </li>
  )
}

function DuplicateGroups({ count }: { count: number }) {
  const { client } = useAuth()
  const [open, setOpen] = useState(false)
  const groups = useResource(
    () => (open ? client.getGraphDuplicates() : Promise.resolve(null)),
    [client, open],
  )
  if (count === 0) return null
  return (
    <details
      className="kg-duplicates"
      onToggle={(event) => setOpen((event.currentTarget as HTMLDetailsElement).open)}
    >
      <summary>同名制度 {count} 组：可能是同一份文件被导入了多次</summary>
      <p className="chat-source-meta">
        同名的制度会让引用方无法确定指的是哪一份，关系因此连不上；检索结果和制度库里也会各出现一次。
        这里只列出，不会替你删除，请在版本管理里决定保留哪一份。
      </p>
      {open && groups.loading && <p className="chat-source-meta">正在读取…</p>}
      {Boolean(groups.error) && (
        <Notice kind="error" error={groups.error}>
          {errorMessage(groups.error)}
        </Notice>
      )}
      {groups.data && (
        <ul className="kg-duplicate-list">
          {groups.data.map((group) => (
            <li key={group.documents[0].document_id}>
              <strong>{group.title}</strong>
              <ul>
                {group.documents.map((document) => (
                  <li key={document.document_id}>
                    <span>
                      {document.file_name} · {document.chunk_count} 条切片
                      {document.document_number ? ` · ${document.document_number}` : ''}
                    </span>
                    <Link
                      className="text-button"
                      to={`/admin/documents/${document.document_id}/versions`}
                    >
                      版本管理
                    </Link>
                  </li>
                ))}
              </ul>
            </li>
          ))}
        </ul>
      )}
    </details>
  )
}

export function AdminGraphPage() {
  const { client } = useAuth()
  const [params, setParams] = useSearchParams()
  const quick = (params.get('quick') ?? '') as Quick
  const q = params.get('q') ?? ''
  const type = (params.get('type') ?? '') as RelationType | ''
  const page = Math.max(1, Number(params.get('page')) || 1)
  const [text, setText] = useState(q)
  useEffect(() => {
    setText(q)
  }, [q])
  const [notice, setNotice] = useState('')
  const [actionError, setActionError] = useState<unknown>(null)
  const [busyId, setBusyId] = useState<number | null>(null)
  const [linking, setLinking] = useState<AdminRelation | null>(null)
  const [adding, setAdding] = useState(false)
  const [confirmAllOpen, setConfirmAllOpen] = useState(false)
  const [confirmingAll, setConfirmingAll] = useState(false)
  const [confirmAllError, setConfirmAllError] = useState<unknown>(null)

  const summary = useResource(() => client.getGraphSummary(), [client])
  const list = useResource(
    () =>
      client.listGraphRelations({
        page,
        page_size: PAGE_SIZE,
        q: q || undefined,
        relation_type: type || undefined,
        review_status:
          quick === 'auto' || quick === 'attention'
            ? 'auto'
            : quick === 'confirmed' || quick === 'rejected'
              ? quick
              : undefined,
        max_confidence: quick === 'attention' ? ATTENTION_BELOW - 1 : undefined,
        unresolved: quick === 'unresolved' ? true : undefined,
      }),
    [client, page, q, type, quick],
  )

  function setFilter(patch: Record<string, string | null>) {
    const next = new URLSearchParams(params)
    next.delete('page')
    for (const [key, value] of Object.entries(patch)) {
      if (value) next.set(key, value)
      else next.delete(key)
    }
    setParams(next)
  }

  function refresh() {
    summary.reload()
    list.reload()
  }

  async function review(relation: AdminRelation, input: RelationReviewInput, message: string) {
    setBusyId(relation.id)
    setActionError(null)
    setNotice('')
    try {
      await client.reviewGraphRelation(relation.id, input)
      setNotice(message)
      refresh()
    } catch (caught) {
      setActionError(caught)
    } finally {
      setBusyId(null)
    }
  }

  async function remove(relation: AdminRelation) {
    setBusyId(relation.id)
    setActionError(null)
    setNotice('')
    try {
      await client.deleteGraphRelation(relation.id)
      setNotice('已删除手工添加的关系。')
      refresh()
    } catch (caught) {
      setActionError(caught)
    } finally {
      setBusyId(null)
    }
  }

  function done(message: string) {
    setLinking(null)
    setAdding(false)
    setNotice(message)
    refresh()
  }

  async function confirmAll() {
    setConfirmingAll(true)
    setConfirmAllError(null)
    setActionError(null)
    setNotice('')
    try {
      const result = await client.confirmAllGraphRelations({
        q: q || undefined,
        relation_type: type || undefined,
        max_confidence: quick === 'attention' ? ATTENTION_BELOW - 1 : undefined,
        unresolved: quick === 'unresolved' ? true : undefined,
      })
      setConfirmAllOpen(false)
      setNotice(
        result.confirmed_count > 0
          ? `已一键确认 ${result.confirmed_count} 条待复核关系。`
          : '当前筛选下没有需要确认的待复核关系。',
      )
      refresh()
    } catch (caught) {
      setConfirmAllError(caught)
    } finally {
      setConfirmingAll(false)
    }
  }

  const counts = summary.data
  const totalAutoCount = counts?.by_review.auto ?? 0
  const hasNarrowFilter = Boolean(q || type || quick === 'attention' || quick === 'unresolved')
  const confirmScopeCount =
    !hasNarrowFilter
      ? totalAutoCount
      : quick === 'attention' && !q && !type
        ? (counts?.needs_attention ?? 0)
        : null
  const canConfirmAll =
    quick !== 'confirmed' &&
    quick !== 'rejected' &&
    totalAutoCount > 0 &&
    (confirmScopeCount === null || confirmScopeCount > 0)
  const chips: { key: Quick; label: string; count?: number }[] = [
    { key: '', label: '全部', count: counts?.total },
    { key: 'auto', label: '待复核', count: counts?.by_review.auto },
    {
      key: 'attention',
      label: `需关注（置信度 < ${ATTENTION_BELOW}）`,
      count: counts?.needs_attention,
    },
    { key: 'unresolved', label: '未连接制度', count: counts?.unresolved },
    { key: 'confirmed', label: '已确认', count: counts?.by_review.confirmed },
    { key: 'rejected', label: '已驳回', count: counts?.by_review.rejected },
  ]

  return (
    <>
      <header className="page-heading">
        <div className="page-heading-text">
          <h1>关系复核</h1>
          <p>
            系统从条文中识别制度之间的引用、依据、修订与废止。确认、驳回和修正的结论会保留，
            重新解析或重建关系时不会被覆盖。
          </p>
        </div>
        <div className="heading-actions">
          <button
            type="button"
            className="btn btn-ink"
            disabled={!canConfirmAll || confirmingAll}
            onClick={() => {
              setConfirmAllError(null)
              setConfirmAllOpen(true)
            }}
          >
            <CheckCheck size={15} aria-hidden="true" />
            {hasNarrowFilter ? '确认当前筛选' : '一键全部确认'}
            {confirmScopeCount !== null && confirmScopeCount > 0 ? `（${confirmScopeCount}）` : ''}
          </button>
          <button type="button" className="btn btn-primary" onClick={() => setAdding(true)}>
            <Plus size={15} aria-hidden="true" />
            手工添加关系
          </button>
        </div>
      </header>

      <section className="lib-filters-card" aria-label="关系筛选面板">
        <form
          aria-label="关系筛选"
          onSubmit={(event) => {
            event.preventDefault()
            setFilter({ q: text.trim() || null })
          }}
        >
          <fieldset className="admin-filters graph-filters">
            <div>
              <label htmlFor="kg-q">制度名称</label>
              <div className="input-wrap">
                <Search size={15} aria-hidden="true" />
                <input
                  id="kg-q"
                  type="search"
                  value={text}
                  maxLength={255}
                  placeholder="搜索来源制度或对方名称…"
                  onChange={(event) => setText(event.target.value)}
                />
              </div>
            </div>
            <div>
              <label htmlFor="kg-type">关系类型</label>
              <Select
                id="kg-type"
                value={type}
                options={[
                  { value: '', label: '全部类型' },
                  ...RELATION_TYPES.map((value) => ({ value, label: RELATION_LABELS[value] })),
                ]}
                onChange={(value) => setFilter({ type: value || null })}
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
                  setText('')
                  setParams({})
                }}
              >
                重置
              </button>
            </div>
          </fieldset>
        </form>

        <div className="lib-facet-row" role="group" aria-label="按复核情况筛选">
          <span className="lib-facet-label">状态</span>
          {chips.map((chip) => (
            <button
              key={chip.key || 'all'}
              type="button"
              className={`lib-chip${quick === chip.key ? ' active' : ''}`}
              onClick={() => setFilter({ quick: chip.key || null })}
            >
              {chip.label}
              {chip.count !== undefined && <small>{chip.count}</small>}
            </button>
          ))}
        </div>
      </section>

      <DuplicateGroups count={counts?.duplicate_groups ?? 0} />

      {notice && <Notice kind="success">{notice}</Notice>}
      {Boolean(actionError) && (
        <Notice kind="error" error={actionError}>
          {errorMessage(actionError)}
        </Notice>
      )}

      <section className="admin-list" aria-labelledby="kg-review-heading">
        <div className="admin-section-heading">
          <h2 id="kg-review-heading">
            <Network size={17} aria-hidden="true" />
            关系列表
          </h2>
          <button type="button" className="text-button" onClick={refresh}>
            <RotateCw size={13} aria-hidden="true" />
            刷新列表
          </button>
        </div>
        {list.loading && !list.data && <LoadingState>正在加载关系…</LoadingState>}
        {Boolean(list.error) && !list.data && (
          <LoadFailure error={list.error} onRetry={list.reload} />
        )}
        {list.data && (
          <>
            <ol className="kg-review-list" aria-label="关系列表">
              {list.data.items.map((relation) => (
                <RelationRow
                  key={relation.id}
                  relation={relation}
                  busy={busyId === relation.id}
                  onReview={(input, message) => void review(relation, input, message)}
                  onLink={() => setLinking(relation)}
                  onDelete={() => void remove(relation)}
                />
              ))}
            </ol>
            {!list.data.items.length && <div className="admin-state">没有符合条件的关系。</div>}
            <Pagination
              total={list.data.total}
              page={list.data.page}
              pageSize={list.data.page_size}
              unit="条关系"
              onPage={(next) => {
                const query = new URLSearchParams(params)
                query.set('page', String(next))
                setParams(query)
              }}
            />
          </>
        )}
      </section>

      {linking && (
        <LinkTargetDialog relation={linking} onClose={() => setLinking(null)} onDone={done} />
      )}
      {adding && <AddRelationDialog onClose={() => setAdding(false)} onDone={done} />}
      {confirmAllOpen && (
        <ConfirmDialog
          title={hasNarrowFilter ? '确认当前筛选下的全部待复核关系？' : '确认一键全部确认？'}
          target={
            confirmScopeCount !== null
              ? `共 ${confirmScopeCount} 条待复核关系`
              : '当前筛选条件下的全部待复核关系'
          }
          impact="仅会将“待复核”状态的关系标记为“已确认”，已驳回和已确认的关系不会受到影响。"
          confirmLabel={confirmingAll ? '正在确认…' : '确认全部'}
          busy={confirmingAll}
          error={confirmAllError}
          onClose={() => setConfirmAllOpen(false)}
          onConfirm={() => void confirmAll()}
        />
      )}
    </>
  )
}
