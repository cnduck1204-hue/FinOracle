import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import {
  Bookmark,
  BookOpen,
  ChevronRight,
  Command,
  GitCompareArrows,
  Globe,
  History,
  ListChecks,
  Menu,
  MessageSquare,
  Monitor,
  Moon,
  Network,
  PanelLeftClose,
  PanelLeftOpen,
  Plus,
  Search,
  Sun,
  UserRound,
  UsersRound,
  X,
} from 'lucide-react'
import { Link, NavLink, useNavigate } from 'react-router-dom'
import { useAuth } from '../auth/AuthProvider'
import { themeLabels, useSidebarCollapsed, useThemePreference } from '../lib/preferences'
import { BackendStatus } from './BackendStatus'
import { Brand } from './Brand'
import { CommandPalette, type PaletteCommand } from './CommandPalette'
import { Notice } from './Notice'

const themeIcons = { system: Monitor, light: Sun, dark: Moon }
const isMac = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform)

const primaryLinks = [
  { path: '/search', label: '全文检索', icon: Search },
  { path: '/library', label: '制度库', icon: BookOpen },
  { path: '/favorites', label: '我的收藏', icon: Bookmark },
  { path: '/graph', label: '关系图谱', icon: Network },
]

const adminLinks = [
  { path: '/admin/imports', label: '导入任务', icon: ListChecks },
  { path: '/admin/users', label: '用户管理', icon: UsersRound },
  { path: '/admin/graph', label: '关系复核', icon: GitCompareArrows },
  { path: '/admin/crawler', label: '增量采集', icon: Globe },
]

type WorkspaceLayout = {
  isWorkspace?: boolean
  toolbar?: { title: ReactNode; actions: ReactNode }
  sessions: (closeMenu: () => void) => ReactNode
  onNewSession: () => void
  sessionControlsDisabled: boolean
}

export function AppLayout({
  children,
  workspace: { isWorkspace, toolbar, sessions, onNewSession, sessionControlsDisabled },
}: {
  children: ReactNode
  workspace: WorkspaceLayout
}) {
  const { user, notice, connectionWarning } = useAuth()
  const [menuOpen, setMenuOpen] = useState(false)
  const closeMenu = () => setMenuOpen(false)
  const navigation = useRef<HTMLElement>(null)
  const navigate = useNavigate()
  const { collapsed, toggle: toggleSidebar } = useSidebarCollapsed()
  const { theme, setTheme, cycleTheme } = useThemePreference()
  const [paletteOpen, setPaletteOpen] = useState(false)
  const ThemeIcon = themeIcons[theme]

  useEffect(() => {
    const open = (event: KeyboardEvent) => {
      if (event.key.toLowerCase() !== 'k' || !(event.metaKey || event.ctrlKey)) return
      if (!paletteOpen && document.querySelector('dialog[open]')) return
      event.preventDefault()
      setPaletteOpen((value) => !value)
    }
    document.addEventListener('keydown', open)
    return () => document.removeEventListener('keydown', open)
  }, [paletteOpen])

  const commands = useMemo<PaletteCommand[]>(() => {
    const go = (path: string) => () => navigate(path)
    const pages: PaletteCommand[] = [
      {
        id: 'nav-chat',
        group: '页面',
        label: '问答工作台',
        icon: MessageSquare,
        run: go('/chat'),
        keywords: 'chat',
      },
      ...primaryLinks.map(({ path, label, icon }) => ({
        id: `nav-${path}`,
        group: '页面',
        label,
        icon,
        keywords: path,
        run: go(path),
      })),
      {
        id: 'nav-history',
        group: '页面',
        label: '全部会话',
        icon: History,
        run: go('/history'),
        keywords: 'history',
        disabled: !user,
      },
      {
        id: 'nav-account',
        group: '页面',
        label: '我的账号',
        icon: UserRound,
        run: go('/account'),
        keywords: 'account',
        disabled: !user,
      },
      ...adminLinks.map(({ path, label, icon }) => ({
        id: `nav-${path}`,
        group: '知识治理',
        label,
        icon,
        keywords: path,
        disabled: user?.role !== 'admin',
        run: go(path),
      })),
    ]
    const actions: PaletteCommand[] = [
      {
        id: 'new-session',
        group: '操作',
        label: '新会话',
        icon: Plus,
        keywords: 'new',
        disabled: sessionControlsDisabled,
        run: onNewSession,
      },
      {
        id: 'toggle-sidebar',
        group: '操作',
        label: collapsed ? '展开侧边栏' : '收起侧边栏',
        icon: collapsed ? PanelLeftOpen : PanelLeftClose,
        keywords: 'sidebar',
        run: toggleSidebar,
      },
      ...(['system', 'light', 'dark'] as const).map((value) => ({
        id: `theme-${value}`,
        group: '外观',
        label: `主题：${themeLabels[value]}`,
        icon: themeIcons[value],
        keywords: `theme ${value}`,
        hint: theme === value ? '当前' : undefined,
        run: () => setTheme(value),
      })),
    ]
    return [...pages, ...actions]
  }, [
    navigate,
    user,
    sessionControlsDisabled,
    onNewSession,
    collapsed,
    toggleSidebar,
    theme,
    setTheme,
  ])
  useEffect(() => {
    if (!menuOpen) return
    const previousFocus = document.activeElement as HTMLElement | null
    const previousOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    navigation.current?.querySelector<HTMLAnchorElement>('a')?.focus()
    const close = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !document.querySelector('dialog[open], :is(:popover-open)')) {
        setMenuOpen(false)
      }
    }
    document.addEventListener('keydown', close)
    return () => {
      document.body.style.overflow = previousOverflow
      document.removeEventListener('keydown', close)
      previousFocus?.focus({ preventScroll: true })
    }
  }, [menuOpen])

  useEffect(() => {
    const media = window.matchMedia('(max-width: 900px)')
    const resized = () => {
      if (!media.matches) setMenuOpen(false)
    }
    media.addEventListener('change', resized)
    return () => media.removeEventListener('change', resized)
  }, [])

  const warning = user ? connectionWarning : notice
  return (
    <>
      <a className="skip-link" href="#main-content">
        跳到主要内容
      </a>
      {menuOpen && (
        <button className="sidebar-backdrop" aria-label="关闭导航" onClick={closeMenu} />
      )}
      <aside
        ref={navigation}
        className={`sidebar ${menuOpen ? 'sidebar-open' : ''}${collapsed ? ' sidebar-collapsed' : ''}`}
        aria-label="主导航"
        id="main-navigation"
      >
        <div className="sidebar-brand">
          <Link to="/chat" className="sidebar-brand-link" onClick={closeMenu}>
            <Brand compact />
          </Link>
          <button
            type="button"
            className="icon-button sidebar-collapse-toggle"
            aria-label={collapsed ? '展开侧边栏' : '收起侧边栏'}
            aria-pressed={collapsed}
            title={collapsed ? '展开侧边栏' : '收起侧边栏'}
            onClick={toggleSidebar}
          >
            {collapsed ? (
              <PanelLeftOpen size={16} strokeWidth={1.75} aria-hidden="true" />
            ) : (
              <PanelLeftClose size={16} strokeWidth={1.75} aria-hidden="true" />
            )}
          </button>
          <button
            type="button"
            className="icon-button sidebar-close"
            aria-label="关闭导航"
            onClick={closeMenu}
          >
            <X size={17} aria-hidden="true" />
          </button>
        </div>
        <div className="nav-scroll">
          <nav className="nav-list">
            <button
              className="btn nav-new-session"
              type="button"
              disabled={sessionControlsDisabled}
              title={collapsed ? '新会话' : undefined}
              onClick={() => {
                onNewSession()
                closeMenu()
              }}
            >
              <Plus size={16} aria-hidden="true" />
              <span className="nav-label">新会话</span>
            </button>
            {primaryLinks.map(({ path, label, icon: Icon }) => (
              <NavLink
                key={path}
                to={path}
                className={({ isActive }) => `nav-item ${isActive ? 'active' : ''}`}
                title={collapsed ? label : undefined}
                onClick={closeMenu}
              >
                <Icon size={15} strokeWidth={1.75} aria-hidden="true" />
                <span className="nav-label">{label}</span>
              </NavLink>
            ))}
          </nav>
          <section className="sidebar-sessions" aria-label="会话">
            {user && sessions(closeMenu)}
            <NavLink to="/history" className="nav-item sidebar-sessions-all" onClick={closeMenu}>
              查看全部
              <ChevronRight size={14} aria-hidden="true" />
            </NavLink>
          </section>
          {user?.role === 'admin' && (
            <div className="nav-group">
              <div className="nav-heading">知识治理</div>
              <nav className="nav-list">
                {adminLinks.map(({ path, label, icon: Icon }) => (
                  <NavLink
                    key={path}
                    to={path}
                    className={({ isActive }) => `nav-item ${isActive ? 'active' : ''}`}
                    title={collapsed ? label : undefined}
                    onClick={closeMenu}
                  >
                    <Icon size={15} strokeWidth={1.75} aria-hidden="true" />
                    <span className="nav-label">{label}</span>
                  </NavLink>
                ))}
              </nav>
            </div>
          )}
        </div>
        <div className="sidebar-footer">
          <div className="sidebar-tools">
            <div className="sidebar-status">
              <BackendStatus />
            </div>
            <button
              type="button"
              className="icon-button sidebar-tool"
              aria-label="打开命令面板"
              title={`命令面板（${isMac ? '⌘' : 'Ctrl+'}K）`}
              onClick={() => setPaletteOpen(true)}
            >
              <Command size={15} strokeWidth={1.75} aria-hidden="true" />
            </button>
            <button
              type="button"
              className="icon-button sidebar-tool"
              aria-label={`切换主题，当前：${themeLabels[theme]}`}
              title={`主题：${themeLabels[theme]}`}
              onClick={cycleTheme}
            >
              <ThemeIcon size={15} strokeWidth={1.75} aria-hidden="true" />
            </button>
          </div>
          {user ? (
            <Link
              to="/account"
              className="account-link"
              aria-label="打开我的账号"
              onClick={closeMenu}
            >
              <span className="avatar" aria-hidden="true">
                {user.username[0].toUpperCase()}
              </span>
              <div className="account-link-meta">
                <strong title={user.username}>{user.username}</strong>
                <small>{user.role === 'admin' ? '管理员账号' : '个人资料与会话'}</small>
              </div>
              <ChevronRight size={15} aria-hidden="true" />
            </Link>
          ) : (
            <Link
              to="/chat"
              replace
              state={{ authMode: 'login' }}
              className="btn btn-primary sidebar-login-btn"
            >
              登录
            </Link>
          )}
        </div>
      </aside>
      <main className={`app-main${isWorkspace ? ' app-main-workspace' : ''}`} id="main-content">
        <header className={`workspace-topbar${toolbar ? '' : ' workspace-topbar-mobile-only'}`}>
          <button
            type="button"
            className="icon-button menu-button"
            aria-label="打开导航"
            aria-controls="main-navigation"
            aria-expanded={menuOpen}
            onClick={() => setMenuOpen(true)}
          >
            <Menu size={18} aria-hidden="true" />
          </button>
          {toolbar ? (
            <>
              <div className="workspace-topbar-title">{toolbar.title}</div>
              <div className="workspace-topbar-actions">
                {toolbar.actions}
                {user && !menuOpen && (
                  <Link
                    to="/account"
                    className="mobile-account-link"
                    aria-label="打开我的账号"
                    title={user.username}
                  >
                    <span className="avatar avatar-sm" aria-hidden="true">
                      {user.username[0].toUpperCase()}
                    </span>
                  </Link>
                )}
              </div>
            </>
          ) : (
            <>
              <Link to="/chat" className="mobile-topbar-brand">
                <Brand compact />
              </Link>
              <div className="workspace-topbar-actions">
                <button
                  type="button"
                  className="icon-button"
                  aria-label="发起新会话"
                  title="新会话"
                  disabled={sessionControlsDisabled}
                  onClick={onNewSession}
                >
                  <Plus size={17} aria-hidden="true" />
                </button>
                {user && !menuOpen && (
                  <Link
                    to="/account"
                    className="mobile-account-link"
                    aria-label="打开我的账号"
                    title={user.username}
                  >
                    <span className="avatar avatar-sm" aria-hidden="true">
                      {user.username[0].toUpperCase()}
                    </span>
                  </Link>
                )}
              </div>
            </>
          )}
        </header>
        <div className={`page-content${isWorkspace ? ' page-content-workspace' : ''}`}>
          {warning && <Notice>{warning}</Notice>}
          {children}
        </div>
      </main>
      {paletteOpen && <CommandPalette commands={commands} onClose={() => setPaletteOpen(false)} />}
    </>
  )
}
