import { useEffect, useState } from 'react'
import { Check, Copy } from 'lucide-react'

export function CopyButton({
  text,
  label = '复制',
  copiedLabel = '已复制',
  ariaLabel,
  iconOnly = false,
  className,
}: {
  text: string
  label?: string
  copiedLabel?: string
  ariaLabel?: string
  iconOnly?: boolean
  className?: string
}) {
  const [copied, setCopied] = useState(false)

  useEffect(() => {
    if (!copied) return
    const timer = window.setTimeout(() => setCopied(false), 1800)
    return () => window.clearTimeout(timer)
  }, [copied])

  async function handleCopy() {
    try {
      await navigator.clipboard.writeText(text)
      setCopied(true)
    } catch {
      // Clipboard API unavailable in restricted contexts.
    }
  }

  return (
    <button
      type="button"
      className={className ?? (iconOnly ? 'icon-button' : 'fav-action-btn')}
      aria-label={ariaLabel ?? (copied ? copiedLabel : label)}
      title={copied ? copiedLabel : label}
      onClick={() => void handleCopy()}
    >
      {copied ? (
        <Check size={iconOnly ? 14 : 12} aria-hidden="true" />
      ) : (
        <Copy size={iconOnly ? 14 : 12} aria-hidden="true" />
      )}
      {!iconOnly && (copied ? copiedLabel : label)}
    </button>
  )
}
