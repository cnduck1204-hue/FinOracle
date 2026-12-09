import { useEffect, useMemo, useRef, useState, type ComponentType } from 'react'
import { CornerDownLeft, Search } from 'lucide-react'

export type PaletteCommand = {
  id: string
  label: string
  group: string
  icon: ComponentType<{ size?: number; strokeWidth?: number; 'aria-hidden'?: boolean | 'true' }>
  keywords?: string
  hint?: string
  disabled?: boolean
  run: () => void
}

/** 轻量命令面板（⌘K / Ctrl+K）：原生 dialog + 键盘导航，无第三方依赖。 */
export function CommandPalette({
  commands,
  onClose,
}: {
  commands: PaletteCommand[]
  onClose: () => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const list = useRef<HTMLUListElement>(null)
  const [query, setQuery] = useState('')
  const [cursor, setCursor] = useState(0)

  useEffect(() => {
    const element = dialog.current
    if (!element) return
    if (typeof element.showModal === 'function') element.showModal()
    return () => element.close?.()
  }, [])

  const results = useMemo(() => {
    const needle = query.trim().toLowerCase()
    const enabled = commands.filter((command) => !command.disabled)
    if (!needle) return enabled
    return enabled.filter((command) =>
      `${command.label} ${command.group} ${command.keywords ?? ''}`.toLowerCase().includes(needle),
    )
  }, [commands, query])

  const active = Math.min(cursor, Math.max(results.length - 1, 0))

  useEffect(() => {
    list.current
      ?.querySelector<HTMLElement>(`[data-index="${active}"]`)
      ?.scrollIntoView?.({ block: 'nearest' })
  }, [active])

  const execute = (command?: PaletteCommand) => {
    if (!command) return
    onClose()
    command.run()
  }

  return (
    <dialog
      ref={dialog}
      className="command-palette"
      aria-label="命令面板"
      onCancel={(event) => {
        event.preventDefault()
        onClose()
      }}
      onClick={(event) => {
        if (event.target === dialog.current) onClose()
      }}
    >
      <div className="command-palette-search">
        <Search size={16} aria-hidden="true" />
        <input
          autoFocus
          value={query}
          placeholder="跳转页面或执行操作…"
          aria-label="搜索命令"
          role="combobox"
          aria-expanded="true"
          aria-controls="command-palette-list"
          aria-activedescendant={results[active] ? `command-${results[active].id}` : undefined}
          onChange={(event) => {
            setQuery(event.target.value)
            setCursor(0)
          }}
          onKeyDown={(event) => {
            if (event.key === 'ArrowDown') {
              event.preventDefault()
              setCursor((active + 1) % Math.max(results.length, 1))
            } else if (event.key === 'ArrowUp') {
              event.preventDefault()
              setCursor((active - 1 + results.length) % Math.max(results.length, 1))
            } else if (event.key === 'Enter') {
              event.preventDefault()
              execute(results[active])
            }
          }}
        />
        <kbd>Esc</kbd>
      </div>
      <ul ref={list} id="command-palette-list" className="command-palette-list" role="listbox">
        {results.length === 0 && <li className="command-palette-empty">没有匹配的命令</li>}
        {results.map((command, index) => {
          const Icon = command.icon
          const showGroup = index === 0 || results[index - 1].group !== command.group
          return (
            <li key={command.id} role="presentation">
              {showGroup && <div className="command-palette-group">{command.group}</div>}
              <div
                id={`command-${command.id}`}
                role="option"
                aria-selected={index === active}
                data-index={index}
                className="command-palette-item"
                onMouseMove={() => index !== active && setCursor(index)}
                onClick={() => execute(command)}
              >
                <Icon size={15} strokeWidth={1.75} aria-hidden="true" />
                <span>{command.label}</span>
                {command.hint && <small>{command.hint}</small>}
                {index === active && <CornerDownLeft size={13} aria-hidden="true" />}
              </div>
            </li>
          )
        })}
      </ul>
    </dialog>
  )
}
