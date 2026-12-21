import { memo, useSyncExternalStore } from 'react'
import { DraftMarkdown } from './ChatAnswer'
import './ChatPreview.css'

// One source per model attempt. Receive all bytes immediately; only this small
// subtree subscribes, so tokens don't invalidate every earlier answer. The first
// paint reads the current prefix directly, subsequent bursts share a paint.
export function createChatPreview(first: string) {
  let text = first
  let frame: number | undefined
  const listeners = new Set<() => void>()
  return {
    read: () => text,
    append(delta: string) {
      text += delta
      if (frame !== undefined || !listeners.size) return
      frame = requestAnimationFrame(() => {
        frame = undefined
        listeners.forEach((notify) => notify())
      })
    },
    subscribe(notify: () => void) {
      listeners.add(notify)
      return () => {
        listeners.delete(notify)
        if (!listeners.size && frame !== undefined) {
          cancelAnimationFrame(frame)
          frame = undefined
        }
      }
    },
  }
}

export type ChatPreviewSource = ReturnType<typeof createChatPreview>

// Blank lines are not a safe boundary inside fences, formulae, lists, raw HTML
// or reference definitions. Fall back to the same restricted Markdown renderer.
export function previewBlocks(text: string) {
  return /[`~$<\\\r]|^(?:[ \t]|>|[-+*]\s|\d+[.)]\s|\[[^\]\n]+\]:)/m.test(text)
    ? [text]
    : text.split(/\n{2,}/).filter(Boolean)
}

export function isPlainPreview(text: string) {
  return (
    !text.endsWith(' ') &&
    /^[\p{L}\p{N}，、。；：！？（）《》“”‘’％% .]+$/u.test(text) &&
    !/^(?:\s|\d+\.(?:\s|$)|数据缺口|资料缺口|信息缺口|部分问题暂缺少可核对的制度依据)/.test(text)
  )
}

const PreviewBlock = memo(function PreviewBlock({ text, caret }: { text: string; caret: boolean }) {
  if (!isPlainPreview(text)) return <DraftMarkdown text={text} caret={caret} />
  return (
    <p>
      {text}
      {caret && <span className="chat-reply-caret" aria-hidden="true" />}
    </p>
  )
})

export function ChatPreview({ source }: { source: ChatPreviewSource }) {
  const text = useSyncExternalStore(source.subscribe, source.read, source.read)
  const blocks = previewBlocks(text)
  return blocks.map((block, i) => (
    <PreviewBlock key={i} text={block} caret={i === blocks.length - 1} />
  ))
}
