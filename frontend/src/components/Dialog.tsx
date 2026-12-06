import { useEffect, useRef, type ReactNode } from 'react'
import { X } from 'lucide-react'

/** 模态对话框；使用原生 dialog，关闭后浏览器把焦点还给触发按钮。 */
export function Dialog({
  title,
  busy,
  onClose,
  children,
  wide,
  serifTitle,
  closeLabel = '关闭弹窗',
}: {
  title: string
  busy: boolean
  onClose: () => void
  children: ReactNode
  wide?: boolean
  serifTitle?: boolean
  closeLabel?: string
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const element = dialog.current
    if (!element) return
    element.showModal()
    const target = element.querySelector<HTMLElement>('[data-autofocus]')
    target?.focus({ preventScroll: true })
    return () => element.close()
  }, [])
  return (
    <dialog
      ref={dialog}
      className={`admin-confirm${wide ? ' dialog-wide' : ''}${serifTitle ? ' dialog-serif' : ''}`}
      aria-label={title}
      onCancel={(event) => {
        event.preventDefault()
        if (!busy) onClose()
      }}
    >
      <h2>{title}</h2>
      {children}
      <button
        type="button"
        className="icon-button dialog-close"
        aria-label={closeLabel}
        disabled={busy}
        onClick={onClose}
      >
        <X size={17} aria-hidden="true" />
      </button>
    </dialog>
  )
}
