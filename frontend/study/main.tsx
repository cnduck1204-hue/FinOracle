import { useEffect, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { flushSync } from 'react-dom'
import { MemoryRouter } from 'react-router-dom'
import { Brand } from '../src/components/Brand'
import { ChatAnswer } from '../src/components/ChatAnswer'
import { cases, failures, modes, items, plan } from './cases'
import '@fontsource-variable/saira/standard.css'
import '../src/styles/tokens.css'
import '../src/styles/base.css'
import '../src/styles/layout.css'
import '../src/styles/pages.css'
import '../src/styles/graph.css'
import '../src/styles/motion.css'
import './study.css'

const search = new URLSearchParams(location.search)
const mode = modes.find((m) => m === search.get('mode')) ?? 'D'
const id = cases.find((c) => c === search.get('case')) ?? 'MIN'
const fault = failures.find((c) => c === search.get('fault')) ?? 'ok'
const narrow = search.has('narrow')
const blind = search.has('blind')
const labels = ['正常交付', 'JSON 截断', '缺少一项', '数值冲突', '版本错配', '交付中断', '未选指标']
const href = (patch: Record<string, string>) => {
  const params = new URLSearchParams(search)
  for (const [k, v] of Object.entries(patch)) params.set(k, v)
  return '?' + params.toString()
}
const afterPaint = () =>
  new Promise<void>((resolve) =>
    requestAnimationFrame(() => requestAnimationFrame(() => resolve())),
  )

function visible(node: Element | null) {
  if (!node || !node.checkVisibility()) return false
  const r = node.getBoundingClientRect()
  return (
    r.height > 0 &&
    r.width > 0 &&
    r.top >= 0 &&
    r.left >= 0 &&
    r.bottom <= innerHeight &&
    r.right <= innerWidth
  )
}
function Answer() {
  const [plain, setPlain] = useState(false)
  const [phase, setPhase] = useState<'reset' | 'paragraph' | 'done'>('done')
  const [times, setTimes] = useState<Record<string, number | null> | null>(null)
  const area = useRef<HTMLElement>(null)
  const result = plan(id, mode, fault, plain)
  const live = phase === 'paragraph'
  const active = live ? result.paragraph : result.final
  const isInterrupted = result.notice.startsWith('交付中断')
  // Observe only the current turn. A focused reference is discoverable on a phone
  // even when the unmodified source panel is below the fold.
  useEffect(() => {
    const root = area.current!
    if (mode !== 'D') return
    let anchor: HTMLElement | null = null
    const remember = (event: MouseEvent) => {
      const button = (event.target as Element).closest<HTMLElement>(
        '[data-citation-number],button[data-citation-link]',
      )
      if (button) anchor = button
    }
    const observer = new MutationObserver((records) => {
      for (const record of records) {
        for (const node of record.addedNodes) {
          if (node instanceof HTMLElement && node.matches('aside.chat-source')) {
            node.tabIndex = -1
            node.focus({ preventScroll: true })
            node.scrollIntoView({ block: 'nearest' })
          }
        }
        for (const node of record.removedNodes) {
          if (
            node instanceof HTMLElement &&
            node.matches('aside.chat-source') &&
            !root.querySelector('aside.chat-source')
          )
            anchor?.focus()
        }
      }
    })
    root.addEventListener('click', remember, true)
    observer.observe(root, { subtree: true, childList: true })
    return () => {
      observer.disconnect()
      root.removeEventListener('click', remember, true)
    }
  }, [])
  async function measure() {
    // Synthetic, checkpointed delivery: submit, paint an empty turn, one complete
    // paragraph, then done. No preview, no transport, no artificial service delays.
    const t0 = performance.now(),
      now = () => Math.round((performance.now() - t0) * 10) / 10
    const stamp: Record<string, number | null> = {
      delta: null,
      preview: null,
      paragraph: null,
      visible: null,
      useful: null,
      widget: null,
      done: null,
      terminal: null,
    }
    flushSync(() => {
      setTimes(null)
      setPhase('reset')
    })
    await afterPaint()
    const read = () => {
      const body = area.current!.querySelector('.chat-answer-body')
      if (!body) return
      if (visible(body.firstElementChild)) stamp.visible ??= now()
      const rows = [...body.querySelectorAll('tr:has(td),li,.chat-metric-card')]
      const bound = items.every(
        ({ label, value }, i) =>
          visible(rows[i]) &&
          rows[i]?.textContent?.replace(/\s/g, '').startsWith(label) &&
          rows[i].textContent!.replace(/\s/g, '').endsWith(value.slice(2)) &&
          /≥|不得低于/.test(rows[i].textContent!),
      )
      if (
        result.metric &&
        bound &&
        visible(body.querySelector('button[data-citation-number="1"]')) &&
        visible(body.lastElementChild)
      ) {
        stamp.useful ??= now()
        if (visible(body.querySelector('.chat-widget-metrics'))) stamp.widget ??= now()
      }
    }
    stamp.paragraph = now()
    flushSync(() => setPhase('paragraph'))
    await afterPaint()
    read()
    stamp.done = now()
    flushSync(() => setPhase('done'))
    await afterPaint()
    read()
    if (visible(area.current!.querySelector('.chat-answer-actions'))) stamp.terminal = now()
    setTimes(stamp)
  }
  return (
    <main className={`study mode-${mode}`}>
      <header>
        <Brand compact />
        <span>制度问答　/　离线样本</span>
      </header>
      <article className="chat-turn" ref={area}>
        {id === 'FOLLOW' && (
          <details>
            <summary>上轮问答</summary>
            <p>{plan('MIN', mode).question}</p>
            <ChatAnswer completed outcome={plan('MIN', mode).final} />
          </details>
        )}
        <div className="chat-turn-question">
          <p className="chat-turn-question-text">{result.question}</p>
        </div>
        <div className="chat-turn-assistant">
          {result.notice && (
            <p role="status" className="study-notice">
              {result.notice}
            </p>
          )}
          {phase !== 'reset' && (
            <ChatAnswer
              outcome={active}
              question={result.question}
              live={live}
              completed={!live && !isInterrupted}
            />
          )}
        </div>
      </article>
      {!blind && (
        <footer aria-label="回放实验">
          <nav aria-label="表达方案">
            {modes.map((m) => (
              <a
                key={m}
                aria-current={mode === m ? 'page' : undefined}
                href={href({ mode: m, fault: 'ok' })}
              >
                {m}
              </a>
            ))}
          </nav>
          <select
            aria-label="样本"
            value={id}
            onChange={(e) => location.assign(href({ case: e.target.value, fault: 'ok' }))}
          >
            {cases.map((c) => (
              <option key={c}>{c}</option>
            ))}
          </select>
          {result.metric && (mode === 'C' || mode === 'D') && (
            <select
              aria-label="故障注入"
              value={fault}
              onChange={(e) => location.assign(href({ fault: e.target.value }))}
            >
              {failures.map((f, i) => (
                <option value={f} key={f}>
                  {labels[i]}
                </option>
              ))}
            </select>
          )}
          {result.metric && mode === 'D' && fault === 'ok' && (
            <button disabled={phase !== 'done'} onClick={() => setPlain(!plain)}>
              {plain ? '按指标查看' : '改看文字'}
            </button>
          )}
          {result.metric && fault === 'ok' && (
            <button disabled={phase !== 'done'} onClick={measure}>
              回放计时
            </button>
          )}
          {times && (
            <output>
              双帧采样（毫秒） <br />
              {JSON.stringify(times)}
            </output>
          )}
        </footer>
      )}
    </main>
  )
}
// Blind contact sheet: reproduce the same viewports. Crop chrome, never reflow
// desktop as mobile. The unscaled, interactive views use ?mode= and &narrow.
function Gallery() {
  return (
    <div className="sheets">
      {['B', 'D', 'A'].map((option, i) => (
        <section key={option} inert>
          <strong>{i + 1}</strong>
          <div>
            <iframe
              title={`桌面 ${i + 1}`}
              width="904"
              height="960"
              src={`?mode=${option}&blind`}
            />
          </div>
          <div>
            <iframe
              title={`窄屏 ${i + 1}`}
              width="375"
              height="812"
              src={`?mode=${option}&blind`}
            />
          </div>
        </section>
      ))}
    </div>
  )
}
const params = new URLSearchParams(search)
params.delete('narrow')
createRoot(document.getElementById('root')!).render(
  search.has('gallery') ? (
    <Gallery />
  ) : narrow ? (
    <iframe title="窄屏样本" width="375" height="812" src={`?${params}`} />
  ) : (
    <MemoryRouter>
      <Answer />
    </MemoryRouter>
  ),
)
