import {
  createContext,
  useContext,
  isValidElement,
  memo,
  useEffect,
  useId,
  useRef,
  useState,
  type ReactNode,
} from 'react'
import type { Element, Root } from 'hast'
import 'katex/dist/katex.min.css'
import {
  AlertTriangle,
  BookOpen,
  CheckCircle2,
  Download,
  ExternalLink,
  GitFork,
  Info,
  MessageSquarePlus,
  Printer,
  ShieldCheck,
  Star,
  X,
} from 'lucide-react'
import Markdown from 'react-markdown'
import { Link } from 'react-router-dom'
import rehypeKatex from 'rehype-katex'
import remarkGfm from 'remark-gfm'
import remarkMath from 'remark-math'
import { SKIP, visit } from 'unist-util-visit'
import { useAuth } from '../auth/AuthProvider'
import { errorMessage } from '../lib/api'
import { verifiedView } from '../lib/chat-presentation'
import { isChatAnswerChecks, isChatEvidenceReview, isIsoDate } from '../lib/chat-stream'
import { formatDate } from '../lib/dates'
import { citedDocumentIds } from '../lib/graph'
import { articlePath, pageLabel } from '../lib/ingestion'
import { normalizeMathDelimiters } from '../lib/math'
import type {
  ChatAnswerCheck,
  ChatAnswerContent,
  ChatCitation,
  ChatEvidenceReview,
  ChatReference,
  ChatVersionReference,
  FavoriteSourceMatch,
} from '../lib/types'
import { useResource } from '../lib/useResource'
import {
  ChatWidgetBlock,
  cardSkeletonLabel,
  hasMatchingCapitalTable,
  parsePartialWidgetBlock,
  parseWidgetBlock,
  parseWidgetBlockWithReason,
  stripWidgetBlocksForCopy,
} from './ChatWidgets'
import { CopyButton } from './CopyButton'
import { ValidityTag } from './IngestionUi'
import { Notice } from './Notice'
import { RelationGraphPanel } from './RelationGraphPanel'
import { SaveFavoriteDialog, type SaveFavoriteTarget } from './SaveFavoriteDialog'

function answerMarkdown(
  answer: string,
  citations: ReadonlyMap<number, ChatCitation>,
  selected: number | undefined,
  panelId: string,
  live: boolean,
  completed: boolean,
) {
  // The server strips model-authored literal markers before appending its own.
  // Mark them before Markdown can decode entities or escapes into lookalikes.
  let tag = 'finoracle-citation'
  while (answer.includes(`<!--${tag}:`)) tag += '-'
  const prefix = `<!--${tag}:`
  const normalizedMath = normalizeMathDelimiters(answer)
  const markdown = normalizedMath.replace(/\[(\d+)\](?!\()/g, (marker, number: string) =>
    citations.has(Number(number)) ? `${prefix}${number}-->` : marker,
  )
  const encodedMarker = new RegExp(`${prefix}(\\d+)-->`, 'g')
  const button = (number: number): Element => ({
    type: 'element',
    tagName: 'button',
    properties: {
      type: 'button',
      className: ['chat-citation'],
      dataCitationNumber: number,
      ariaLabel: `查看引用 ${number}`,
      ariaExpanded: selected === number ? 'true' : 'false',
      ...(selected === number && { ariaControls: [panelId] }),
    },
    children: [{ type: 'text', value: String(number) }],
  })

  const rehype = () => (tree: Root) => {
    const remaining = new Set(citations.keys())
    const seen = new Set<number>()
    const trimSpaceBefore = (children: typeof tree.children, index: number) => {
      const prev = children[index - 1]
      const next = children[index + 1]
      if (
        prev?.type === 'text' &&
        /[ \t]+$/.test(prev.value) &&
        (next === undefined ||
          (next.type === 'text' && /^[ \t。，；：！？、）)」』”.,;:!?\])]/.test(next.value)))
      ) {
        prev.value = prev.value.replace(/[ \t]+$/, '')
      }
    }
    visit(tree, (node, index, parent) => {
      if (node.type === 'element') {
        if (node.tagName === 'button' || node.tagName === 'a') return SKIP
        if (node.tagName === 'code') {
          visit(node, 'text', (literal) => {
            literal.value = literal.value.replace(encodedMarker, '[$1]')
          })
          return SKIP
        }
        if (node.tagName === 'p') {
          let plain = ''
          visit(node, 'text', (literal) => {
            plain += literal.value
          })
          const trimmed = plain.trim()
          if (/^(?:数据缺口|资料缺口|信息缺口|部分问题暂缺少可核对的制度依据)/.test(trimmed)) {
            const existing = Array.isArray(node.properties?.className)
              ? node.properties.className
              : []
            node.properties = {
              ...node.properties,
              className: [...existing, 'chat-gap-callout'],
            }
          }
        }
      }
      if (node.type === 'text') {
        node.value = node.value
          .replace(encodedMarker, '')
          .replace(/\[\s*\d+\s*\]|［\s*\d+\s*］/g, '')
      } else if (
        node.type === 'raw' &&
        node.value.startsWith(prefix) &&
        parent &&
        index !== undefined
      ) {
        const number = Number(/^(\d+)-->$/.exec(node.value.slice(prefix.length))?.[1])
        if (!citations.has(number)) return
        trimSpaceBefore(parent.children, index)
        if (seen.has(number)) {
          parent.children[index] = { type: 'text', value: '' }
          return SKIP
        }
        seen.add(number)
        remaining.delete(number)
        parent.children[index] = button(number)
        return SKIP
      }
    })
    if (live) {
      const caret: Element = {
        type: 'element',
        tagName: 'span',
        properties: { className: ['chat-reply-caret'], ariaHidden: 'true' },
        children: [],
      }
      const tail = tree.children.at(-1)
      if (tail?.type === 'element' && tail.tagName === 'p') tail.children.push(caret)
      else tree.children.push(caret)
    }
    if (remaining.size) {
      // Markdown can consume a marker, for example after the last cell of a table.
      tree.children.push({
        type: 'element',
        tagName: 'div',
        properties: {},
        children: [...remaining].map(button),
      })
    }
  }
  return { markdown, rehype, delivered: completed && !live ? markdown : undefined }
}

function CitationPanel({
  id,
  citation,
  close,
  onFollowUp,
}: {
  id: string
  citation: ChatCitation
  close: () => void
  onFollowUp?: (question: string) => void
}) {
  const { client } = useAuth()
  const sourceId = citation.kind === 'version' ? citation.version.id : citation.chunk_id
  const { data, error, loading } = useResource<ChatReference | ChatVersionReference>(
    () =>
      citation.kind === 'version'
        ? client.getChatVersionReference(citation.version.id)
        : client.getChatReference(citation.chunk_id),
    [client, citation.kind, sourceId],
  )
  const chunkId = citation.kind === 'version' ? null : citation.chunk_id
  const [savedChunk, setSavedChunk] = useState<FavoriteSourceMatch | null>(null)
  const [favBusy, setFavBusy] = useState(false)
  const [saveTarget, setSaveTarget] = useState<SaveFavoriteTarget | null>(null)

  useEffect(() => {
    if (chunkId === null) {
      setSavedChunk(null)
      return
    }
    const controller = new AbortController()
    const key = `chunk:${chunkId}`
    client
      .lookupFavorites([key], controller.signal)
      .then((res) => {
        if (!controller.signal.aborted) setSavedChunk(res.items[key] ?? null)
      })
      .catch(() => {
        // Non-blocking lookup
      })
    return () => controller.abort()
  }, [client, chunkId])

  async function toggleChunkFavorite() {
    if (chunkId === null || !data || !('content' in data) || favBusy) return
    if (savedChunk) {
      setFavBusy(true)
      try {
        await client.deleteFavorite(savedChunk.id)
        setSavedChunk(null)
      } finally {
        setFavBusy(false)
      }
      return
    }
    setSaveTarget({
      kind: 'chunk',
      chunkId,
      defaultTitle: `${data.document.title} · ${articlePath(data)}`,
    })
  }

  return (
    <aside
      className="chat-source"
      id={id}
      aria-labelledby={`${id}-heading`}
      data-citation-link={citation.number}
    >
      <div className="chat-source-header">
        <h3 id={`${id}-heading`}>条文溯源 · 引用 [{citation.number}]</h3>
        <div className="chat-source-actions">
          {data && 'content' in data && (
            <CopyButton
              text={`《${data.document.title}》${articlePath(data)}\n${data.content}`}
              label="复制条文"
            />
          )}
          {chunkId !== null && data && 'content' in data && (
            <button
              type="button"
              className={`fav-action-btn${savedChunk ? ' saved' : ''}`}
              disabled={favBusy}
              aria-pressed={Boolean(savedChunk)}
              onClick={() => void toggleChunkFavorite()}
            >
              <Star size={12} fill={savedChunk ? 'currentColor' : 'none'} aria-hidden="true" />
              {savedChunk ? '已收藏' : '收藏条文'}
            </button>
          )}
          <button type="button" className="icon-button" onClick={close} aria-label="关闭引用">
            <X size={16} aria-hidden="true" />
          </button>
        </div>
      </div>
      {loading && (
        <p className="chat-source-meta" role="status">
          正在读取引用…
        </p>
      )}
      {Boolean(error) && (
        <Notice kind="error" error={error}>
          {errorMessage(error)}
        </Notice>
      )}
      {data && (
        <>
          <h4>{data.document.title}</h4>
          {'content' in data && (
            <p className="chat-source-meta">
              {articlePath(data)} · {pageLabel(data.page_start, data.page_end)}
            </p>
          )}
          <p className="chat-source-meta">
            {[data.version.version_note, data.version.document_number]
              .filter(Boolean)
              .join(' · ') || '已发布版本'}
          </p>
          <div>
            <ValidityTag status={data.version.validity_status} />
          </div>
          {'content' in data ? (
            <blockquote>{data.content}</blockquote>
          ) : (
            <dl className="search-citation">
              <div>
                <dt>生效日期</dt>
                <dd>{formatDate(data.version.effective_date)}</dd>
              </div>
              <div>
                <dt>核验日期</dt>
                <dd>{formatDate(data.version.validity_checked_at)}</dd>
              </div>
            </dl>
          )}
          <div className="chat-source-links-bar">
            <Link
              className="chat-source-link"
              to={`/library?q=${encodeURIComponent(data.document.title)}`}
            >
              <BookOpen size={12} aria-hidden="true" />
              在制度库中打开
            </Link>
            <Link
              className="chat-source-link"
              to={`/graph?q=${encodeURIComponent(data.document.title)}`}
            >
              <GitFork size={12} aria-hidden="true" />
              查看制度关系图
            </Link>
            {onFollowUp && (
              <button
                type="button"
                className="chat-source-link chat-source-link-btn"
                onClick={() => {
                  const target =
                    'content' in data && data.article
                      ? `请查找与《${data.document.title}》${data.article}相关的条文并解读适用要点。`
                      : `请总结《${data.document.title}》的核心监管要求。`
                  onFollowUp(target)
                  close()
                }}
              >
                <MessageSquarePlus size={12} aria-hidden="true" />
                追问此条文
              </button>
            )}
            {data.version.source_url && (
              <a
                className="chat-source-link"
                href={data.version.source_url}
                target="_blank"
                rel="noreferrer noopener"
              >
                查看官方原文 <ExternalLink size={12} aria-hidden="true" />
              </a>
            )}
          </div>
        </>
      )}
      {saveTarget && (
        <SaveFavoriteDialog
          target={saveTarget}
          onClose={() => setSaveTarget(null)}
          onSaved={(saved) => {
            setSavedChunk({ id: saved.id, folder_id: saved.folder_id })
            setSaveTarget(null)
          }}
        />
      )}
    </aside>
  )
}

function extractCodeChild(children: ReactNode): { className: string; text: string } | null {
  const child = Array.isArray(children) ? children[0] : children
  if (!isValidElement<{ className?: string; children?: ReactNode }>(child)) return null
  const className = typeof child.props.className === 'string' ? child.props.className : ''
  const raw = child.props.children
  const text =
    typeof raw === 'string'
      ? raw
      : Array.isArray(raw)
        ? raw.filter((item): item is string => typeof item === 'string').join('')
        : ''
  return { className, text }
}

type WidgetActions = {
  citations?: readonly ChatCitation[]
  onFollowUp?: (question: string) => void
  onSelectCitation?: (citation: ChatCitation) => void
}

// Keep the renderer identity stable when opening a source, so widget state survives.
const WidgetContext = createContext<WidgetActions & { delivered?: string }>({})

const reportedWidgetFailures = new Set<string>()

function reportWidgetFailure(kind: string | undefined, reason: string | undefined, length: number) {
  if (!kind || !reason) return
  const key = `${kind}|${reason}|${length}`
  if (reportedWidgetFailures.has(key)) return
  if (reportedWidgetFailures.size >= 100) reportedWidgetFailures.clear()
  reportedWidgetFailures.add(key)
  console.warn('[FinOracle widget] dropped', { kind, reason, rawLength: length })
}

export function ChatCardSkeleton({ kind }: { kind: string }) {
  const label = cardSkeletonLabel(kind)
  return (
    <div className="chat-card-skeleton" role="status" aria-live="polite" aria-label={label}>
      <span className="chat-card-skeleton-dot" aria-hidden="true" />
      <span className="chat-card-skeleton-label">{label}</span>
    </div>
  )
}

export function ChatToolPreviewCard({
  kind,
  spec,
}: {
  kind: 'ui:version-diff' | 'ui:calculator' | 'ui:deadline'
  spec: Record<string, unknown>
}) {
  const parsed = parseWidgetBlock(kind, JSON.stringify(spec))
  if (!parsed) return null
  return (
    <div className="chat-card-tool-preview" data-tool-preview={kind}>
      <div className="chat-card-tool-preview-badge">工具结果预览 · 正文生成中</div>
      <ChatWidgetBlock spec={parsed} />
    </div>
  )
}

function AnswerCodeBlock({ children, node }: { children?: ReactNode; node?: Element }) {
  const { delivered, ...actions } = useContext(WidgetContext)
  const code = extractCodeChild(children)
  const lang = code?.className
    .split(/\s+/)
    .find((token) => token.toLowerCase().startsWith('language-ui:'))
  if (!code || !lang) return <pre>{children}</pre>
  const parsed = parseWidgetBlockWithReason(lang, code.text)
  const spec = parsed.spec
  if (!spec) {
    reportWidgetFailure(parsed.kind, parsed.reason, code.text.length)
    return null
  }
  if (spec.type === 'calculator' || spec.type === 'deadline') {
    // Markdown also accepts unclosed, escaped and nested fences. Render only
    // the literal block emitted by delivery, never an increment or a lookalike.
    const pos = node?.position
    if (!delivered || !pos || pos.start.column !== 1) return null
    const raw = delivered.slice(pos.start.offset, pos.end.offset)
    if (raw !== '```ui:' + spec.type + '\n' + code.text + '```') return null
    if (spec.type === 'calculator' && hasMatchingCapitalTable(delivered, spec)) {
      return (
        <details className="chat-trial-details">
          <summary>调整资本数据，重新试算</summary>
          <ChatWidgetBlock key={code.text} spec={spec} {...actions} />
        </details>
      )
    }
  }
  return <ChatWidgetBlock key={code.text} spec={spec} {...actions} />
}

// Model drafts have no authority to introduce a citation, an interactive widget
// or a calculation. A completed checkpoint uses the separate answer path below.
export function DraftMarkdown({ text, caret }: { text: string; caret: boolean }) {
  const body = answerMarkdown(text, new Map(), undefined, '', caret, false)
  return <AnswerMarkdown body={body} draft />
}

function DraftCodeBlock({ children }: { children?: ReactNode }) {
  const code = extractCodeChild(children)
  if (!code) return null
  const uiLang = code.className
    .split(/\s+/)
    .find((token) => token.toLowerCase().startsWith('language-ui:'))
  if (uiLang) {
    const normalized = uiLang.toLowerCase()
    // Structural cards stream item-by-item; charts pause until complete JSON
    // closes, then render all at once before trailing prose continues below.
    const draftSpec =
      normalized === 'language-ui:chart'
        ? parseWidgetBlock(uiLang, code.text)
        : parsePartialWidgetBlock(uiLang, code.text)
    if (draftSpec) {
      return (
        <div className="chat-card-draft" data-draft-card={draftSpec.type}>
          <div className="chat-card-draft-badge">草稿预览 · 尚未核验</div>
          <div className="chat-card-draft-body" aria-disabled="true">
            <ChatWidgetBlock spec={draftSpec} />
          </div>
        </div>
      )
    }
    return <ChatCardSkeleton kind={uiLang} />
  }
  if (/language-json/i.test(code.className) || /^\s*[\[{]/.test(code.text)) return null
  return <pre>{children}</pre>
}

function AnswerMarkdown({
  body,
  draft,
  ...actions
}: WidgetActions & { body: ReturnType<typeof answerMarkdown>; draft?: boolean }) {
  return (
    <WidgetContext.Provider value={{ ...actions, delivered: body.delivered }}>
      <Markdown
        skipHtml
        disallowedElements={['img']}
        remarkPlugins={[remarkGfm, remarkMath]}
        rehypePlugins={[body.rehype, [rehypeKatex, { strict: false }]]}
        components={{
          a: ({ children }) => children,
          pre: draft ? DraftCodeBlock : AnswerCodeBlock,
        }}
      >
        {body.markdown}
      </Markdown>
    </WidgetContext.Provider>
  )
}

function CitationStrip({
  citations,
  selectedNumber,
  onSelect,
}: {
  citations: ChatCitation[]
  selectedNumber: number | undefined
  onSelect: (citation: ChatCitation) => void
}) {
  if (!citations.length) return null
  return (
    <div className="chat-citation-strip" role="region" aria-label="制度依据汇总">
      <div className="chat-citation-strip-label">制度依据（{citations.length}）</div>
      <div className="chat-citation-strip-items">
        {citations.map((citation) => {
          const active = selectedNumber === citation.number
          const loc =
            citation.kind === 'chunk'
              ? citation.article || citation.heading || citation.chapter
              : citation.version.document_number || citation.version.version_note || '版本时效'
          return (
            <button
              key={`${citation.kind}-${citation.number}`}
              type="button"
              className={`chat-citation-chip${active ? ' is-active' : ''}`}
              data-citation-link={citation.number}
              onClick={() => onSelect(citation)}
            >
              <span className="chat-citation-chip-num">[{citation.number}]</span>
              <span className="chat-citation-chip-title">{citation.document.title}</span>
              {loc && <span className="chat-citation-chip-loc">{loc}</span>}
              <ValidityTag status={citation.version.validity_status} />
            </button>
          )
        })}
      </div>
    </div>
  )
}

const evidenceLabels = {
  linked: '引用可追溯',
  needs_review: '依据待核对',
  insufficient: '依据不足',
} as const

type VerificationRowStatus = 'pass' | 'warn' | 'conflict' | 'info'

interface VerificationRow {
  dimension: string
  status: VerificationRowStatus
  summary: string
  citations: number[]
}

const VALIDITY_NOTE_PATTERN = /^\[(\d+)\]\s+(?:登记失效日为|登记生效日为|登记状态为)/
const UNCITED_PROSE_NOTE = '部分正文未标注制度引用，请单独核对。'

export function buildVerificationRows(
  citations: readonly ChatCitation[],
  citationMap: ReadonlyMap<number, ChatCitation>,
  review: ChatEvidenceReview | null,
  checks: readonly ChatAnswerCheck[],
  asOf: string | null,
  deterministic = false,
): VerificationRow[] {
  const rows: VerificationRow[] = []
  const refs = citations.map((citation) => citation.number)
  const validRefs = (numbers: readonly number[]) => numbers.filter((n) => citationMap.has(n))

  if (refs.length > 0) {
    rows.push({
      dimension: '来源访问',
      status: 'pass',
      summary: `交付时可访问 ${refs.length} 条已发布依据`,
      citations: refs,
    })

    const uncertainFromVersion = citations
      .filter((citation) => {
        const version = citation.version
        return (
          version.validity_status !== 'effective' ||
          version.effective_date === null ||
          (asOf !== null && version.effective_date > asOf) ||
          (asOf !== null && version.expiry_date != null && version.expiry_date <= asOf)
        )
      })
      .map((citation) => citation.number)
    const validityNoteRefs = (review?.notes ?? [])
      .map((note) => {
        const match = VALIDITY_NOTE_PATTERN.exec(note)
        return match ? Number(match[1]) : null
      })
      .filter((n): n is number => n !== null && citationMap.has(n))
    const uncertain = [...new Set([...uncertainFromVersion, ...validityNoteRefs])]

    rows.push({
      dimension: '制度时效',
      status: uncertain.length > 0 ? 'warn' : 'pass',
      summary:
        uncertain.length > 0
          ? '含历史、未生效或时效待确认的版本，请核对适用日期'
          : '所引版本均登记为有效，未发现日期冲突',
      citations: uncertain.length > 0 ? uncertain : refs,
    })

    const articles = citations
      .filter((citation) => citation.kind !== 'version' && citation.article)
      .map((citation) => citation.number)
    if (articles.length > 0) {
      rows.push({
        dimension: '条款定位',
        status: 'pass',
        summary: `已定位 ${articles.length} 条带条号的原文切片`,
        citations: articles,
      })
    }
  } else if (review?.state === 'insufficient') {
    rows.push({
      dimension: '来源访问',
      status: 'warn',
      summary: '本轮未取得可追溯的制度引用',
      citations: [],
    })
  }

  const checkDetails = new Set<string>()
  const mergedChecks = new Map<string, VerificationRow>()
  for (const check of checks) {
    if (check.state === 'not_applicable') continue
    checkDetails.add(check.detail)
    const status: VerificationRowStatus =
      check.state === 'verified'
        ? 'pass'
        : check.state === 'conflict'
          ? 'conflict'
          : check.state === 'insufficient'
            ? 'warn'
            : 'info'
    const key = `${check.subject}|${status}|${check.detail}`
    const existing = mergedChecks.get(key)
    const refsForCheck = validRefs(check.citations)
    if (existing) {
      existing.citations = [...new Set([...existing.citations, ...refsForCheck])]
      continue
    }
    const row: VerificationRow = {
      dimension: check.subject,
      status,
      summary: check.detail,
      citations: refsForCheck,
    }
    mergedChecks.set(key, row)
    rows.push(row)
  }

  const UNMATCHED_VALUE_NOTE =
    /^(?:\[(\d+)\]\s+)?“([^”]+)”(未匹配引用或测算结果，请核对数值或推算依据。)$/
  const groupedValueNotes = new Map<
    string,
    { values: string[]; citations: number[]; suffix: string; row: VerificationRow }
  >()
  for (const note of review?.notes ?? []) {
    if (refs.length > 0 && VALIDITY_NOTE_PATTERN.test(note)) continue
    if (checkDetails.has(note)) continue
    const match = UNMATCHED_VALUE_NOTE.exec(note)
    if (match) {
      const refNum = match[1] ? Number(match[1]) : null
      const validRef = refNum !== null && citationMap.has(refNum) ? refNum : null
      const groupKey = `${validRef ?? 'none'}|${match[3]}`
      const existing = groupedValueNotes.get(groupKey)
      if (existing) {
        if (!existing.values.includes(match[2])) existing.values.push(match[2])
        existing.row.summary = `${existing.values.map((v) => `“${v}”`).join('、')}${existing.suffix}`
        continue
      }
      const row: VerificationRow = {
        dimension: '核对提示',
        status: 'warn',
        summary: `“${match[2]}”${match[3]}`,
        citations: validRef !== null ? [validRef] : [],
      }
      groupedValueNotes.set(groupKey, {
        values: [match[2]],
        citations: row.citations,
        suffix: match[3],
        row,
      })
      rows.push(row)
      continue
    }
    rows.push({
      dimension: '核对提示',
      status: note === UNCITED_PROSE_NOTE ? 'info' : 'warn',
      summary: note,
      citations: [],
    })
  }

  if (rows.length === 0) return []

  rows.push({
    dimension: '语义一致性',
    status: 'info',
    summary: deterministic
      ? '核对范围见上方明细，具体业务适用性仍需结合原文确认'
      : '正文综合表述由大模型生成，关键合规结论请点击依据核对原文',
    citations: [],
  })
  return rows
}

// Both transfers use the delivered answer, never an edited simulation, checkbox
// state, or a subset of rows chosen for presentation.
export function answerForTransfer(outcome: ChatAnswerContent, completed: boolean) {
  const { answer, citations, evidence_review: review, checks, as_of: asOf } = outcome
  const lines = [stripWidgetBlocksForCopy(answer, completed).trim()]
  const warnings = new Set<string>()
  if (!completed) warnings.add('本轮回答未完成，仅保留已交付内容。')
  if (isChatEvidenceReview(review, citations)) {
    if (review.state !== 'linked') warnings.add(evidenceLabels[review.state])
    for (const note of review.notes) warnings.add(note)
  }
  if (isChatAnswerChecks(checks)) {
    for (const check of checks) {
      if (check.state === 'verified' || check.state === 'not_applicable') continue
      const refs = check.citations.filter((n) => citations.some((c) => c.number === n))
      warnings.delete(check.detail)
      warnings.add(`${check.subject}：${check.detail}${refs.map((n) => `[${n}]`).join('')}`)
    }
  }
  if (warnings.size) lines.push('', '## 核验提示', '', ...Array.from(warnings, (s) => `- ${s}`))
  if (citations.length) {
    lines.push('', '## 制度依据', '')
    if (isIsoDate(asOf)) lines.push(`核验基准日：${asOf}`, '')
    for (const c of citations) {
      const loc = c.kind !== 'version' ? c.article || c.heading || c.chapter : ''
      const version = c.version
      if (!c.document?.title || !version) {
        lines.push(`- [${c.number}] 引用信息不完整，请回到会话核对原文`)
        continue
      }
      const meta = [
        version.version_note,
        version.document_number,
        version.effective_date && `生效日 ${version.effective_date}`,
      ]
      if (version.expiry_date) meta.push(`失效日 ${version.expiry_date}`)
      if (version.validity_status !== 'effective') meta.push('请核对适用期间')
      lines.push(
        `- [${c.number}] 《${c.document.title}》${loc || ''}${meta
          .filter(Boolean)
          .map((tag) => ` · ${tag}`)
          .join('')}`,
      )
    }
  }
  return lines.join('\n')
}

/** 纯前端生成合规底稿 Markdown：问题、回答正文与制度依据列表。 */
function answerAsMarkdown(content: string, question?: string) {
  const lines = [
    '# FinOracle 合规底稿',
    '',
    `> 导出时间：${new Date().toLocaleString('zh-CN')}`,
    '',
  ]
  if (question) lines.push('## 问题', '', question, '')
  lines.push('## 回答', '', content, '')
  return lines.join('\n')
}

function downloadMarkdown(content: string, question?: string) {
  const blob = new Blob([answerAsMarkdown(content, question)], {
    type: 'text/markdown;charset=utf-8',
  })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  const stamp = new Date().toISOString().slice(0, 10)
  const topic = (question || '制度问答').replace(/[\\/:*?"<>|\s]+/g, '').slice(0, 24)
  link.href = url
  link.download = `FinOracle-${topic}-${stamp}.md`
  document.body.append(link)
  link.click()
  link.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

/** 只打印当前一轮问答；其余界面由 @media print 隐藏。 */
function printTurn(section: HTMLElement | null) {
  const turn = section?.closest<HTMLElement>('.chat-turn') ?? section
  if (!turn) return
  const root = document.documentElement
  turn.classList.add('print-target')
  root.classList.add('print-single')
  const cleanup = () => {
    turn.classList.remove('print-target')
    root.classList.remove('print-single')
    window.removeEventListener('afterprint', cleanup)
  }
  window.addEventListener('afterprint', cleanup)
  window.print()
}

/** 页边注联动：悬停任一引用时，正文角标、依据条与溯源面板同时高亮。直接改 class，避免重渲染正文。 */
function linkCitation(root: HTMLElement | null, number: string | null) {
  if (!root) return
  root.querySelectorAll('.is-linked').forEach((node) => node.classList.remove('is-linked'))
  if (!number) return
  root
    .querySelectorAll(`[data-citation-number="${number}"], [data-citation-link="${number}"]`)
    .forEach((node) => node.classList.add('is-linked'))
}

function citationNumberFrom(target: EventTarget | null) {
  if (!(target instanceof HTMLElement)) return null
  const node = target.closest<HTMLElement>('[data-citation-number], [data-citation-link]')
  return node?.dataset.citationNumber ?? node?.dataset.citationLink ?? null
}

function buildFollowUpSuggestions(citations: ChatCitation[]): string[] {
  if (!citations.length) return []
  const suggestions: string[] = []
  const first = citations[0]
  const docTitle = first.document.title
  if (first.kind !== 'version' && first.article) {
    suggestions.push(`查找与《${docTitle}》${first.article}相关的制度条文`)
  }
  suggestions.push(`根据《${docTitle}》生成一份合规自查清单`)
  const secondDoc = citations.find((c) => c.document.title !== docTitle)?.document.title
  if (secondDoc) {
    suggestions.push(`《${docTitle}》与《${secondDoc}》之间是什么关系？`)
  } else {
    suggestions.push(`《${docTitle}》是根据哪些上位法律制定的？`)
  }
  return suggestions.slice(0, 3)
}

export const ChatAnswer = memo(function ChatAnswer({
  outcome,
  question,
  live = false,
  completed,
  previewBody,
  favorite,
  onFollowUp,
}: {
  outcome: ChatAnswerContent
  question?: string
  live?: boolean
  completed: boolean
  previewBody?: ReactNode
  favorite?: {
    saved: boolean
    busy?: boolean
    onToggle: () => void
  }
  onFollowUp?: (question: string) => void
}) {
  const sourcePanelId = useId()
  const layout = useRef<HTMLElement>(null)
  const [selected, setSelected] = useState<ChatCitation | null>(null)
  const [showVerification, setShowVerification] = useState(false)
  const [showOriginal, setShowOriginal] = useState(false)
  const draft = live && !completed ? previewBody : undefined
  const canProject = live ? !completed && draft == null && isIsoDate(outcome.as_of) : completed
  const view = canProject ? verifiedView(outcome) : null
  const article = view?.kind === 'article' && !showOriginal ? view : null
  const citations = new Map(outcome.citations.map((citation) => [citation.number, citation]))
  const answer = answerMarkdown(
    outcome.answer,
    citations,
    selected?.number,
    sourcePanelId,
    live && !view,
    completed,
  )
  const review =
    !live && isChatEvidenceReview(outcome.evidence_review, outcome.citations)
      ? outcome.evidence_review
      : null
  const checks = !live && isChatAnswerChecks(outcome.checks) ? outcome.checks : []
  const asOf = !live && isIsoDate(outcome.as_of) ? outcome.as_of : null
  const verificationRows = !live
    ? buildVerificationRows(outcome.citations, citations, review, checks, asOf, !!view)
    : []
  const hasConflict = verificationRows.some((row) => row.status === 'conflict')
  const attention = verificationRows.filter(
    (row) => row.status === 'warn' || row.status === 'conflict',
  ).length
  const hasInfoNoteOnly =
    attention === 0 &&
    review?.state === 'needs_review' &&
    review.notes.length > 0 &&
    review.notes.every((note) => note === UNCITED_PROSE_NOTE)
  const needsAttention =
    !completed ||
    attention > 0 ||
    (review?.state === 'needs_review' && !hasInfoNoteOnly) ||
    review?.state === 'insufficient'
  const hasReport = verificationRows.length > 0
  const pillLabel = !completed
    ? `核验明细 · ${outcome.citations.length} 条依据 · 回答未完成`
    : attention
      ? `核验明细 · ${outcome.citations.length} 条依据 · ${attention} 项待核对`
      : hasInfoNoteOnly
        ? `核验明细 · ${outcome.citations.length} 条依据`
        : needsAttention && review
          ? `核验明细 · ${outcome.citations.length} 条依据 · ${evidenceLabels[review.state]}`
          : `来源已核对 · ${outcome.citations.length} 条依据`
  const followUps = !live && onFollowUp ? buildFollowUpSuggestions(outcome.citations) : []
  const transfer = !live ? answerForTransfer(outcome, completed) : ''

  return (
    <section
      ref={layout}
      className={`chat-answer-layout${selected ? ' chat-answer-with-source' : ''}`}
      aria-label="制度问答结果"
      onMouseOver={(event) => linkCitation(layout.current, citationNumberFrom(event.target))}
      onMouseLeave={() => linkCitation(layout.current, null)}
    >
      <div className="chat-answer">
        <div className="chat-answer-head">
          <div className="chat-answer-head-left">
            <span className="chat-answer-badge" aria-hidden="true">
              F
            </span>
            <h3>回答</h3>
            {live && (
              <span className="verification-pending">
                {view ? '本段来源已核对' : '生成中，尚未核验'}
              </span>
            )}
            {hasReport && (
              <button
                type="button"
                className={`confidence-pill${hasConflict ? ' confidence-low' : needsAttention ? ' confidence-medium' : ''}`}
                aria-expanded={showVerification}
                aria-label={pillLabel}
                onClick={() => setShowVerification((open) => !open)}
              >
                <ShieldCheck size={13} aria-hidden="true" />
                {pillLabel}
              </button>
            )}
          </div>
        </div>
        {hasReport && showVerification && (
          <div
            className="confidence-details confidence-panel"
            role="note"
            aria-label="答案依据与核验明细"
          >
            {(asOf || review) && (
              <div className="confidence-panel-head">
                <span>{asOf ? `核验基准日 ${asOf}` : '依据核对明细'}</span>
                {review && (
                  <span className={`confidence-panel-status is-${review.state}`}>
                    {evidenceLabels[review.state]}
                  </span>
                )}
              </div>
            )}
            <ul className="confidence-check-list">
              {verificationRows.map((item, idx) => (
                <li
                  key={`${item.dimension}-${idx}`}
                  className={`confidence-check-row is-${item.status}`}
                >
                  <span className="confidence-check-dim">{item.dimension}</span>
                  <span className="confidence-check-val">
                    <span>
                      {item.summary}
                      {item.citations.length > 0 &&
                        ' ' + item.citations.map((n) => `[${n}]`).join('')}
                    </span>
                    {item.status === 'pass' ? (
                      <CheckCircle2 size={13} aria-hidden="true" />
                    ) : item.status === 'warn' || item.status === 'conflict' ? (
                      <AlertTriangle size={13} aria-hidden="true" />
                    ) : (
                      <Info size={13} aria-hidden="true" />
                    )}
                  </span>
                </li>
              ))}
            </ul>
          </div>
        )}
        <div
          className={`chat-answer-body${view?.kind === 'decision' ? ' chat-decision' : ''}`}
          aria-live="polite"
          aria-busy={live}
          onClick={(event) => {
            if (!(event.target instanceof HTMLElement)) return
            const button = event.target.closest<HTMLButtonElement>('button[data-citation-number]')
            const citation = citations.get(Number(button?.dataset.citationNumber))
            if (citation) setSelected(citation)
          }}
        >
          {draft ??
            (article ? (
              <div className="chat-article-metrics">
                <p className="chat-article-source">
                  {article.heading} · {article.version}{' '}
                  <button
                    type="button"
                    className="chat-citation"
                    data-citation-number={article.number}
                    aria-label={`查看引用 ${article.number}`}
                    aria-expanded={selected?.number === article.number}
                    aria-controls={selected ? sourcePanelId : undefined}
                  >
                    {article.number}
                  </button>
                </p>
                {article.widget.type === 'metric-cards' && <p>{article.lead}</p>}
                <ChatWidgetBlock
                  key={outcome.answer}
                  spec={article.widget}
                  sourceQuote={{
                    label: `${article.heading} · ${article.version} [${article.number}]`,
                    live,
                  }}
                />
              </div>
            ) : (
              <AnswerMarkdown
                body={answer}
                citations={outcome.citations}
                onFollowUp={!live ? onFollowUp : undefined}
                onSelectCitation={
                  !live
                    ? (citation) =>
                        setSelected((prev) => (prev?.number === citation.number ? null : citation))
                    : undefined
                }
              />
            ))}
          {view?.kind === 'article' && (
            <button
              type="button"
              className="fav-action-btn chat-article-toggle"
              onClick={() => setShowOriginal((value) => !value)}
            >
              {showOriginal
                ? view.widget.type === 'checklist'
                  ? '按清单查看'
                  : '按指标查看'
                : '查看完整原文'}
            </button>
          )}
        </div>
        {!live && outcome.citations.length > 0 && (
          <CitationStrip
            citations={outcome.citations}
            selectedNumber={selected?.number}
            onSelect={(citation) =>
              setSelected((prev) => (prev?.number === citation.number ? null : citation))
            }
          />
        )}
        {!live && (
          <div className="chat-answer-actions" role="toolbar" aria-label="回答操作">
            <CopyButton text={transfer} label="复制回答" />
            {favorite && (
              <button
                type="button"
                className={`fav-action-btn${favorite.saved ? ' saved' : ''}`}
                disabled={favorite.busy}
                aria-pressed={favorite.saved}
                onClick={favorite.onToggle}
              >
                <Star
                  size={12}
                  fill={favorite.saved ? 'currentColor' : 'none'}
                  aria-hidden="true"
                />
                {favorite.saved ? '已收藏' : '收藏回答'}
              </button>
            )}
            <span className="chat-answer-actions-divider" aria-hidden="true" />
            <button
              type="button"
              className="fav-action-btn"
              onClick={() => downloadMarkdown(transfer, question)}
            >
              <Download size={12} aria-hidden="true" />
              导出 Markdown
            </button>
            <button
              type="button"
              className="fav-action-btn"
              onClick={() => printTurn(layout.current)}
            >
              <Printer size={12} aria-hidden="true" />
              打印底稿
            </button>
          </div>
        )}
        {!live && outcome.citations.length > 0 && (
          <RelationGraphPanel documentIds={citedDocumentIds(outcome.citations).slice(0, 50)} />
        )}
        {followUps.length > 0 && onFollowUp && (
          <div className="chat-followups" aria-label="继续探索">
            <span className="chat-followup-label">继续追问</span>
            <div className="chat-followup-list">
              {followUps.map((item) => (
                <button
                  key={item}
                  type="button"
                  className="chat-followup-chip"
                  onClick={() => onFollowUp(item)}
                >
                  <MessageSquarePlus size={12} aria-hidden="true" />
                  <span>{item}</span>
                </button>
              ))}
            </div>
          </div>
        )}
      </div>
      {selected && (
        <CitationPanel
          id={sourcePanelId}
          key={selected.number}
          citation={selected}
          close={() => setSelected(null)}
          onFollowUp={onFollowUp}
        />
      )}
    </section>
  )
})
