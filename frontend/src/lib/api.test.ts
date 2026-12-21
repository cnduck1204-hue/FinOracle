// @vitest-environment node
import { describe, expect, it, vi } from 'vitest'
import { AuthClient, ApiError, SESSION_KEY } from './api'

const user = {
  id: 'user-id',
  username: 'alice',
  email: 'alice@example.com',
  role: 'user',
  status: 'active',
  last_login_at: null,
  created_at: '2026-10-28T00:00:00Z',
  updated_at: '2026-10-28T00:00:00Z',
}
const pair = (suffix = '1') => ({
  access_token: `access-${suffix}`,
  refresh_token: `refresh-${suffix}`,
  expires_in: 1800,
  token_type: 'bearer',
  user,
})
const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
function storage() {
  const values = new Map<string, string>()
  return {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => {
      values.set(key, value)
    },
    removeItem: (key: string) => {
      values.delete(key)
    },
  }
}

describe('authentication client', () => {
  it('creates, streams and restores one authenticated conversation', async () => {
    const id = '98b46289-fb96-4bc9-b5e7-2ffd18d759de'
    const turn = 'a7a55e43-8a63-4ed4-bb35-d01155d39dab'
    const answer = { status: 'answered', answer: '依据条文回答。', citations: [] }
    const history = {
      id,
      turns: [{ id: turn, question: '第二条呢？', state: 'completed', result: answer }],
    }
    const client = new AuthClient({
      storage: storage(),
      fetcher: vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
        const path = String(input)
        if (path.endsWith('/auth/login')) return json(pair())
        expect(new Headers(init?.headers).get('Authorization')).toBe('Bearer access-1')
        if (path.endsWith('/chat/sessions') && init?.method === 'POST') return json({ id }, 201)
        if (path.endsWith(`/chat/sessions/${id}`)) return json(history)
        expect(path).toBe('/api/v1/chat/stream')
        expect(JSON.parse(String(init?.body))).toEqual({ question: '第二条呢？', session_id: id })
        return new Response(
          `event: turn\ndata: ${JSON.stringify({ turn_id: turn })}\n\nevent: done\ndata: ${JSON.stringify({ ...answer, turn_id: turn })}\n\n`,
          { headers: { 'Content-Type': 'text/event-stream' } },
        )
      }),
    })
    await client.login('alice', 'Password123')
    expect(await client.createChatSession()).toEqual({ id })
    const onEvent = vi.fn()
    await expect(client.askStream('第二条呢？', onEvent, undefined, id)).resolves.toMatchObject(
      answer,
    )
    expect(onEvent).toHaveBeenCalledWith({ type: 'turn', turn_id: turn })
    expect(await client.getChatSession(id)).toEqual(history)
  })

  it('delivers a streamed paragraph before the done event with split UTF-8 and SSE frames', async () => {
    const paragraph = { text: '制度内容。[1]', citations: [] }
    const outcome = { status: 'answered', answer: paragraph.text, citations: [] }
    const encoder = new TextEncoder()
    let push!: ReadableStreamDefaultController<Uint8Array>
    const stream = new ReadableStream<Uint8Array>({
      start: (controller) => {
        push = controller
      },
    })
    const client = new AuthClient({
      storage: storage(),
      fetcher: vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
        if (String(input).endsWith('/auth/login')) return json(pair())
        expect(String(input)).toBe('/api/v1/chat/stream')
        expect(new Headers(init?.headers).get('Accept')).toBe('text/event-stream')
        expect(new Headers(init?.headers).get('X-Answer-Delivery')).toBe('preview-v2')
        expect(new Headers(init?.headers).get('Authorization')).toBe('Bearer access-1')
        expect(JSON.parse(String(init?.body))).toEqual({ question: '条文怎么规定？' })
        return new Response(stream, { headers: { 'Content-Type': 'text/event-stream' } })
      }),
    })
    await client.login('alice', 'Password123')
    const onEvent = vi.fn()
    const result = client.askStream('条文怎么规定？', onEvent)
    // No paragraph or done frame has been sent yet. Each draft chunk must be
    // observable immediately, and must not leak into the revised final answer.
    for (const [i, text] of ['初步', '表述'].entries()) {
      push.enqueue(
        encoder.encode(`id: ${i + 1}\nevent: answer_delta\ndata: ${JSON.stringify({ text })}\n\n`),
      )
      await vi.waitFor(() =>
        expect(onEvent).toHaveBeenNthCalledWith(i + 1, { type: 'answer_delta', text }),
      )
    }
    const first = encoder.encode(
      `: ping\r\n\r\nevent: paragraph\rid: 3\rdata: ${JSON.stringify(paragraph)}\r\r`,
    )
    for (const byte of first) push.enqueue(Uint8Array.of(byte))
    await vi.waitFor(() =>
      expect(onEvent).toHaveBeenCalledWith({ type: 'paragraph', ...paragraph }),
    )
    push.enqueue(encoder.encode(`event: done\r\nid: 4\ndata: ${JSON.stringify(outcome)}\r\n\n`))
    push.close()
    await expect(result).resolves.toEqual(outcome)
  })

  it.each([
    [
      'skipped revision',
      'id: 3\nevent: done\ndata: {"status":"answered","answer":"已完成","citations":[]}',
    ],
    [
      'different turn',
      'id: 2\nevent: done\ndata: {"turn_id":"other","status":"answered","answer":"已完成","citations":[]}',
    ],
    [
      'malformed paragraph',
      'id: 2\nevent: paragraph\ndata: {"text":42,"citations":[]}\n\nid: 3\nevent: done\ndata: {"turn_id":"current","status":"answered","answer":"已完成","citations":[]}',
    ],
    [
      'malformed citation',
      'id: 2\nevent: done\ndata: {"turn_id":"current","status":"answered","answer":"已完成[1]","citations":[null]}',
    ],
  ])('rejects a stream with %s', async (_case, tail) => {
    const client = new AuthClient({
      storage: storage(),
      fetcher: vi.fn(async (input: string | URL | Request) => {
        if (String(input).endsWith('/auth/login')) return json(pair())
        return new Response(`id: 1\nevent: turn\ndata: {"turn_id":"current"}\n\n${tail}\n\n`, {
          headers: { 'Content-Type': 'text/event-stream' },
        })
      }),
    })
    await client.login('alice', 'Password123')
    const onEvent = vi.fn()
    await expect(client.askStream('条文怎么规定？', onEvent)).rejects.toMatchObject({
      code: 'CHAT_STREAM_INTERRUPTED',
    })
    expect(onEvent.mock.calls).toEqual([[{ type: 'turn', turn_id: 'current' }]])
  })

  it('stops a still-open stream after a preview without waiting for more content', async () => {
    const controller = new AbortController()
    const cancel = vi.fn()
    const body = new ReadableStream<Uint8Array>({
      start(push) {
        push.enqueue(new TextEncoder().encode('event: answer_delta\ndata: {"text":"正在核对"}\n\n'))
      },
      cancel,
    })
    const client = new AuthClient({
      storage: storage(),
      fetcher: vi.fn(async (input: string | URL | Request) =>
        String(input).endsWith('/auth/login')
          ? json(pair())
          : new Response(body, { headers: { 'Content-Type': 'text/event-stream' } }),
      ),
    })
    await client.login('alice', 'Password123')
    const updates = vi.fn()
    const response = client.askStream('请核对', updates, controller.signal)
    await vi.waitFor(() =>
      expect(updates).toHaveBeenCalledWith({ type: 'answer_delta', text: '正在核对' }),
    )
    controller.abort()
    await expect(response).rejects.toMatchObject({ code: 'REQUEST_CANCELLED' })
    expect(updates).toHaveBeenCalledOnce()
    expect(cancel).toHaveBeenCalledOnce()
    expect(body.locked).toBe(false)
  })

  it('opens a citation as the signed-in user', async () => {
    const reference = { chunk_id: 17, content: '引用原文' }
    const client = new AuthClient({
      storage: storage(),
      fetcher: vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
        if (String(input).endsWith('/auth/login')) return json(pair())
        expect(new Headers(init?.headers).get('Authorization')).toBe('Bearer access-1')
        expect(String(input)).toBe('/api/v1/chat/references/chunk/17')
        return json(reference)
      }),
    })
    await client.login('alice', 'Password123')
    expect(await client.getChatReference(17)).toEqual(reference)
  })

  it('opens a published version citation with its verification date', async () => {
    const id = '98b46289-fb96-4bc9-b5e7-2ffd18d759de'
    const reference = { kind: 'version', version: { id, validity_checked_at: '2026-11-19' } }
    const client = new AuthClient({
      storage: storage(),
      fetcher: vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
        if (String(input).endsWith('/auth/login')) return json(pair())
        expect(new Headers(init?.headers).get('Authorization')).toBe('Bearer access-1')
        expect(String(input)).toBe(`/api/v1/chat/references/version/${id}`)
        return json(reference)
      }),
    })
    await client.login('alice', 'Password123')
    expect(await client.getChatVersionReference(id)).toEqual(reference)
  })

  it('encodes administrator list filters and keeps the administrator identity', async () => {
    const administrator = { ...user, role: 'admin' }
    const client = new AuthClient({
      storage: storage(),
      fetcher: vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
        if (String(input).endsWith('/auth/login')) return json({ ...pair(), user: administrator })
        const url = new URL(String(input), 'http://local')
        expect(url.pathname).toBe('/api/v1/admin/users')
        expect(Object.fromEntries(url.searchParams)).toEqual({
          page: '2',
          page_size: '10',
          q: 'a+b@example.com',
          role: 'user',
          status: 'disabled',
        })
        expect(new Headers(init?.headers).get('Authorization')).toBe('Bearer access-1')
        return json({ items: [user], total: 11, page: 2, page_size: 10 })
      }),
    })
    await client.login('admin', 'Password123')
    const result = await client.listUsers({
      page: 2,
      page_size: 10,
      q: ' a+b@example.com ',
      role: 'user',
      status: 'disabled',
    })
    expect(result.items[0].username).toBe('alice')
    expect(client.getSnapshot().user).toEqual(administrator)
  })

  it.each([
    null,
    { items: null, total: 0, page: 1, page_size: 20 },
    { items: [{ username: 'incomplete' }], total: 1, page: 1, page_size: 20 },
    { items: [], total: -1, page: 1, page_size: 20 },
    { items: [], total: 0, page: 0, page_size: 20 },
    { items: [], total: 0, page: 1, page_size: 101 },
  ])('rejects a malformed administrator user page: %j', async (body) => {
    const client = new AuthClient({
      storage: storage(),
      fetcher: vi.fn(async (input: string | URL | Request) =>
        String(input).endsWith('/auth/login') ? json(pair()) : json(body),
      ),
    })
    await client.login('alice', 'Password123')
    await expect(client.listUsers()).rejects.toMatchObject({ code: 'INVALID_RESPONSE' })
  })

  it('fetches and changes another user without replacing the signed-in profile', async () => {
    const administrator = { ...user, id: 'admin-id', role: 'admin' }
    const client = new AuthClient({
      storage: storage(),
      fetcher: vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
        if (String(input).endsWith('/auth/login')) return json({ ...pair(), user: administrator })
        if (init?.method === 'PATCH') {
          expect(String(input)).toBe('/api/v1/admin/users/user-id/status')
          expect(JSON.parse(String(init.body))).toEqual({ status: 'disabled' })
          return json({ ...user, status: 'disabled' })
        }
        expect(String(input)).toBe('/api/v1/admin/users/user-id')
        return json(user)
      }),
    })
    await client.login('admin', 'Password123')
    expect(await client.getUser('user-id')).toEqual(user)
    expect((await client.setUserStatus('user-id', 'disabled')).status).toBe('disabled')
    expect(client.getSnapshot().user).toEqual(administrator)
  })

  it('preserves authentication when administrator permissions are denied', async () => {
    const client = new AuthClient({
      storage: storage(),
      fetcher: vi.fn(async (input: string | URL | Request) =>
        String(input).endsWith('/auth/login')
          ? json(pair())
          : json({ code: 'ADMIN_REQUIRED', message: '需要管理员权限' }, 403),
      ),
    })
    await client.login('alice', 'Password123')
    await expect(client.listUsers()).rejects.toMatchObject({ code: 'ADMIN_REQUIRED' })
    expect(client.getSnapshot().hasSession).toBe(true)
  })

  it('updates the current profile and publishes the server-normalized user', async () => {
    const updated = { ...user, username: 'alice_new', email: 'new@example.com' }
    const client = new AuthClient({
      storage: storage(),
      fetcher: vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
        if (String(input).endsWith('/auth/login')) return json(pair())
        expect(String(input)).toBe('/api/v1/users/me')
        expect(init?.method).toBe('PATCH')
        expect(new Headers(init?.headers).get('Authorization')).toBe('Bearer access-1')
        expect(JSON.parse(String(init?.body))).toEqual({
          username: 'alice_new',
          email: 'NEW@example.com',
        })
        return json(updated)
      }),
    })
    await client.login('alice', 'Password123')
    await expect(
      client.updateProfile({ username: 'alice_new', email: 'NEW@example.com' }),
    ).resolves.toEqual(updated)
    expect(client.getSnapshot().user).toEqual(updated)
    expect(client.getSnapshot().hasSession).toBe(true)
  })

  it('keeps the current user and session when a profile edit conflicts or returns invalid data', async () => {
    let malformed = false
    const client = new AuthClient({
      storage: storage(),
      fetcher: vi.fn(async (input: string | URL | Request) => {
        if (String(input).endsWith('/auth/login')) return json(pair())
        return malformed
          ? json({ username: 'broken' })
          : json({ code: 'USER_EMAIL_EXISTS', message: '邮箱已存在' }, 409)
      }),
    })
    await client.login('alice', 'Password123')
    await expect(client.updateProfile({ email: 'taken@example.com' })).rejects.toMatchObject({
      code: 'USER_EMAIL_EXISTS',
    })
    malformed = true
    await expect(client.updateProfile({ username: 'alice_new' })).rejects.toMatchObject({
      code: 'INVALID_RESPONSE',
    })
    expect(client.getSnapshot().user).toEqual(user)
    expect(client.getSnapshot().hasSession).toBe(true)
  })

  it('does not restore a forgotten session when a profile update finishes late', async () => {
    let finish!: (response: Response) => void
    const client = new AuthClient({
      storage: storage(),
      fetcher: vi.fn(async (input: string | URL | Request) => {
        if (String(input).endsWith('/auth/login')) return json(pair())
        return new Promise<Response>((resolve) => {
          finish = resolve
        })
      }),
    })
    await client.login('alice', 'Password123')
    const editing = client.updateProfile({ username: 'alice_new' })
    client.forgetSession()
    finish(json({ ...user, username: 'alice_new' }))
    await expect(editing).rejects.toMatchObject({ code: 'REQUEST_CANCELLED' })
    expect(client.getSnapshot().user).toBeNull()
  })

  it('serializes refresh when two protected requests have no access token', async () => {
    const saved = storage()
    saved.setItem(SESSION_KEY, 'refresh-0')
    const fetcher = vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
      if (String(input).endsWith('/auth/refresh')) {
        await new Promise((resolve) => setTimeout(resolve, 5))
        return json(pair())
      }
      expect(new Headers(init?.headers).get('Authorization')).toBe('Bearer access-1')
      return json(user)
    })
    const client = new AuthClient({ fetcher, storage: saved })
    const results = await Promise.all([client.getProfile(), client.getProfile()])
    expect(results.map((value) => value.username)).toEqual(['alice', 'alice'])
    expect(
      fetcher.mock.calls.filter(([url]) => String(url).endsWith('/auth/refresh')),
    ).toHaveLength(1)
    expect(saved.getItem(SESSION_KEY)).toBe('refresh-1')
  })

  it('does not rotate twice when a delayed old-token 401 arrives after another refresh', async () => {
    let release: (() => void) | undefined
    let oldReads = 0
    const fetcher = vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
      const path = String(input)
      if (path.endsWith('/auth/login')) return json(pair('old'))
      if (path.endsWith('/auth/refresh')) return json(pair('new'))
      if (new Headers(init?.headers).get('Authorization') === 'Bearer access-old') {
        oldReads++
        if (oldReads === 2)
          await new Promise<void>((resolve) => {
            release = resolve
          })
        return json({ code: 'AUTH_INVALID_TOKEN', message: '令牌无效', request_id: 'id' }, 401)
      }
      return json(user)
    })
    const client = new AuthClient({ fetcher, storage: storage() })
    await client.login('alice', 'Password123')
    const first = client.getProfile()
    const delayed = client.getProfile()
    await first
    release?.()
    await delayed
    expect(
      fetcher.mock.calls.filter(([url]) => String(url).endsWith('/auth/refresh')),
    ).toHaveLength(1)
  })

  it('preserves the session on a temporary refresh failure', async () => {
    const saved = storage()
    saved.setItem(SESSION_KEY, 'refresh-old')
    const client = new AuthClient({
      storage: saved,
      fetcher: vi.fn(async () =>
        json(
          {
            code: 'AUTH_SERVICE_UNAVAILABLE',
            message: '认证服务暂时不可用',
            request_id: 'trace-1',
          },
          503,
        ),
      ),
    })
    await expect(client.getProfile()).rejects.toMatchObject({ status: 503, requestId: 'trace-1' })
    expect(saved.getItem(SESSION_KEY)).toBe('refresh-old')
  })

  it('clears an expired or revoked refresh session', async () => {
    const saved = storage()
    saved.setItem(SESSION_KEY, 'refresh-old')
    const client = new AuthClient({
      storage: saved,
      fetcher: vi.fn(async () =>
        json({ code: 'AUTH_INVALID_TOKEN', message: '登录已失效', request_id: 'trace' }, 401),
      ),
    })
    await expect(client.getProfile()).rejects.toBeInstanceOf(ApiError)
    expect(client.getSnapshot().hasSession).toBe(false)
    expect(saved.getItem(SESSION_KEY)).toBeNull()
  })

  it('keeps the account signed in if logout fails', async () => {
    const saved = storage()
    const fetcher = vi.fn(async (input: string | URL | Request) =>
      String(input).endsWith('/auth/login')
        ? json(pair())
        : json({ code: 'AUTH_SERVICE_UNAVAILABLE', message: '退出失败', request_id: 'trace' }, 503),
    )
    const client = new AuthClient({ storage: saved, fetcher })
    await client.login('alice', 'Password123')
    await expect(client.logout()).rejects.toMatchObject({ status: 503 })
    expect(client.getSnapshot().user?.username).toBe('alice')
    expect(saved.getItem(SESSION_KEY)).toBe('refresh-1')
  })

  it('logs out through the ordinary endpoint and clears credentials', async () => {
    const saved = storage()
    const fetcher = vi.fn(async (input: string | URL | Request, _init?: RequestInit) =>
      String(input).endsWith('/auth/login') ? json(pair()) : new Response(null, { status: 204 }),
    )
    const client = new AuthClient({ storage: saved, fetcher })
    await client.login('alice', 'Password123')
    await client.logout()
    const [url, init] = fetcher.mock.calls.at(-1)!
    expect(url).toBe('/api/v1/auth/logout')
    expect(init?.method).toBe('POST')
    expect(new Headers(init?.headers).get('Authorization')).toBe('Bearer access-1')
    expect(client.getSnapshot()).toMatchObject({
      user: null,
      hasSession: false,
      notice: '已退出登录。',
    })
    expect(saved.getItem(SESSION_KEY)).toBeNull()
  })

  it('ignores a login response from an abandoned session', async () => {
    let finish: ((value: Response) => void) | undefined
    const saved = storage()
    const client = new AuthClient({
      storage: saved,
      fetcher: vi.fn(
        () =>
          new Promise<Response>((resolve) => {
            finish = resolve
          }),
      ),
    })
    const pending = client.login('alice', 'Password123')
    client.forgetSession()
    finish?.(json(pair()))
    await expect(pending).rejects.toMatchObject({ code: 'REQUEST_CANCELLED' })
    expect(saved.getItem(SESSION_KEY)).toBeNull()
  })

  it('retries a protected request at most once', async () => {
    const saved = storage()
    const fetcher = vi.fn(async (input: string | URL | Request) =>
      String(input).endsWith('/auth/login') || String(input).endsWith('/auth/refresh')
        ? json(pair())
        : json({ code: 'AUTH_INVALID_TOKEN', message: '登录已失效', request_id: 'trace' }, 401),
    )
    const client = new AuthClient({ storage: saved, fetcher })
    await client.login('alice', 'Password123')
    await expect(client.getProfile()).rejects.toMatchObject({ status: 401 })
    expect(fetcher.mock.calls.filter(([url]) => String(url).endsWith('/users/me'))).toHaveLength(2)
  })

  it('does not restore tokens when an abandoned refresh eventually completes', async () => {
    const saved = storage()
    saved.setItem(SESSION_KEY, 'refresh-old')
    let finish: ((response: Response) => void) | undefined
    const client = new AuthClient({
      storage: saved,
      fetcher: vi.fn(
        () =>
          new Promise<Response>((resolve) => {
            finish = resolve
          }),
      ),
    })
    const pending = client.refresh()
    client.forgetSession()
    finish?.(json(pair('late')))
    await expect(pending).rejects.toMatchObject({ code: 'REQUEST_CANCELLED' })
    expect(client.getSnapshot().hasSession).toBe(false)
    expect(saved.getItem(SESSION_KEY)).toBeNull()
  })

  it('waits for an active refresh before sending logout', async () => {
    let finish: ((response: Response) => void) | undefined
    const fetcher = vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
      if (String(input).endsWith('/auth/login')) return json(pair('old'))
      if (String(input).endsWith('/auth/refresh'))
        return new Promise<Response>((resolve) => {
          finish = resolve
        })
      expect(new Headers(init?.headers).get('Authorization')).toBe('Bearer access-new')
      return new Response(null, { status: 204 })
    })
    const client = new AuthClient({ fetcher, storage: storage() })
    await client.login('alice', 'Password123')
    const refreshing = client.refresh()
    const loggingOut = client.logout()
    expect(fetcher.mock.calls.some(([path]) => String(path).endsWith('/auth/logout'))).toBe(false)
    finish?.(json(pair('new')))
    await refreshing
    await loggingOut
    expect(client.getSnapshot().hasSession).toBe(false)
  })

  it('never accepts malformed token responses', async () => {
    const client = new AuthClient({
      storage: storage(),
      fetcher: vi.fn(async () => json({ ...pair(), refresh_token: '' })),
    })
    await expect(client.login('alice', 'Password123')).rejects.toMatchObject({ status: 502 })
    expect(client.getSnapshot().user).toBeNull()
  })

  it('preserves password whitespace and supports blocked browser storage', async () => {
    const blocked = {
      getItem: () => {
        throw new Error('blocked')
      },
      setItem: () => {
        throw new Error('blocked')
      },
      removeItem: () => {
        throw new Error('blocked')
      },
    }
    const client = new AuthClient({
      storage: blocked,
      fetcher: vi.fn(async (_input: string | URL | Request, init?: RequestInit) => {
        expect(JSON.parse(String(init?.body)).password).toBe(' Password123 ')
        return json(pair())
      }),
    })
    await client.login('alice', ' Password123 ')
    expect(client.getSnapshot().user?.username).toBe('alice')
    client.forgetSession()
    expect(client.getSnapshot().hasSession).toBe(false)
  })

  it('prevents copied tab credentials from rotating a live session', async () => {
    const held = new Set<string>()
    const lockRequest = async (name: string, callback: (available: boolean) => Promise<void>) => {
      if (held.has(name)) {
        await callback(false)
        return
      }
      held.add(name)
      try {
        await callback(true)
      } finally {
        held.delete(name)
      }
    }
    const saved = storage()
    const fetcher = vi.fn(async (input: string | URL | Request) =>
      String(input).endsWith('/users/me') ? json(user) : json(pair()),
    )
    const original = new AuthClient({ storage: saved, fetcher, lockRequest })
    await original.login('alice', 'Password123')
    const copiedStorage = storage()
    copiedStorage.setItem(SESSION_KEY, saved.getItem(SESSION_KEY)!)
    copiedStorage.setItem(`${SESSION_KEY}.owner`, saved.getItem(`${SESSION_KEY}.owner`)!)
    const copied = new AuthClient({ storage: copiedStorage, fetcher, lockRequest })
    await expect(copied.getProfile()).rejects.toMatchObject({ code: 'SESSION_IN_ANOTHER_TAB' })
    expect(
      fetcher.mock.calls.filter(([path]) => String(path).endsWith('/auth/refresh')),
    ).toHaveLength(0)
    expect(original.getSnapshot().hasSession).toBe(true)
    expect(copied.getSnapshot().hasSession).toBe(false)
    original.forgetSession()
  })

  it('does not republish a profile after a concurrent successful logout', async () => {
    let finishProfile!: (response: Response) => void
    let finishLogout!: (response: Response) => void
    const fetcher = vi.fn(async (input: string | URL | Request) => {
      if (String(input).endsWith('/auth/login')) return json(pair())
      if (String(input).endsWith('/users/me'))
        return new Promise<Response>((resolve) => {
          finishProfile = resolve
        })
      return new Promise<Response>((resolve) => {
        finishLogout = resolve
      })
    })
    const client = new AuthClient({ fetcher, storage: storage() })
    await client.login('alice', 'Password123')
    const profile = client.getProfile()
    const logout = client.logout()
    finishProfile(json(user))
    queueMicrotask(() =>
      queueMicrotask(() => queueMicrotask(() => finishLogout(new Response(null, { status: 204 })))),
    )
    await Promise.allSettled([profile, logout])
    expect(client.getSnapshot().user).toBeNull()
    expect(client.getSnapshot().hasSession).toBe(false)
  })

  it('manages favorite folders, items, lookup, and batch operations', async () => {
    const calls: { url: string; method: string; body: unknown }[] = []
    const folder = {
      id: 'folder-1',
      parent_id: null,
      name: '银行监管',
      position: 0,
      item_count: 1,
      subfolder_count: 0,
      created_at: '2026-11-25T00:00:00Z',
      updated_at: '2026-11-25T00:00:00Z',
    }
    const item = {
      id: 'fav-1',
      folder_id: 'folder-1',
      kind: 'link',
      title: '人民银行',
      subtitle: 'https://www.pbc.gov.cn',
      note: null,
      source_key: null,
      payload: { url: 'https://www.pbc.gov.cn' },
      created_at: '2026-11-25T00:00:00Z',
      updated_at: '2026-11-25T00:00:00Z',
    }
    const fetcher = vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
      const url = String(input)
      const method = init?.method ?? 'GET'
      const body = typeof init?.body === 'string' ? JSON.parse(init.body) : undefined
      calls.push({ url, method, body })
      if (url.endsWith('/auth/login')) return json(pair())
      if (url.endsWith('/favorites/tree'))
        return json({ folders: [folder], root_item_count: 0, total_item_count: 1 })
      if (url.includes('/favorites/lookup?'))
        return json({ items: { 'chunk:12': { id: 'fav-1', folder_id: 'folder-1' } } })
      if (url.includes('/favorites?folder_id=folder-1')) return json({ folders: [], items: [item] })
      if (url.endsWith('/favorites/folders') && method === 'POST') return json(folder, 201)
      if (url.endsWith('/favorites/folders/folder-1') && method === 'PATCH') return json(folder)
      if (url.endsWith('/favorites') && method === 'POST') return json(item, 201)
      if (url.endsWith('/favorites/fav-1') && method === 'PATCH') return json(item)
      return new Response(null, { status: 204 })
    })

    const client = new AuthClient({ fetcher, storage: storage() })
    await client.login('alice', 'Password123')

    const tree = await client.getFavoriteTree()
    expect(tree.total_item_count).toBe(1)

    expect(await client.lookupFavorites([])).toEqual({ items: {} })
    const lookup = await client.lookupFavorites(['chunk:12'])
    expect(lookup.items['chunk:12']?.id).toBe('fav-1')

    const listed = await client.listFavorites({ folder_id: 'folder-1' })
    expect(listed.items).toHaveLength(1)

    await client.createFavoriteFolder({ name: '银行监管' })
    await client.updateFavoriteFolder('folder-1', { name: '银行监管制度' })
    await client.createFavorite({ kind: 'link', title: '人民银行', url: 'https://www.pbc.gov.cn' })
    await client.updateFavorite('fav-1', { title: '央行' })
    await client.batchMoveFavorites({ item_ids: ['fav-1'], target_folder_id: null })
    await client.batchDeleteFavorites({ folder_ids: ['folder-1'], item_ids: ['fav-1'] })
    await client.deleteFavorite('fav-1')
    await client.deleteFavoriteFolder('folder-1')

    expect(calls.some((call) => call.url.endsWith('/favorites/batch-move'))).toBe(true)
    expect(calls.some((call) => call.url.endsWith('/favorites/batch-delete'))).toBe(true)
  })

  it('loads library facets, filtered documents, clauses, and validity-aware search', async () => {
    const doc = {
      id: 'doc-1',
      title: '商业银行资本管理办法',
      issuer: '金融监管总局',
      category: '银行监管',
      tags: ['资本充足率'],
      version: {
        id: 'ver-1',
        document_number: '金规〔2023〕4号',
        version_note: '2024年版',
        published_date: null,
        effective_date: '2024-01-01',
        validity_status: 'effective',
        validity_checked_at: null,
        source_url: null,
        page_count: 10,
        chunk_count: 12,
        published_at: '2026-11-25T00:00:00Z',
      },
      updated_at: '2026-11-25T00:00:00Z',
    }
    const fetcher = vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
      const url = String(input)
      if (url.endsWith('/auth/login')) return json(pair())
      if (url.endsWith('/library/facets'))
        return json({
          total_documents: 1,
          total_chunks: 12,
          categories: [{ name: '银行监管', count: 1 }],
          tags: [{ name: '资本充足率', count: 1 }],
          validity_counts: { effective: 1 },
        })
      if (url.includes('/library/doc-1/chunks'))
        return json({ items: [{ id: 1, content: '第五条' }], total: 1, page: 1, page_size: 15 })
      if (url.endsWith('/library/doc-1')) return json(doc)
      if (url.includes('/library?')) return json({ items: [doc], total: 1, page: 1, page_size: 15 })
      if (url.endsWith('/search')) {
        const body = JSON.parse(String(init?.body))
        expect(body.include_repealed).toBe(true)
        return json({ query: body.query, pipeline: 'structured-hybrid', results: [] })
      }
      return new Response(null, { status: 404 })
    })

    const client = new AuthClient({ fetcher, storage: storage() })
    await client.login('alice', 'Password123')

    const facets = await client.getLibraryFacets()
    expect(facets.categories[0]?.name).toBe('银行监管')

    const page = await client.listLibraryDocuments({
      category: '银行监管',
      tag: '资本充足率',
      include_repealed: false,
    })
    expect(page.items[0]?.id).toBe('doc-1')
    expect((await client.getLibraryDocument('doc-1')).title).toBe('商业银行资本管理办法')
    expect((await client.listLibraryChunks('doc-1', { q: '第五条' })).total).toBe(1)
    await client.search({ query: '资本', include_repealed: true })
  })

  it('keeps only well-formed optional summaries on history and stream replay', async () => {
    const verified = { kind: 'decision', title: '判断', metrics: [['指标', '7%']] }
    const invalid = { ...verified, metrics: [['指标', 7]] }
    const answer = {
      answer: '判断[1]',
      status: 'answered',
      citations: [{ number: 1, chunk_id: 1 }],
    }
    const turns = [verified, invalid].map((hint) => ({ result: { ...answer, verified: hint } }))
    const client = new AuthClient({
      storage: storage(),
      fetcher: vi.fn(async (input: string | URL | Request) =>
        String(input).endsWith('/auth/login') ? json(pair()) : json({ id: 's1', turns }),
      ),
    })
    await client.login('alice', 'Password123')
    const history = await client.getChatSession('s1')
    expect(history.turns[0].result).toEqual({ ...answer, verified })
    expect(history.turns[1].result).toEqual(answer)
    expect(await streamAnswer({ verified })).toMatchObject({ verified })
    for (const hint of [
      null,
      invalid,
      { ...verified, kind: 'future' },
      { ...verified, metrics: Array(5).fill(['a', '1']) },
    ]) {
      const result = await streamAnswer({ verified: hint })
      expect(result).not.toHaveProperty('verified')
      expect(result.answer).toBe('依据规定[1]。')
    }
  })

  it('keeps streaming enabled for greetings, regulatory questions, follow-ups and attachments', async () => {
    const headers: (string | null)[] = []
    const client = new AuthClient({
      storage: storage(),
      fetcher: vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
        if (String(input).endsWith('/auth/login')) return json(pair())
        headers.push(new Headers(init?.headers).get('X-Answer-Delivery'))
        return new Response(
          'event: done\ndata: {"answer":"回答","status":"answered","citations":[]}\n\n',
          {
            headers: { 'Content-Type': 'text/event-stream' },
          },
        )
      }),
    })
    await client.login('alice', 'Password123')
    for (const question of ['你好！', '你能做什么？', '你好！要罚多少？', '那第二项呢？']) {
      await client.askStream(question, vi.fn())
    }
    await client.askStream('你好', vi.fn(), undefined, 's', 'r', ['a'])
    expect(headers).toEqual(Array(5).fill('preview-v2'))
  })

  async function streamAnswer(fields: object) {
    const result = {
      status: 'answered',
      answer: '依据规定[1]。',
      citations: [{ kind: 'chunk', number: 1, chunk_id: 10 }],
      turn_id: 't1',
      ...fields,
    }
    const stream = `id: 1\nevent: turn\ndata: {"turn_id":"t1"}\n\nid: 2\nevent: done\ndata: ${JSON.stringify(result)}\n\n`
    const client = new AuthClient({
      storage: storage(),
      fetcher: vi.fn(async (input: string | URL | Request) =>
        String(input).endsWith('/auth/login')
          ? json(pair())
          : new Response(stream, { headers: { 'content-type': 'text/event-stream' } }),
      ),
    })
    await client.login('alice', 'Password123')
    return client.askStream('测试', () => undefined, undefined, 's1')
  }

  it.each([
    {},
    { evidence_review: null },
    { confidence: { score: 96, level: 'high', reasons: [] } },
  ])('keeps legacy answers without carrying forward a score: %j', async (fields) => {
    const result = await streamAnswer(fields)
    expect(result.answer).toBe('依据规定[1]。')
    expect(result).not.toHaveProperty('confidence')
    expect(result).not.toHaveProperty('evidence_review')
  })

  it.each([
    { state: 'linked', notes: [] },
    { state: 'needs_review', notes: ['请核对第六条的适用范围。'] },
    { state: 'insufficient', notes: ['未找到相关条文。'] },
  ])('preserves the evidence review on a done event: %j', async (review) => {
    const result = await streamAnswer({
      evidence_review: review,
      ...(review.state === 'insufficient' && { status: 'insufficient_evidence', citations: [] }),
    })
    expect(result.evidence_review).toEqual(review)
  })

  it.each([
    { state: 'high', notes: [] },
    { state: 'linked' },
    { state: 'needs_review', notes: [42] },
  ])('rejects malformed evidence reviews: %j', async (review) => {
    await expect(streamAnswer({ evidence_review: review })).rejects.toMatchObject({
      code: 'CHAT_STREAM_INTERRUPTED',
    })
  })

  it('rejects a linked review without a citation', async () => {
    await expect(
      streamAnswer({ citations: [], evidence_review: { state: 'linked', notes: [] } }),
    ).rejects.toMatchObject({ code: 'CHAT_STREAM_INTERRUPTED' })
  })

  it('preserves valid as_of and checks on a done event', async () => {
    const checks = [
      {
        subject: '核心一级资本充足率',
        state: 'verified',
        detail: '按一般口径计算符合要求',
        citations: [1],
      },
    ]
    const result = await streamAnswer({ as_of: '2026-12-17', checks })
    expect(result.as_of).toBe('2026-12-17')
    expect(result.checks).toEqual(checks)
  })

  it('omits null as_of and checks on a done event', async () => {
    const result = await streamAnswer({ as_of: null, checks: null })
    expect(result).not.toHaveProperty('as_of')
    expect(result).not.toHaveProperty('checks')
  })

  it.each([
    { as_of: '2026-13-01' },
    { as_of: '2026/12/17' },
    { checks: [{ subject: '', state: 'verified', detail: 'ok', citations: [] }] },
    { checks: [{ subject: 'x', state: 'bad', detail: 'ok', citations: [] }] },
    { checks: [{ subject: 'x', state: 'verified', detail: 'ok', citations: [0] }] },
  ])('rejects malformed as_of or checks: %j', async (fields) => {
    await expect(streamAnswer(fields)).rejects.toMatchObject({
      code: 'CHAT_STREAM_INTERRUPTED',
    })
  })
})

describe('knowledge graph client', () => {
  const body = {
    nodes: [{ id: 'doc-1', kind: 'document', title: '甲办法' }],
    edges: [{ id: 5, source: 'doc-1', target: 'ext:law', relation_type: 'cites' }],
    truncated: true,
    center: 'doc-1',
  }

  async function signedIn(respond: (url: URL) => Response) {
    const calls: URL[] = []
    const client = new AuthClient({
      storage: storage(),
      fetcher: vi.fn(async (input: string | URL | Request) => {
        if (String(input).endsWith('/auth/login')) return json(pair())
        const url = new URL(String(input), 'http://localhost')
        calls.push(url)
        return respond(url)
      }),
    })
    await client.login('alice', 'Password123')
    return { client, calls }
  }

  it('asks for the overview with the library filters and for the other views by id', async () => {
    const { client, calls } = await signedIn(() => json(body))

    const overview = await client.getGraphOverview({
      q: '资本',
      category: '银行监管',
      include_repealed: false,
      external: false,
      limit: 50,
    })
    expect(overview.truncated).toBe(true)
    expect(overview.center).toBe('doc-1')
    expect(Object.fromEntries(calls[0].searchParams)).toEqual({
      q: '资本',
      category: '银行监管',
      include_repealed: 'false',
      external: 'false',
      limit: '50',
    })
    expect(calls[0].pathname).toBe('/api/v1/graph/overview')

    await client.getGraphSubgraph(['doc-a', 'doc-b'])
    expect(calls[1].pathname).toBe('/api/v1/graph/subgraph')
    expect(calls[1].searchParams.getAll('document_ids')).toEqual(['doc-a', 'doc-b'])

    await client.getGraphNeighborhood('doc 1', 2)
    expect(calls[2].pathname).toBe('/api/v1/graph/documents/doc%201')
    expect(calls[2].searchParams.get('depth')).toBe('2')
  })

  it('reads the evidence of one edge and checks it is the edge that was asked for', async () => {
    const evidence = { id: 5, excerpt: '……同时废止……' }
    const { client, calls } = await signedIn((url) =>
      json(url.pathname.endsWith('/edges/5') ? evidence : { ...evidence, id: 6 }),
    )
    expect(await client.getGraphEdge(5)).toEqual(evidence)
    expect(calls[0].pathname).toBe('/api/v1/graph/edges/5')
    await expect(client.getGraphEdge(9)).rejects.toMatchObject({ code: 'INVALID_RESPONSE' })
  })

  it('rejects a response that is not a graph', async () => {
    const { client } = await signedIn(() => json({ nodes: [{ title: '没有编号' }], edges: [] }))
    await expect(client.getGraphOverview()).rejects.toBeInstanceOf(ApiError)
    await expect(client.getGraphOverview()).rejects.toMatchObject({ status: 502 })
  })

  it('treats a missing truncated flag as not truncated', async () => {
    const { client } = await signedIn(() => json({ nodes: [], edges: [] }))
    expect(await client.getGraphOverview()).toEqual({
      nodes: [],
      edges: [],
      truncated: false,
      center: null,
    })
  })
})

describe('knowledge graph review client', () => {
  const relation = (id: number) => ({ id, relation_type: 'cites', review_status: 'auto' })

  async function signedIn(respond: (url: URL, init?: RequestInit) => Response) {
    const calls: { url: URL; init?: RequestInit }[] = []
    const client = new AuthClient({
      storage: storage(),
      fetcher: vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
        if (String(input).endsWith('/auth/login')) return json(pair())
        const url = new URL(String(input), 'http://localhost')
        calls.push({ url, init })
        return respond(url, init)
      }),
    })
    await client.login('alice', 'Password123')
    return { client, calls }
  }

  it('lists relations with the review filters and checks that ids are numbers', async () => {
    const { client, calls } = await signedIn(() =>
      json({ items: [relation(3)], total: 1, page: 2, page_size: 20 }),
    )
    const page = await client.listGraphRelations({
      page: 2,
      q: '资本',
      relation_type: 'repeals',
      review_status: 'auto',
      max_confidence: 69,
      unresolved: true,
    })
    expect(page.items[0].id).toBe(3)
    expect(calls[0].url.pathname).toBe('/api/v1/admin/graph/relations')
    expect(Object.fromEntries(calls[0].url.searchParams)).toEqual({
      page: '2',
      page_size: '20',
      q: '资本',
      relation_type: 'repeals',
      review_status: 'auto',
      max_confidence: '69',
      unresolved: 'true',
    })
  })

  it('rejects a relation page whose ids are not numbers', async () => {
    const { client } = await signedIn(() =>
      json({ items: [{ id: 'x' }], total: 1, page: 1, page_size: 20 }),
    )
    await expect(client.listGraphRelations()).rejects.toMatchObject({ code: 'INVALID_RESPONSE' })
  })

  it('sends reviews, additions and deletions to the right endpoints', async () => {
    const { client, calls } = await signedIn((url, init) =>
      init?.method === 'DELETE'
        ? new Response(null, { status: 204 })
        : json(relation(Number(url.pathname.split('/').pop()) || 9)),
    )
    await client.reviewGraphRelation(4, { review_status: 'rejected' })
    expect(calls[0].init?.method).toBe('PATCH')
    expect(JSON.parse(String(calls[0].init?.body))).toEqual({ review_status: 'rejected' })

    // 目标显式传 null 表示解除连接，不能被序列化丢掉
    await client.reviewGraphRelation(4, { target_document_id: null })
    expect(JSON.parse(String(calls[1].init?.body))).toEqual({ target_document_id: null })

    await client.createGraphRelation({
      source_document_id: 'a',
      target_document_id: 'b',
      relation_type: 'amends',
    })
    expect(calls[2].url.pathname).toBe('/api/v1/admin/graph/relations')
    expect(calls[2].init?.method).toBe('POST')

    await client.deleteGraphRelation(9)
    expect(calls[3].url.pathname).toBe('/api/v1/admin/graph/relations/9')
    expect(calls[3].init?.method).toBe('DELETE')
  })

  it('refuses a review response for a different relation', async () => {
    const { client } = await signedIn(() => json(relation(5)))
    await expect(
      client.reviewGraphRelation(4, { review_status: 'confirmed' }),
    ).rejects.toMatchObject({ code: 'INVALID_RESPONSE' })
  })
})

describe('clause-level graph client', () => {
  async function signedIn(respond: (url: URL) => Response) {
    const calls: URL[] = []
    const client = new AuthClient({
      storage: storage(),
      fetcher: vi.fn(async (input: string | URL | Request) => {
        if (String(input).endsWith('/auth/login')) return json(pair())
        const url = new URL(String(input), 'http://localhost')
        calls.push(url)
        return respond(url)
      }),
    })
    await client.login('alice', 'Password123')
    return { client, calls }
  }

  it('reads the relations of every clause of a document', async () => {
    const clauses = { outgoing: { '7': [] }, incoming: { 第四十六条: 2 } }
    const { client, calls } = await signedIn(() => json(clauses))
    expect(await client.getGraphClauses('doc 1')).toEqual(clauses)
    expect(calls[0].pathname).toBe('/api/v1/graph/documents/doc%201/clauses')
  })

  it('reads who cites an article, sending the article as a query value', async () => {
    const { client, calls } = await signedIn(() => json({ items: [], total: 0 }))
    expect(await client.getGraphCitations('doc-1', '第四十六条')).toEqual({ items: [], total: 0 })
    expect(calls[0].pathname).toBe('/api/v1/graph/documents/doc-1/citations')
    expect(calls[0].searchParams.get('article')).toBe('第四十六条')
  })

  it('rejects responses of the wrong shape', async () => {
    const { client } = await signedIn(() => json({ items: 'nope' }))
    await expect(client.getGraphClauses('doc-1')).rejects.toMatchObject({
      code: 'INVALID_RESPONSE',
    })
    await expect(client.getGraphCitations('doc-1', '第一条')).rejects.toMatchObject({
      code: 'INVALID_RESPONSE',
    })
  })
})

describe('chat stream tool events', () => {
  it('accepts the relation tool and still rejects tools it does not know', async () => {
    const turn = 'a7a55e43-8a63-4ed4-bb35-d01155d39dab'
    const frame = (event: string, data: unknown) =>
      `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`
    const stream = (tool: string) =>
      frame('turn', { turn_id: turn }) +
      frame('tool', {
        id: 't1',
        tool,
        state: 'completed',
        target: '某办法',
        summary: '返回 2 条关系',
      }) +
      frame('done', { status: 'answered', answer: '见上。', citations: [], turn_id: turn })

    for (const [tool, accepted] of [
      ['get_related_documents', true],
      ['made_up_tool', false],
    ] as const) {
      const client = new AuthClient({
        storage: storage(),
        fetcher: vi.fn(async (input: string | URL | Request) =>
          String(input).endsWith('/auth/login')
            ? json(pair())
            : new Response(stream(tool), { headers: { 'Content-Type': 'text/event-stream' } }),
        ),
      })
      await client.login('alice', 'Password123')
      const onEvent = vi.fn()
      const asked = client.askStream('某办法废止了什么？', onEvent)
      if (accepted) {
        await expect(asked).resolves.toMatchObject({ status: 'answered' })
        expect(onEvent).toHaveBeenCalledWith({
          type: 'tool',
          step: expect.objectContaining({ tool, summary: '返回 2 条关系' }),
        })
      } else {
        await expect(asked).rejects.toThrow()
      }
    }
  })
})

describe('same-name documents client', () => {
  it('lists the groups and rejects a response of the wrong shape', async () => {
    const group = { title: '某办法', documents: [{ document_id: 'a' }, { document_id: 'b' }] }
    for (const [body, ok] of [
      [{ groups: [group] }, true],
      [{ groups: 'nope' }, false],
    ] as const) {
      const client = new AuthClient({
        storage: storage(),
        fetcher: vi.fn(async (input: string | URL | Request) => {
          if (String(input).endsWith('/auth/login')) return json(pair())
          expect(String(input)).toBe('/api/v1/admin/graph/duplicates')
          return json(body)
        }),
      })
      await client.login('alice', 'Password123')
      if (ok) expect(await client.getGraphDuplicates()).toEqual([group])
      else
        await expect(client.getGraphDuplicates()).rejects.toMatchObject({
          code: 'INVALID_RESPONSE',
        })
    }
  })
})

describe('crawler admin client', () => {
  it('manages crawl sources, triggers sync, and queries run history/detail', async () => {
    const source = {
      id: 'src-1',
      name: '深交所行政法规',
      adapter: 'szse',
      enabled: true,
      allowed_hosts: ['investor.szse.cn'],
      seeds: ['https://investor.szse.cn/lawrules/rules/regu/index.html'],
      link_pattern: '\\.pdf$',
      max_depth: 1,
      max_tasks: 20,
      interval_seconds: 2,
      timeout_seconds: 25,
      max_bytes: 20971520,
      respect_robots: true,
      user_agent: 'FinOracleCrawler/1.0',
      default_issuer: '深圳证券交易所',
      default_category: '证券法规',
      default_tags: ['深交所'],
      schedule_interval_minutes: 1440,
      next_run_at: null,
      last_run_at: null,
      last_status: 'idle',
      created_at: '2026-12-03T00:00:00Z',
      updated_at: '2026-12-03T00:00:00Z',
    }
    const run = {
      id: 'run-1',
      source_id: 'src-1',
      source_name: '深交所行政法规',
      trigger: 'manual',
      status: 'queued',
      discovered_count: 0,
      created_count: 0,
      updated_count: 0,
      unchanged_count: 0,
      failed_count: 0,
      error_message: null,
      created_at: '2026-12-03T00:00:00Z',
      started_at: null,
      finished_at: null,
    }
    const client = new AuthClient({
      storage: storage(),
      fetcher: vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
        const url = String(input)
        if (url.endsWith('/auth/login')) return json(pair())
        if (url === '/api/v1/admin/crawler/sources' && !init?.method) return json([source])
        if (url === '/api/v1/admin/crawler/sources' && init?.method === 'POST')
          return json(source, 201)
        if (url === '/api/v1/admin/crawler/sources/src-1' && init?.method === 'PATCH')
          return json({ ...source, enabled: false })
        if (url === '/api/v1/admin/crawler/sources/src-1/run' && init?.method === 'POST')
          return json(run, 202)
        if (url.startsWith('/api/v1/admin/crawler/runs?'))
          return json({ items: [run], total: 1, page: 1, page_size: 10 })
        if (url === '/api/v1/admin/crawler/runs/run-1')
          return json({ ...run, items: [], items_total: 0 })
        if (url === '/api/v1/admin/crawler/sources/src-1' && init?.method === 'DELETE')
          return new Response(null, { status: 204 })
        throw new Error(`unexpected ${init?.method ?? 'GET'} ${url}`)
      }),
    })
    await client.login('alice', 'Password123')
    expect(await client.listCrawlSources()).toEqual([source])
    expect(
      await client.createCrawlSource({
        name: source.name,
        adapter: 'szse',
        enabled: true,
        allowed_hosts: source.allowed_hosts,
        seeds: source.seeds,
        link_pattern: source.link_pattern,
        max_depth: 1,
        max_tasks: 20,
        interval_seconds: 2,
        timeout_seconds: 25,
        respect_robots: true,
      }),
    ).toEqual(source)
    expect((await client.updateCrawlSource('src-1', { enabled: false })).enabled).toBe(false)
    expect((await client.triggerCrawlSource('src-1')).id).toBe('run-1')
    expect((await client.listCrawlRuns({ source_id: 'src-1', page: 1, page_size: 10 })).total).toBe(
      1,
    )
    expect((await client.getCrawlRun('run-1')).items_total).toBe(0)
    await expect(client.deleteCrawlSource('src-1')).resolves.toBeUndefined()
  })
})
