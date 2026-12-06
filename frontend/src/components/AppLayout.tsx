import { useEffect, useRef, useState, type ReactNode } from 'react'
import {
  Bookmark,
  BookOpen,
  ChevronRight,
  GitCompareArrows,
  Globe,
  ListChecks,
  Menu,
  Network,
  Plus,
  Search,
  UsersRound,
  X,
} from 'lucide-react'
import { Link, NavLink } from 'react-router-dom'
import { useAuth } from '../auth/AuthProvider'
import { BackendStatus } from './BackendStatus'
import { Brand } from './Brand'
import { Notice } from './Notice'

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
        className={`sidebar ${menuOpen ? 'sidebar-open' : ''}`}
        aria-label="主导航"
        id="main-navigation"
      >
        <div className="sidebar-brand">
          <Link to="/chat" className="sidebar-brand-link" onClick={closeMenu}>
            <Brand compact />
          </Link>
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
              onClick={() => {
                onNewSession()
                closeMenu()
              }}
            >
              <Plus size={16} aria-hidden="true" />
              新会话
            </button>
            {primaryLinks.map(({ path, label, icon: Icon }) => (
              <NavLink
                key={path}
                to={path}
                className={({ isActive }) => `nav-item ${isActive ? 'active' : ''}`}
                onClick={closeMenu}
              >
                <Icon size={15} strokeWidth={1.75} aria-hidden="true" />
                {label}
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
                    onClick={closeMenu}
                  >
                    <Icon size={15} strokeWidth={1.75} aria-hidden="true" />
                    {label}
                  </NavLink>
                ))}
              </nav>
            </div>
          )}
        </div>
        <div className="sidebar-footer">
          <div className="sidebar-status">
            <BackendStatus />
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
    </>
  )
}
