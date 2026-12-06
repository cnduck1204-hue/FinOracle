import { useState, type FormEvent } from 'react'
import { LoaderCircle } from 'lucide-react'
import { useAuth } from '../auth/AuthProvider'
import { errorMessage } from '../lib/api'
import {
  CHUNKER_OPTIONS,
  OCR_OPTIONS,
  VALIDITY_LABELS,
  parseTagInput,
  type MetadataForm,
} from '../lib/ingestion'
import type { ParseOptions, ValidityStatus } from '../lib/types'
import { Dialog } from './Dialog'
import { Notice } from './Notice'
import { Select } from './Select'

const VALIDITY_VALUES = Object.keys(VALIDITY_LABELS) as ValidityStatus[]

export function Field({
  id,
  label,
  hint,
  value,
  onChange,
  type = 'text',
  required,
  maxLength = 255,
  placeholder,
}: {
  id: string
  label: string
  hint?: string
  value: string
  onChange: (value: string) => void
  type?: string
  required?: boolean
  maxLength?: number
  placeholder?: string
}) {
  return (
    <div className="ingest-field">
      <label htmlFor={id}>
        {label}
        {required && <em> 必填</em>}
      </label>
      <input
        id={id}
        type={type}
        value={value}
        required={required}
        maxLength={type === 'date' || type === 'number' ? undefined : maxLength}
        placeholder={placeholder}
        onChange={(event) => onChange(event.target.value)}
      />
      {hint && <small>{hint}</small>}
    </div>
  )
}

export function MetadataFields({
  idPrefix,
  value,
  onChange,
}: {
  idPrefix: string
  value: MetadataForm
  onChange: (value: MetadataForm) => void
}) {
  const bind = (key: keyof MetadataForm) => ({
    id: `${idPrefix}-${key}`,
    value: value[key],
    onChange: (next: string) => onChange({ ...value, [key]: next }),
  })
  return (
    <div className="ingest-grid">
      <Field {...bind('document_number')} label="文号" />
      <Field {...bind('version_note')} label="版本说明" placeholder="如：2023年第二次修订" />
      <Field {...bind('published_date')} label="发布日期" type="date" />
      <Field {...bind('effective_date')} label="生效日期" type="date" />
      <div className="ingest-field">
        <label htmlFor={`${idPrefix}-validity_status`}>时效状态</label>
        <Select
          id={`${idPrefix}-validity_status`}
          value={value.validity_status}
          options={VALIDITY_VALUES.map((status) => ({
            value: status,
            label: VALIDITY_LABELS[status],
          }))}
          onChange={(validity_status) => onChange({ ...value, validity_status })}
        />
        <small>未核实时保持“时效待核验”，不会显示为现行有效。</small>
      </div>
      <Field {...bind('validity_checked_at')} label="时效核查日期" type="date" />
      <Field {...bind('source_url')} label="发布依据网址" type="url" maxLength={2048} />
      <Field {...bind('download_url')} label="下载网址" type="url" maxLength={2048} />
      <Field
        {...bind('expected_articles')}
        label="应有条数"
        type="number"
        hint="用于校对切片数量，可不填。"
      />
    </div>
  )
}

export function ParseOptionFields({
  idPrefix,
  value,
  onChange,
}: {
  idPrefix: string
  value: ParseOptions
  onChange: (value: ParseOptions) => void
}) {
  return (
    <div className="ingest-grid">
      <div className="ingest-field">
        <label htmlFor={`${idPrefix}-ocr`}>OCR 方式</label>
        <Select
          id={`${idPrefix}-ocr`}
          value={value.ocr}
          options={OCR_OPTIONS.map((option) => ({
            value: option.value,
            label: option.label,
          }))}
          onChange={(ocr) => onChange({ ...value, ocr })}
        />
      </div>
      <div className="ingest-field">
        <label htmlFor={`${idPrefix}-chunker`}>切片方式</label>
        <Select
          id={`${idPrefix}-chunker`}
          value={value.chunker}
          options={CHUNKER_OPTIONS.map((option) => ({
            value: option.value,
            label: option.label,
          }))}
          onChange={(chunker) => onChange({ ...value, chunker })}
        />
      </div>
      <Field
        id={`${idPrefix}-max`}
        label="单个切片最大字数"
        type="number"
        value={String(value.max_chunk_chars)}
        onChange={(next) => onChange({ ...value, max_chunk_chars: Number(next) })}
      />
      <Field
        id={`${idPrefix}-overlap`}
        label="按长度切片的重叠字数"
        type="number"
        value={String(value.chunk_overlap)}
        onChange={(next) => onChange({ ...value, chunk_overlap: Number(next) })}
      />
    </div>
  )
}

export type EditableDocument = {
  id: string
  title: string
  issuer: string | null
  category?: string | null
  tags?: string[]
}

export function EditDocumentDialog({
  document,
  title: dialogTitle = '编辑制度信息与标签',
  onClose,
  onSaved,
}: {
  document: EditableDocument
  title?: string
  onClose: () => void
  onSaved: () => void
}) {
  const { client } = useAuth()
  const [title, setTitle] = useState(document.title)
  const [issuer, setIssuer] = useState(document.issuer ?? '')
  const [category, setCategory] = useState(document.category ?? '')
  const [tagsText, setTagsText] = useState((document.tags ?? []).join(', '))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)

  async function save(event: FormEvent) {
    event.preventDefault()
    if (!title.trim() || busy) return
    setBusy(true)
    setError(null)
    try {
      await client.updateDocument(document.id, {
        title: title.trim(),
        issuer: issuer.trim() || null,
        category: category.trim() || null,
        tags: parseTagInput(tagsText),
      })
      onSaved()
    } catch (caught) {
      setError(caught)
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog title={dialogTitle} busy={busy} onClose={onClose}>
      <form className="auth-form" onSubmit={(event) => void save(event)}>
        <Field id="doc-edit-title" label="制度标题" required value={title} onChange={setTitle} />
        <Field id="doc-edit-issuer" label="发文机构" value={issuer} onChange={setIssuer} />
        <Field
          id="doc-edit-category"
          label="主题分类"
          placeholder="例如：银行监管、证券法规、保险制度"
          value={category}
          onChange={setCategory}
        />
        <Field
          id="doc-edit-tags"
          label="知识点标签（逗号分隔）"
          placeholder="例如：资本充足率, 投资者适当性"
          value={tagsText}
          onChange={setTagsText}
        />
        {Boolean(error) && (
          <Notice kind="error" error={error}>
            {errorMessage(error)}
          </Notice>
        )}
        <div className="profile-actions">
          <button type="button" className="btn" disabled={busy} onClick={onClose}>
            取消
          </button>
          <button className="btn btn-primary" type="submit" disabled={busy || !title.trim()}>
            {busy && <LoaderCircle size={14} className="spinner" />}
            保存
          </button>
        </div>
      </form>
    </Dialog>
  )
}
