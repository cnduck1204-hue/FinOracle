import {
  useEffect,
  useRef,
  useState,
  type FormEvent,
  type KeyboardEvent,
  type ReactNode,
} from 'react'
import {
  ExternalLink,
  FileSearch,
  LoaderCircle,
  Search,
  ShieldCheck,
  SlidersHorizontal,
  Star,
  X,
} from 'lucide-react'
import { Link, useSearchParams } from 'react-router-dom'
import { useAuth } from '../auth/AuthProvider'
import { CopyButton } from '../components/CopyButton'
import { ValidityTag } from '../components/IngestionUi'
import { Notice } from '../components/Notice'
import { SaveFavoriteDialog, type SaveFavoriteTarget } from '../components/SaveFavoriteDialog'
import { Select } from '../components/Select'
import { errorMessage } from '../lib/api'
import { formatDate } from '../lib/dates'
import { articlePath, pageLabel } from '../lib/ingestion'
import { useResource } from '../lib/useResource'
import type {
  FavoriteSourceMatch,
  SearchConfidence,
  SearchHit,
  SearchOutcome,
} from '../lib/types'

const MAX_QUERY = 1000

const CONFIDENCE_LEVEL_LABELS = {
  high: '高',
  medium: '中',
  low: '低',
} as const

function ConfidencePill({
  confidence,
  expanded,
  onToggle,
}: {
  confidence: SearchConfidence
  expanded: boolean
  onToggle: () => void
}) {
  return (
    <button
      type="button"
      className={`confidence-pill confidence-${confidence.level}`}
      aria-expanded={expanded}
      onClick={onToggle}
      title="点击查看可信度评估依据"
    >
      <ShieldCheck size={12} aria-hidden="true" />
      <span>
        可信度 {confidence.score} · {CONFIDENCE_LEVEL_LABELS[confidence.level]}
      </span>
    </button>
  )
}

function ConfidenceDetails({
  confidence,
  title = '可信度评估依据',
}: {
  confidence: SearchConfidence
  title?: string
}) {
  if (!confidence.reasons.length) return null
  return (
    <div className="confidence-details" role="note" aria-label={title}>
      <strong>
        {title}（{confidence.score} / 100）
      </strong>
      <ul>
        {confidence.reasons.map((reason) => (
          <li key={reason}>{reason}</li>
        ))}
      </ul>
    </div>
  )
}

const SAMPLE_QUERIES = [
  '上市公司信息披露',
  '商业银行资本充足率',
  '反洗钱客户尽职调查',
  '保险销售行为可回溯管理',
  '操作风险管理三道防线',
]

function highlightTerms(text: string, query: string): ReactNode {
  const trimmed = query.trim()
  if (!trimmed) return text
  const collected = new Set<string>()
  const chunks = trimmed
    .split(/[\s，。、；：？！,.;:?!（）()《》“”"']+/)
    .map((part) => part.trim())
    .filter(Boolean)
  for (const chunk of chunks) {
    if (chunk.length >= 2) collected.add(chunk)
    if (typeof Intl !== 'undefined' && 'Segmenter' in Intl) {
      const segmenter = new Intl.Segmenter('zh-CN', { granularity: 'word' })
      for (const { segment, isWordLike } of segmenter.segment(chunk)) {
        if (isWordLike && segment.length >= 2) collected.add(segment)
      }
    }
  }
  if (!collected.size) collected.add(trimmed)
  const terms = Array.from(collected)
    .sort((a, b) => b.length - a.length)
    .slice(0, 12)
  const escaped = terms.map((term) => term.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'))
  const pattern = new RegExp(`(${escaped.join('|')})`, 'gi')
  const parts = text.split(pattern)
  if (parts.length <= 1) return text
  return parts.map((segment, idx) =>
    idx % 2 === 1 ? (
      <mark key={idx} className="search-mark">
        {segment}
      </mark>
    ) : (
      segment
    ),
  )
}

function PageImage({ hit }: { hit: SearchHit }) {
  const { client } = useAuth()
  const [url, setUrl] = useState<string | null>(null)
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    let active = true
    let created: string | null = null
    setUrl(null)
    setFailed(false)
    client
      .fetchSearchImage(hit.chunk_id)
      .then((blob) => {
        if (!active) return
        created = URL.createObjectURL(blob)
        setUrl(created)
      })
      .catch(() => {
        if (active) setFailed(true)
      })
    return () => {
      active = false
      if (created) URL.revokeObjectURL(created)
    }
  }, [client, hit.chunk_id])
  if (failed) return <p className="search-content">页面图片暂时无法读取。</p>
  if (!url) return <div className="search-page-image search-page-loading">正在读取页面…</div>
  return (
    <a href={url} target="_blank" rel="noreferrer" aria-label="在新标签页查看页面原图">
      <img
        className="search-page-image"
        src={url}
        alt={`${hit.document.title} ${pageLabel(hit.page_start, hit.page_end)}`}
      />
    </a>
  )
}

function Result({
  hit,
  index,
  query,
  saved,
  busy,
  unique,
  onFavorite,
  onUnfavorite,
}: {
  hit: SearchHit
  index: number
  query: string
  saved: FavoriteSourceMatch | undefined
  busy: boolean
  unique?: boolean
  onFavorite: (hit: SearchHit) => void
  onUnfavorite: (favoriteId: string, sourceKey: string) => void
}) {
  const { document, version } = hit
  const [showConfidence, setShowConfidence] = useState(false)
  const isGraphExpanded =
    hit.graph_rank != null && hit.dense_rank === null && hit.keyword_rank === null
  const channels = [
    hit.dense_rank !== null && `语义第 ${hit.dense_rank}`,
    hit.keyword_rank !== null && `关键词第 ${hit.keyword_rank}`,
    hit.visual_rank !== null && `视觉第 ${hit.visual_rank}`,
    hit.graph_rank != null && `图谱扩展第 ${hit.graph_rank}`,
    hit.rerank_rank != null && `精排第 ${hit.rerank_rank}`,
  ].filter(Boolean)
  const sourceKey = `chunk:${hit.chunk_id}`
  const pathText = hit.has_image ? '页面图片' : articlePath(hit)
  return (
    <li className={`search-result${unique ? ' search-result-unique' : ''}`}>
      <div className="search-result-head">
        <span className="search-rank">{String(index + 1).padStart(2, '0')}</span>
        <div className="search-result-title">
          <h3>
            <Link to={`/library?q=${encodeURIComponent(document.title)}`}>{document.title}</Link>
          </h3>
          <p>{pathText}</p>
        </div>
        <div className="search-result-right">
          {hit.confidence && (
            <ConfidencePill
              confidence={hit.confidence}
              expanded={showConfidence}
              onToggle={() => setShowConfidence((value) => !value)}
            />
          )}
          {isGraphExpanded && <span className="search-graph-badge">图谱补入</span>}
          {unique && !isGraphExpanded && <span className="search-graph-badge">本方案独有</span>}
          <ValidityTag status={version.validity_status} />
          {!hit.has_image && (
            <CopyButton
              text={`《${document.title}》${pathText}\n${hit.content}`}
              label="复制"
              ariaLabel={`复制 ${document.title} ${pathText}`}
            />
          )}
          <button
            type="button"
            className={`fav-action-btn${saved ? ' saved' : ''}`}
            disabled={busy}
            aria-pressed={Boolean(saved)}
            onClick={() => (saved ? onUnfavorite(saved.id, sourceKey) : onFavorite(hit))}
          >
            <Star size={13} fill={saved ? 'currentColor' : 'none'} aria-hidden="true" />
            {saved ? '已收藏' : '收藏'}
          </button>
        </div>
      </div>
      {hit.confidence && showConfidence && (
        <ConfidenceDetails confidence={hit.confidence} title="条文命中可信度依据" />
      )}
      {hit.has_image ? (
        <PageImage hit={hit} />
      ) : (
        <p className="search-content">{highlightTerms(hit.content, query)}</p>
      )}
      <dl className="search-citation">
        <div>
          <dt>版本</dt>
          <dd>{version.version_note || '未填写版本说明'}</dd>
        </div>
        {version.document_number && (
          <div>
            <dt>文号</dt>
            <dd>{version.document_number}</dd>
          </div>
        )}
        {document.issuer && (
          <div>
            <dt>发文机构</dt>
            <dd>{document.issuer}</dd>
          </div>
        )}
        {version.effective_date && (
          <div>
            <dt>{version.validity_status === 'not_yet_effective' ? '预计生效' : '生效'}</dt>
            <dd>{formatDate(version.effective_date)}</dd>
          </div>
        )}
        <div>
          <dt>页码</dt>
          <dd>{pageLabel(hit.page_start, hit.page_end)}</dd>
        </div>
        {hit.modality === 'table' && (
          <div>
            <dt>内容类型</dt>
            <dd>表格</dd>
          </div>
        )}
        {version.source_url && (
          <div>
            <dt>来源</dt>
            <dd>
              <a href={version.source_url} target="_blank" rel="noreferrer noopener">
                查看发布依据 <ExternalLink size={11} aria-hidden="true" />
              </a>
            </dd>
          </div>
        )}
      </dl>
      {channels.length > 0 && <span className="search-channels">{channels.join(' · ')}</span>}
    </li>
  )
}

export function SearchPage() {
  const { client } = useAuth()
  const [searchParams, setSearchParams] = useSearchParams()
  const scopedDocId = searchParams.get('document_id')
  const scopedDocTitle = searchParams.get('title')
  const [query, setQuery] = useState('')
  const [submittedQuery, setSubmittedQuery] = useState('')
  const [topK, setTopK] = useState(8)
  const [includeRepealed, setIncludeRepealed] = useState(false)
  const [includeNotYetEffective, setIncludeNotYetEffective] = useState(true)
  const pipelines = useResource(() => client.listPipelines(), [client])
  const [chosen, setChosen] = useState('')
  const [compareMode, setCompareMode] = useState(false)
  const [compareRight, setCompareRight] = useState('graph-hybrid')
  const [advancedOpen, setAdvancedOpen] = useState(false)
  const [outcome, setOutcome] = useState<SearchOutcome | null>(null)
  const [compareOutcome, setCompareOutcome] = useState<{
    left: SearchOutcome
    leftMs: number
    right: SearchOutcome
    rightMs: number
  } | null>(null)
  const [searching, setSearching] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [showOverallConfidence, setShowOverallConfidence] = useState(false)
  const [compareConfidenceOpen, setCompareConfidenceOpen] = useState<Record<string, boolean>>({})
  const [savedMap, setSavedMap] = useState<Record<string, FavoriteSourceMatch>>({})
  const [saveTarget, setSaveTarget] = useState<SaveFavoriteTarget | null>(null)
  const [favBusyKey, setFavBusyKey] = useState<string | null>(null)
  const latest = useRef(0)
  const options = pipelines.data ?? []
  const availableOptions = options.filter((item) => item.available)
  const selected = options.find((item) => item.name === chosen) ?? options.find((p) => p.default)
  const rightSelected =
    availableOptions.find((item) => item.name === compareRight) ??
    availableOptions.find((item) => item.name !== selected?.name) ??
    selected
  const usedLabel = options.find((item) => item.name === outcome?.pipeline)?.label

  useEffect(() => {
    const hits = compareOutcome
      ? [...compareOutcome.left.results, ...compareOutcome.right.results]
      : (outcome?.results ?? [])
    if (!hits.length) {
      setSavedMap({})
      return
    }
    const controller = new AbortController()
    const keys = Array.from(new Set(hits.map((hit) => `chunk:${hit.chunk_id}`)))
    client
      .lookupFavorites(keys, controller.signal)
      .then((res) => {
        if (!controller.signal.aborted) setSavedMap(res.items)
      })
      .catch(() => {
        // Non-blocking: search results remain usable even if lookup fails.
      })
    return () => controller.abort()
  }, [client, outcome, compareOutcome])

  async function handleUnfavorite(favoriteId: string, sourceKey: string) {
    if (favBusyKey) return
    setFavBusyKey(sourceKey)
    try {
      await client.deleteFavorite(favoriteId)
      setSavedMap((previous) => {
        const next = { ...previous }
        delete next[sourceKey]
        return next
      })
    } catch (caught) {
      setError(caught)
    } finally {
      setFavBusyKey(null)
    }
  }

  async function run(overrideText?: string) {
    const text = (overrideText ?? query).trim()
    if (!text) return
    const request = ++latest.current
    setSubmittedQuery(text)
    setSearching(true)
    setError(null)
    setShowOverallConfidence(false)
    setCompareConfidenceOpen({})
    const basePayload = {
      query: text,
      top_k: topK,
      include_repealed: includeRepealed,
      include_not_yet_effective: includeNotYetEffective,
      ...(scopedDocId ? { document_ids: [scopedDocId] } : {}),
    }
    try {
      if (compareMode && selected && rightSelected) {
        const timed = async (pipelineName: string) => {
          const t0 = performance.now()
          const res = await client.search({ ...basePayload, pipeline: pipelineName })
          return { res, ms: Math.round(performance.now() - t0) }
        }
        const [leftRun, rightRun] = await Promise.all([
          timed(selected.name),
          timed(rightSelected.name),
        ])
        if (request === latest.current) {
          setOutcome(null)
          setCompareOutcome({
            left: leftRun.res,
            leftMs: leftRun.ms,
            right: rightRun.res,
            rightMs: rightRun.ms,
          })
        }
      } else {
        const result = await client.search({
          ...basePayload,
          pipeline: selected?.name,
        })
        if (request === latest.current) {
          setCompareOutcome(null)
          setOutcome(result)
        }
      }
    } catch (caught) {
      if (request === latest.current) {
        setError(caught)
        setOutcome(null)
        setCompareOutcome(null)
      }
    } finally {
      if (request === latest.current) setSearching(false)
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault()
    void run()
  }

  function onKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    // 输入法选词时的回车不触发检索。
    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault()
      void run()
    }
  }

  return (
    <>
      <header className="page-heading">
        <div className="page-heading-text">
          <h1>全文检索</h1>
          <p>按关键词或问题定位现行制度条文，默认过滤已废止版本。</p>
        </div>
      </header>

      {scopedDocId && (
        <div className="search-scope-banner">
          <span>当前限定制度：{scopedDocTitle || scopedDocId}</span>
          <button type="button" className="text-button" onClick={() => setSearchParams({})}>
            <X size={13} aria-hidden="true" />
            清除限定
          </button>
        </div>
      )}

      <form className="composer search-composer" onSubmit={submit} role="search">
        <div className="composer-top">
          <label htmlFor="search-query">检索问题或关键词</label>
          <span>
            {query.length} / {MAX_QUERY}
          </span>
        </div>
        <textarea
          id="search-query"
          rows={2}
          maxLength={MAX_QUERY}
          value={query}
          placeholder="例如：理财产品销售有哪些要求"
          onChange={(event) => setQuery(event.target.value)}
          onKeyDown={onKeyDown}
        />
        <div className="composer-bottom">
          <div className="composer-scope">
            <div className="composer-scope-group">
              <label htmlFor="search-top-k">返回条数</label>
              <Select
                id="search-top-k"
                size="sm"
                inline
                value={String(topK)}
                options={[5, 8, 12, 20].map((value) => ({
                  value: String(value),
                  label: `${value} 条`,
                }))}
                onChange={(next) => setTopK(Number(next))}
              />
            </div>
            <span className="composer-scope-divider" aria-hidden="true" />
            <div className="composer-scope-group">
              <label className="lib-toggle">
                <input
                  type="checkbox"
                  className="ui-checkbox"
                  checked={includeRepealed}
                  onChange={(event) => setIncludeRepealed(event.target.checked)}
                />
                <span>包含已废止</span>
              </label>
              <label className="lib-toggle">
                <input
                  type="checkbox"
                  className="ui-checkbox"
                  checked={includeNotYetEffective}
                  onChange={(event) => setIncludeNotYetEffective(event.target.checked)}
                />
                <span>包含尚未生效</span>
              </label>
            </div>
            {options.length > 1 && selected && (
              <>
                <span className="composer-scope-divider" aria-hidden="true" />
                <button
                  type="button"
                  className={`search-advanced-toggle${
                    advancedOpen || compareMode || Boolean(chosen && !selected.default)
                      ? ' is-active'
                      : ''
                  }`}
                  aria-expanded={advancedOpen}
                  aria-controls="search-advanced-drawer"
                  onClick={() => setAdvancedOpen((value) => !value)}
                >
                  <SlidersHorizontal size={13} aria-hidden="true" />
                  <span>{compareMode ? '方案对比中' : '方案与对比'}</span>
                </button>
              </>
            )}
          </div>
          <button className="btn btn-primary" type="submit" disabled={searching || !query.trim()}>
            {searching ? (
              <LoaderCircle size={15} className="spinner" />
            ) : (
              <Search size={15} aria-hidden="true" />
            )}
            {searching ? '正在检索…' : '开始检索'}
          </button>
        </div>
        {advancedOpen && options.length > 1 && selected && (
          <div
            id="search-advanced-drawer"
            className="search-advanced-drawer"
            role="region"
            aria-label="检索方案与对比设置"
          >
            <div className="composer-scope-group">
              <label htmlFor="search-pipeline">{compareMode ? '方案 A' : '检索方案'}</label>
              <Select
                id="search-pipeline"
                size="sm"
                inline
                value={selected.name}
                options={options.map((item) => ({
                  value: item.name,
                  label: `${item.label}${item.available ? '' : '（不可用）'}`,
                  disabled: !item.available,
                }))}
                onChange={setChosen}
              />
              {compareMode && rightSelected && (
                <>
                  <label htmlFor="search-pipeline-b">方案 B</label>
                  <Select
                    id="search-pipeline-b"
                    size="sm"
                    inline
                    value={rightSelected.name}
                    options={options.map((item) => ({
                      value: item.name,
                      label: `${item.label}${item.available ? '' : '（不可用）'}`,
                      disabled: !item.available,
                    }))}
                    onChange={setCompareRight}
                  />
                </>
              )}
              {availableOptions.length > 1 && (
                <label className="lib-toggle">
                  <input
                    type="checkbox"
                    className="ui-checkbox"
                    checked={compareMode}
                    onChange={(event) => setCompareMode(event.target.checked)}
                  />
                  <span>横向对比</span>
                </label>
              )}
            </div>
          </div>
        )}
      </form>

      {!outcome && !compareOutcome && !searching && !error && (
        <section className="search-examples" aria-label="检索示例">
          <div className="search-examples-head">
            <span>常用检索示例</span>
            <small>按 Enter 检索 · Shift+Enter 换行</small>
          </div>
          <div className="search-example-chips">
            {SAMPLE_QUERIES.map((sample) => (
              <button
                key={sample}
                type="button"
                className="lib-chip"
                onClick={() => {
                  setQuery(sample)
                  void run(sample)
                }}
              >
                {sample}
              </button>
            ))}
          </div>
        </section>
      )}

      {Boolean(error) && (
        <Notice kind="error" error={error}>
          {errorMessage(error)}
        </Notice>
      )}

      {compareOutcome && (
        <section className="search-results-section" aria-labelledby="search-compare-heading">
          <div className="search-summary">
            <h2 id="search-compare-heading">
              <FileSearch size={17} aria-hidden="true" />
              方案横向对比
            </h2>
            <small>高亮标出各方案独有命中与图谱补入条文</small>
          </div>
          <div className="search-compare-grid">
            {(
              [
                {
                  side: 'left',
                  data: compareOutcome.left,
                  ms: compareOutcome.leftMs,
                  otherIds: new Set(compareOutcome.right.results.map((r) => r.chunk_id)),
                },
                {
                  side: 'right',
                  data: compareOutcome.right,
                  ms: compareOutcome.rightMs,
                  otherIds: new Set(compareOutcome.left.results.map((r) => r.chunk_id)),
                },
              ] as const
            ).map(({ side, data, ms, otherIds }) => {
              const label =
                options.find((item) => item.name === data.pipeline)?.label ?? data.pipeline
              return (
                <div key={side} className="search-compare-col">
                  <div className="search-compare-head">
                    <strong>{label}</strong>
                    <div className="search-compare-meta">
                      {data.confidence && (
                        <ConfidencePill
                          confidence={data.confidence}
                          expanded={Boolean(compareConfidenceOpen[side])}
                          onToggle={() =>
                            setCompareConfidenceOpen((prev) => ({
                              ...prev,
                              [side]: !prev[side],
                            }))
                          }
                        />
                      )}
                      <small>
                        {data.results.length} 条 · {ms} ms
                      </small>
                    </div>
                  </div>
                  {data.confidence && compareConfidenceOpen[side] && (
                    <ConfidenceDetails confidence={data.confidence} title={`${label} 可信度依据`} />
                  )}
                  {data.results.length ? (
                    <ol className="search-list">
                      {data.results.map((hit, index) => {
                        const sourceKey = `chunk:${hit.chunk_id}`
                        return (
                          <Result
                            key={`${side}-${hit.chunk_id}`}
                            hit={hit}
                            index={index}
                            query={submittedQuery}
                            saved={savedMap[sourceKey]}
                            busy={favBusyKey === sourceKey}
                            unique={!otherIds.has(hit.chunk_id)}
                            onFavorite={(targetHit) =>
                              setSaveTarget({
                                kind: 'chunk',
                                chunkId: targetHit.chunk_id,
                                defaultTitle: `${targetHit.document.title} · ${articlePath(targetHit)}`,
                              })
                            }
                            onUnfavorite={(favoriteId, key) =>
                              void handleUnfavorite(favoriteId, key)
                            }
                          />
                        )
                      })}
                    </ol>
                  ) : (
                    <div className="surface-card admin-state">该方案未命中任何条文。</div>
                  )}
                </div>
              )
            })}
          </div>
        </section>
      )}

      {outcome && (
        <section className="search-results-section" aria-labelledby="search-results-heading">
          <div className="search-summary">
            <div className="search-summary-left">
              <h2 id="search-results-heading">
                <FileSearch size={17} aria-hidden="true" />
                检索结果（{outcome.results.length}）
              </h2>
              {outcome.confidence && (
                <ConfidencePill
                  confidence={outcome.confidence}
                  expanded={showOverallConfidence}
                  onToggle={() => setShowOverallConfidence((value) => !value)}
                />
              )}
            </div>
            {usedLabel && <small>检索方案：{usedLabel}</small>}
          </div>
          {outcome.confidence && showOverallConfidence && (
            <ConfidenceDetails confidence={outcome.confidence} title="检索整体可信度依据" />
          )}
          {outcome.results.length ? (
            <ol className="search-list">
              {outcome.results.map((hit, index) => {
                const sourceKey = `chunk:${hit.chunk_id}`
                return (
                  <Result
                    key={hit.chunk_id}
                    hit={hit}
                    index={index}
                    query={submittedQuery}
                    saved={savedMap[sourceKey]}
                    busy={favBusyKey === sourceKey}
                    onFavorite={(targetHit) =>
                      setSaveTarget({
                        kind: 'chunk',
                        chunkId: targetHit.chunk_id,
                        defaultTitle: `${targetHit.document.title} · ${articlePath(targetHit)}`,
                      })
                    }
                    onUnfavorite={(favoriteId, key) => void handleUnfavorite(favoriteId, key)}
                  />
                )
              })}
            </ol>
          ) : (
            <div className="surface-card admin-state">
              没有在已发布的制度中找到匹配条文，请换一个关键词再试。
            </div>
          )}
        </section>
      )}

      {saveTarget && (
        <SaveFavoriteDialog
          target={saveTarget}
          onClose={() => setSaveTarget(null)}
          onSaved={(saved) => {
            if (saved.source_key) {
              setSavedMap((previous) => ({
                ...previous,
                [saved.source_key!]: { id: saved.id, folder_id: saved.folder_id },
              }))
            }
            setSaveTarget(null)
          }}
        />
      )}
    </>
  )
}
