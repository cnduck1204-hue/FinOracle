import { useCallback, useEffect, useState } from 'react'

/** 界面偏好：主题与侧边栏收起状态，仅保存在本机 localStorage。 */
export type ThemePreference = 'light' | 'dark' | 'system'

const THEME_KEY = 'finoracle.theme'
const SIDEBAR_KEY = 'finoracle.sidebar-collapsed'
const THEME_EVENT = 'finoracle:theme'

function read(key: string) {
  try {
    return window.localStorage.getItem(key)
  } catch {
    return null
  }
}

function write(key: string, value: string) {
  try {
    window.localStorage.setItem(key, value)
  } catch {
    /* 隐私模式下忽略持久化失败 */
  }
}

function systemDark() {
  return typeof window.matchMedia === 'function'
    ? window.matchMedia('(prefers-color-scheme: dark)').matches
    : false
}

export function readThemePreference(): ThemePreference {
  const value = read(THEME_KEY)
  return value === 'light' || value === 'dark' ? value : 'system'
}

/** 把偏好解析为实际主题并写到 <html data-theme>；切换时短暂开启颜色过渡。 */
export function applyTheme(preference: ThemePreference, animate = false) {
  const root = document.documentElement
  const resolved = preference === 'system' ? (systemDark() ? 'dark' : 'light') : preference
  if (animate) {
    root.classList.add('theme-switching')
    window.setTimeout(() => root.classList.remove('theme-switching'), 260)
  }
  root.dataset.theme = resolved
  root.dataset.themePreference = preference
}

export function initTheme() {
  applyTheme(readThemePreference())
  if (typeof window.matchMedia !== 'function') return
  window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => {
    if (readThemePreference() === 'system') applyTheme('system', true)
  })
}

const themeOrder: ThemePreference[] = ['system', 'light', 'dark']
export const themeLabels: Record<ThemePreference, string> = {
  system: '跟随系统',
  light: '浅色',
  dark: '深色',
}

export function useThemePreference() {
  const [theme, setThemeState] = useState<ThemePreference>(readThemePreference)
  useEffect(() => {
    const sync = () => setThemeState(readThemePreference())
    window.addEventListener(THEME_EVENT, sync)
    return () => window.removeEventListener(THEME_EVENT, sync)
  }, [])
  const setTheme = useCallback((next: ThemePreference) => {
    write(THEME_KEY, next)
    applyTheme(next, true)
    window.dispatchEvent(new Event(THEME_EVENT))
  }, [])
  const cycleTheme = useCallback(() => {
    const current = readThemePreference()
    setTheme(themeOrder[(themeOrder.indexOf(current) + 1) % themeOrder.length])
  }, [setTheme])
  return { theme, setTheme, cycleTheme }
}

export function useSidebarCollapsed() {
  const [collapsed, setCollapsed] = useState(() => read(SIDEBAR_KEY) === '1')
  useEffect(() => {
    write(SIDEBAR_KEY, collapsed ? '1' : '0')
    document.documentElement.dataset.sidebar = collapsed ? 'collapsed' : 'expanded'
  }, [collapsed])
  const toggle = useCallback(() => setCollapsed((value) => !value), [])
  return { collapsed, toggle }
}
