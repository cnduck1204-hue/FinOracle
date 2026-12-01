import { useEffect, useState, type FormEvent } from 'react'
import { Search } from 'lucide-react'
import { useSearchParams } from 'react-router-dom'
import { useAuth } from '../auth/AuthProvider'
import { LibraryGraphView } from '../components/LibraryGraphView'
import { Select } from '../components/Select'
import { VALIDITY_LABELS } from '../lib/ingestion'
import type { ValidityStatus } from '../lib/types'
import { useResource } from '../lib/useResource'

/** 全景：按分类、效力状态与关键词看整个制度库的关系网络。 */
export function GraphPage() {
  const { client } = useAuth()
  const [params, setParams] = useSearchParams()
  const q = params.get('q') ?? ''
  const category = params.get('category') ?? ''
  const validity = (params.get('validity_status') ?? '') as ValidityStatus | ''
  const hideRepealed = params.get('include_repealed') === 'false'
  const [text, setText] = useState(q)
  const facets = useResource(() => client.getLibraryFacets(), [client])

  useEffect(() => {
    setText(q)
  }, [q])

  function update(patch: Record<string, string | null>) {
    const next = new URLSearchParams(params)
    for (const [key, value] of Object.entries(patch)) {
      if (value) next.set(key, value)
      else next.delete(key)
    }
    setParams(next)
  }

  function submit(event: FormEvent) {
    event.preventDefault()
    update({ q: text.trim() || null })
  }

  return (
    <>
      <header className="page-heading">
        <div className="page-heading-text">
          <span className="page-kicker">Knowledge Graph</span>
          <h1>制度关系图谱</h1>
          <p>
            制度之间的引用、依据、修订与废止关系，由系统从条文中识别，每条关系都能追到原文。
            实线表示条文写明的关系，点线是按内容相近推断的。
          </p>
        </div>
      </header>

      <section className="lib-filters-card" aria-label="关系图筛选">
        <form className="lib-search-row" onSubmit={submit}>
          <div className="input-wrap lib-search-input">
            <Search size={15} aria-hidden="true" />
            <input
              type="search"
              value={text}
              maxLength={255}
              aria-label="搜索制度"
              placeholder="搜索制度标题、文号、发文机构或标签…"
              onChange={(event) => setText(event.target.value)}
            />
          </div>
          <Select
            id="graph-validity"
            value={validity}
            options={[
              { value: '', label: '全部效力状态' },
              ...Object.entries(VALIDITY_LABELS).map(([value, label]) => ({ value, label })),
            ]}
            onChange={(value) => update({ validity_status: value || null })}
          />
          <label className="lib-toggle">
            <input
              type="checkbox"
              checked={hideRepealed}
              onChange={(event) =>
                update({ include_repealed: event.target.checked ? 'false' : null })
              }
            />
            <span>过滤已废止</span>
          </label>
          <button type="submit" className="btn btn-primary btn-sm">
            筛选
          </button>
          {(q || category || validity || hideRepealed) && (
            <button
              type="button"
              className="text-button text-button-muted"
              onClick={() => setParams({})}
            >
              重置
            </button>
          )}
        </form>

        {facets.data && facets.data.categories.length > 0 && (
          <div className="lib-facet-row" role="group" aria-label="按主题分类筛选">
            <span className="lib-facet-label">分类</span>
            <button
              type="button"
              className={`lib-chip${!category ? ' active' : ''}`}
              onClick={() => update({ category: null })}
            >
              全部
            </button>
            {facets.data.categories.map((item) => (
              <button
                key={item.name}
                type="button"
                className={`lib-chip${category === item.name ? ' active' : ''}`}
                onClick={() => update({ category: category === item.name ? null : item.name })}
              >
                {item.name}
                <small>{item.count}</small>
              </button>
            ))}
          </div>
        )}
      </section>

      <LibraryGraphView filters={{ q, category, tag: '', validity, hideRepealed }} />
    </>
  )
}
