import { isChatVerifiedSummary, readChatStream } from './chat-stream'
import type {
  AdminRelation,
  DocumentClauses,
  DuplicateGroup,
  GraphEdgeEvidence,
  GraphOverviewQuery,
  GraphRelationQuery,
  GraphResponse,
  GraphSummary,
  IncomingCitations,
  RelationBatchConfirmInput,
  RelationBatchConfirmResult,
  RelationCreateInput,
  RelationReviewInput,
} from './graph'
import type {
  BatchPublishResult,
  ChatAttachment,
  ChatOutcome,
  ChatReference,
  ChatSessionCreated,
  ChatSessionHistory,
  ChatSessionList,
  ChatSessionSummary,
  ChatSessionUpdate,
  ChatStreamUpdate,
  ChatVersionReference,
  ChunkUpdate,
  ComparableVersionsResponse,
  CrawlRun,
  CrawlRunDetail,
  CrawlRunListQuery,
  CrawlRunPage,
  CrawlSource,
  CrawlSourcePayload,
  CrawlSourceUpdatePayload,
  DocumentChunk,
  DocumentListQuery,
  DocumentSummary,
  DocumentVersion,
  FavoriteCreateInput,
  FavoriteFolderCreateInput,
  FavoriteFolderSummary,
  FavoriteFolderUpdateInput,
  FavoriteItem,
  FavoriteKind,
  FavoriteListResponse,
  FavoriteLookupResponse,
  FavoriteTreeResponse,
  FavoriteUpdateInput,
  ImportJob,
  ImportTask,
  ImportTaskListQuery,
  ImportTaskPage,
  JobListQuery,
  LibraryDocumentSummary,
  LibraryFacetsResponse,
  LibraryListQuery,
  Page,
  ParseOptions,
  PipelineInfo,
  ProfileInput,
  RegisterInput,
  SearchInput,
  SearchOutcome,
  SessionSnapshot,
  TokenPair,
  User,
  UserListQuery,
  UserPage,
  VersionMetadata,
  VersionDiffResponse,
  VersionPipeline,
} from './types'
import { browserLockRequest, TabLease, type LockRequest } from './tab-lease'

export const SESSION_KEY = 'finoracle.refresh.v1'
type TokenStorage = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>
type Fetcher = typeof fetch

export class ApiError extends Error {
  constructor(
    message: string,
    public readonly status = 0,
    public readonly code = 'NETWORK_ERROR',
    public readonly requestId?: string,
  ) {
    super(message)
    this.name = 'ApiError'
  }
}

function isUser(value: unknown): value is User {
  if (!value || typeof value !== 'object') return false
  const user = value as Partial<User>
  return (
    typeof user.id === 'string' &&
    typeof user.username === 'string' &&
    typeof user.email === 'string' &&
    (user.role === 'user' || user.role === 'admin') &&
    (user.status === 'active' || user.status === 'disabled') &&
    typeof user.created_at === 'string' &&
    typeof user.updated_at === 'string'
  )
}

function validatePair(value: unknown): TokenPair {
  const pair = value as Partial<TokenPair> | null
  if (
    !pair ||
    !isUser(pair.user) ||
    typeof pair.access_token !== 'string' ||
    !pair.access_token ||
    typeof pair.refresh_token !== 'string' ||
    !pair.refresh_token ||
    pair.token_type !== 'bearer' ||
    typeof pair.expires_in !== 'number' ||
    !Number.isInteger(pair.expires_in) ||
    pair.expires_in <= 0
  ) {
    throw new ApiError('服务返回的数据不完整，请稍后重试。', 502, 'INVALID_RESPONSE')
  }
  return pair as TokenPair
}

function hasId(value: unknown): boolean {
  return Boolean(value) && typeof (value as { id?: unknown }).id === 'string'
}

function validatePage<T>(
  value: unknown,
  isItem: (item: unknown) => boolean,
  what: string,
): Page<T> {
  const page = value as Partial<Page<T>> | null
  if (
    !page ||
    !Array.isArray(page.items) ||
    !page.items.every(isItem) ||
    !Number.isSafeInteger(page.total) ||
    !Number.isSafeInteger(page.page) ||
    !Number.isSafeInteger(page.page_size) ||
    page.page_size! < 1
  )
    throw new ApiError(`${what}未能正确返回，请稍后重试。`, 502, 'INVALID_RESPONSE')
  return page as Page<T>
}

function validateRecord<T>(value: unknown, what: string): T {
  if (!hasId(value))
    throw new ApiError(`${what}未能正确返回，请稍后重试。`, 502, 'INVALID_RESPONSE')
  return value as T
}

function validateGraph(value: unknown): GraphResponse {
  const graph = value as Partial<GraphResponse> | null
  if (
    !graph ||
    !Array.isArray(graph.nodes) ||
    !Array.isArray(graph.edges) ||
    !graph.nodes.every((node) => typeof node?.id === 'string' && typeof node.title === 'string') ||
    !graph.edges.every(
      (edge) =>
        Number.isSafeInteger(edge?.id) &&
        typeof edge.source === 'string' &&
        typeof edge.target === 'string',
    )
  )
    throw new ApiError('关系图未能正确返回，请稍后重试。', 502, 'INVALID_RESPONSE')
  return {
    nodes: graph.nodes,
    edges: graph.edges,
    truncated: graph.truncated === true,
    center: typeof graph.center === 'string' ? graph.center : null,
  }
}

const pageParams = (query: { page?: number; page_size?: number }) =>
  new URLSearchParams({
    page: String(query.page ?? 1),
    page_size: String(query.page_size ?? 20),
  })
const versionPath = (id: string) => `/admin/versions/${encodeURIComponent(id)}`
const documentPath = (id: string) => `/admin/documents/${encodeURIComponent(id)}`

const DEFAULT_TIMEOUT_MS = 15_000
const CHAT_TIMEOUT_MS = 18_000
// 文件写入存储后接口才返回，大文件需要更久；略短于 Nginx 对 admin 路径的 180 秒。
const UPLOAD_TIMEOUT_MS = 170_000
// 发布与下架要等向量库清理完成，读取原文要等对象存储开始返回。
const SLOW_ADMIN_TIMEOUT_MS = 60_000

export class AuthClient {
  private readonly fetcher: Fetcher
  private readonly storage?: TokenStorage
  private readonly baseUrl: string
  private accessToken: string | null = null
  private refreshToken: string | null = null
  private generation = 0
  private refreshFlight: Promise<TokenPair> | null = null
  private listeners = new Set<() => void>()
  private snapshot: SessionSnapshot
  private readonly lease: TabLease
  private owner: string | null = null

  constructor(
    options: {
      fetcher?: Fetcher
      storage?: TokenStorage
      baseUrl?: string
      lockRequest?: LockRequest
    } = {},
  ) {
    this.fetcher = options.fetcher ?? globalThis.fetch.bind(globalThis)
    this.lease = new TabLease(options.lockRequest ?? browserLockRequest())
    // Older browsers without ownership locks use memory-only sessions.
    this.storage =
      typeof window !== 'undefined' && !this.lease.enabled ? undefined : options.storage
    this.baseUrl = (options.baseUrl ?? '/api/v1').replace(/\/$/, '')
    try {
      this.refreshToken = this.storage?.getItem(SESSION_KEY) || null
      this.owner = this.storage?.getItem(`${SESSION_KEY}.owner`) || null
    } catch {
      /* Storage can be disabled by browser privacy settings. */
    }
    this.snapshot = {
      user: null,
      expiresAt: null,
      hasSession: Boolean(this.refreshToken),
      notice: null,
    }
  }

  getSnapshot = (): SessionSnapshot => this.snapshot
  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener)
    return () => {
      this.listeners.delete(listener)
    }
  }

  private publish(update: Partial<SessionSnapshot>) {
    this.snapshot = { ...this.snapshot, ...update }
    this.listeners.forEach((listener) => listener())
  }

  forgetSession = (notice: string | null = null): void => {
    this.generation++
    this.lease.release()
    this.owner = null
    this.accessToken = this.refreshToken = null
    this.refreshFlight = null
    try {
      this.storage?.removeItem(SESSION_KEY)
      this.storage?.removeItem(`${SESSION_KEY}.owner`)
    } catch {
      /* Memory is still cleared. */
    }
    this.publish({ user: null, hasSession: false, expiresAt: null, notice })
  }

  private assertCurrent(generation: number) {
    if (generation !== this.generation) throw new ApiError('操作已取消。', 409, 'REQUEST_CANCELLED')
  }

  private newOwner() {
    return (
      globalThis.crypto?.randomUUID?.() ?? `${Date.now()}-${Math.random().toString(36).slice(2)}`
    )
  }

  private async claimOwnership(generation: number) {
    this.assertCurrent(generation)
    this.owner ??= this.newOwner()
    const available = await this.lease.claim(this.owner)
    this.assertCurrent(generation)
    if (!available) {
      this.forgetSession('此登录正在另一个标签页使用，请在本页重新登录。')
      throw new ApiError('请在本页重新登录。', 401, 'SESSION_IN_ANOTHER_TAB')
    }
  }

  private accept(pair: TokenPair, generation: number) {
    this.assertCurrent(generation)
    this.accessToken = pair.access_token
    this.refreshToken = pair.refresh_token
    // Only the refresh token is persisted, and only for this tab. Never log tokens.
    try {
      this.storage?.setItem(SESSION_KEY, pair.refresh_token)
      if (this.owner) this.storage?.setItem(`${SESSION_KEY}.owner`, this.owner)
    } catch {
      /* Continue as a memory-only session. */
    }
    this.publish({
      user: pair.user,
      hasSession: true,
      expiresAt: Date.now() + pair.expires_in * 1000,
      notice: null,
    })
  }

  private async fetchResponse(
    path: string,
    init: RequestInit = {},
    timeoutMs = DEFAULT_TIMEOUT_MS,
  ): Promise<Response> {
    const controller = new AbortController()
    const timeout = setTimeout(() => controller.abort(), timeoutMs)
    try {
      return await this.fetcher(this.baseUrl + path, {
        ...init,
        credentials: 'omit',
        cache: 'no-store',
        signal: init.signal ? AbortSignal.any([init.signal, controller.signal]) : controller.signal,
        headers: {
          Accept: 'application/json',
          // FormData 的 Content-Type 由浏览器生成，带 multipart 分隔符。
          ...(init.body && !(init.body instanceof FormData)
            ? { 'Content-Type': 'application/json' }
            : {}),
          ...init.headers,
        },
      })
    } catch {
      if (init.signal?.aborted) throw new ApiError('已取消请求。', 0, 'REQUEST_CANCELLED')
      throw new ApiError(
        controller.signal.aborted
          ? '连接等待超时，请稍后重试。'
          : '暂时无法连接服务，请检查网络后重试。',
      )
    } finally {
      clearTimeout(timeout)
    }
  }

  private async readResponse<T>(response: Response): Promise<T> {
    if (response.status === 204) return undefined as T
    let value: unknown
    try {
      value = await response.json()
    } catch {
      throw new ApiError(
        '服务暂时无法响应，请稍后重试。',
        response.status || 502,
        'INVALID_RESPONSE',
      )
    }
    if (!response.ok) {
      const body = value as { message?: unknown; code?: unknown; request_id?: unknown } | null
      throw new ApiError(
        typeof body?.message === 'string' ? body.message : '操作暂时无法完成，请稍后重试。',
        response.status,
        typeof body?.code === 'string' ? body.code : 'SERVICE_ERROR',
        typeof body?.request_id === 'string'
          ? body.request_id
          : (response.headers.get('X-Request-ID') ?? undefined),
      )
    }
    return value as T
  }

  async login(identifier: string, password: string): Promise<User> {
    const generation = ++this.generation
    this.lease.release()
    this.owner = this.newOwner()
    this.refreshFlight = null
    const response = await this.fetchResponse('/auth/login', {
      method: 'POST',
      body: JSON.stringify({ identifier, password }),
    })
    const pair = validatePair(await this.readResponse(response))
    if (this.lease.enabled) await this.claimOwnership(generation)
    this.accept(pair, generation)
    return pair.user
  }

  async register(input: RegisterInput): Promise<User> {
    const response = await this.fetchResponse('/auth/register', {
      method: 'POST',
      body: JSON.stringify(input),
    })
    const user = await this.readResponse<unknown>(response)
    if (!isUser(user))
      throw new ApiError('账号资料未能正确返回，请尝试登录。', 502, 'INVALID_RESPONSE')
    return user
  }

  async refresh(): Promise<TokenPair> {
    if (this.refreshFlight) return this.refreshFlight
    const generation = this.generation
    const refreshToken = this.refreshToken
    if (!refreshToken) throw new ApiError('请先登录。', 401, 'AUTH_REQUIRED')
    const flight = (async () => {
      try {
        if (this.lease.enabled) await this.claimOwnership(generation)
        const response = await this.fetchResponse('/auth/refresh', {
          method: 'POST',
          body: JSON.stringify({ refresh_token: refreshToken }),
        })
        const pair = validatePair(await this.readResponse(response))
        this.accept(pair, generation)
        return pair
      } catch (error) {
        // Transient failures must not pretend the session was revoked.
        if (
          generation === this.generation &&
          error instanceof ApiError &&
          (error.status === 401 || error.code === 'USER_DISABLED')
        ) {
          this.forgetSession(error.status === 401 ? '登录已失效，请重新登录。' : error.message)
        }
        throw error
      }
    })()
    this.refreshFlight = flight
    try {
      return await flight
    } finally {
      if (this.refreshFlight === flight) this.refreshFlight = null
    }
  }

  private async protectedResponse(
    path: string,
    init: RequestInit,
    generation: number,
    timeoutMs?: number,
  ): Promise<Response> {
    if (!this.accessToken) await this.refresh()
    this.assertCurrent(generation)
    const usedToken = this.accessToken
    let response = await this.fetchResponse(
      path,
      { ...init, headers: { ...init.headers, Authorization: `Bearer ${usedToken}` } },
      timeoutMs,
    )
    this.assertCurrent(generation)
    if (response.status === 401) {
      // A late 401 may refer to the previous access token: reuse the new one.
      if (this.accessToken === usedToken) await this.refresh()
      this.assertCurrent(generation)
      response = await this.fetchResponse(
        path,
        { ...init, headers: { ...init.headers, Authorization: `Bearer ${this.accessToken}` } },
        timeoutMs,
      )
    }
    return response
  }

  private async readProtected<T>(response: Response, generation: number): Promise<T> {
    try {
      const result = await this.readResponse<T>(response)
      this.assertCurrent(generation)
      return result
    } catch (error) {
      if (
        generation === this.generation &&
        error instanceof ApiError &&
        (error.status === 401 || error.code === 'USER_DISABLED')
      ) {
        this.forgetSession(error.status === 401 ? '登录已失效，请重新登录。' : error.message)
      }
      throw error
    }
  }

  private async protectedRequest<T>(
    path: string,
    init: RequestInit = {},
    timeoutMs?: number,
  ): Promise<T> {
    const generation = this.generation
    const response = await this.protectedResponse(path, init, generation, timeoutMs)
    return this.readProtected<T>(response, generation)
  }

  private async protectedBlob(path: string): Promise<Blob> {
    const generation = this.generation
    const response = await this.protectedResponse(path, {}, generation, SLOW_ADMIN_TIMEOUT_MS)
    if (!response.ok) await this.readProtected<never>(response, generation)
    const blob = await response.blob()
    this.assertCurrent(generation)
    return blob
  }

  async getProfile(): Promise<User> {
    const generation = this.generation
    const user = await this.protectedRequest<unknown>('/users/me')
    // Recheck at the public method boundary, after its final await.
    this.assertCurrent(generation)
    if (!isUser(user))
      throw new ApiError('账号资料未能正确返回，请稍后重试。', 502, 'INVALID_RESPONSE')
    this.publish({ user })
    return user
  }

  async updateProfile(input: Partial<ProfileInput>): Promise<User> {
    const generation = this.generation
    const user = await this.protectedRequest<unknown>('/users/me', {
      method: 'PATCH',
      body: JSON.stringify(input),
    })
    this.assertCurrent(generation)
    if (!isUser(user))
      throw new ApiError('账号资料未能正确返回，请稍后重试。', 502, 'INVALID_RESPONSE')
    this.publish({ user })
    return user
  }

  async listUsers(query: UserListQuery = {}): Promise<UserPage> {
    const params = pageParams(query)
    if (query.q?.trim()) params.set('q', query.q.trim())
    if (query.role) params.set('role', query.role)
    if (query.status) params.set('status', query.status)
    const result = await this.protectedRequest<Partial<UserPage> | null>(`/admin/users?${params}`)
    if (
      !result ||
      !Array.isArray(result.items) ||
      !result.items.every(isUser) ||
      !Number.isSafeInteger(result.total) ||
      result.total! < 0 ||
      !Number.isSafeInteger(result.page) ||
      result.page! < 1 ||
      !Number.isSafeInteger(result.page_size) ||
      result.page_size! < 1 ||
      result.page_size! > 100
    )
      throw new ApiError('用户列表未能正确返回，请稍后重试。', 502, 'INVALID_RESPONSE')
    return result as UserPage
  }

  async getUser(id: string): Promise<User> {
    const result = await this.protectedRequest<unknown>(`/admin/users/${encodeURIComponent(id)}`)
    if (!isUser(result))
      throw new ApiError('用户资料未能正确返回，请稍后重试。', 502, 'INVALID_RESPONSE')
    return result
  }

  async setUserStatus(id: string, status: User['status']): Promise<User> {
    const result = await this.protectedRequest<unknown>(
      `/admin/users/${encodeURIComponent(id)}/status`,
      {
        method: 'PATCH',
        body: JSON.stringify({ status }),
      },
    )
    if (!isUser(result))
      throw new ApiError('用户资料未能正确返回，请稍后重试。', 502, 'INVALID_RESPONSE')
    return result
  }

  async search(input: SearchInput): Promise<SearchOutcome> {
    const result = await this.protectedRequest<SearchOutcome | null>('/search', {
      method: 'POST',
      body: JSON.stringify(input),
    })
    if (!result || !Array.isArray(result.results))
      throw new ApiError('检索结果未能正确返回，请稍后重试。', 502, 'INVALID_RESPONSE')
    return result
  }

  async createChatSession(signal?: AbortSignal): Promise<ChatSessionCreated> {
    const result = await this.protectedRequest<ChatSessionCreated | null>('/chat/sessions', {
      method: 'POST',
      signal,
    })
    if (typeof result?.id !== 'string' || !result.id)
      throw new ApiError('会话未能正确创建，请稍后重试。', 502, 'INVALID_RESPONSE')
    return result
  }

  async getChatSession(
    id: string,
    page?: { before: number; through: number },
  ): Promise<ChatSessionHistory> {
    const query = page
      ? '?' +
        new URLSearchParams({ before_seq: String(page.before), through_seq: String(page.through) })
      : ''
    const result = await this.protectedRequest<ChatSessionHistory | null>(
      `/chat/sessions/${encodeURIComponent(id)}${query}`,
    )
    if (result?.id !== id || !Array.isArray(result.turns))
      throw new ApiError('会话记录未能正确返回，请稍后重试。', 502, 'INVALID_RESPONSE')
    for (const turn of result.turns) {
      const answer = turn?.result
      if (answer && !isChatVerifiedSummary(answer.verified)) delete answer.verified
    }
    return result
  }

  async listChatSessions(input: {
    archived: boolean
    query: string
    pinned?: boolean
    limit?: number
    cursor?: string
    signal?: AbortSignal
  }): Promise<ChatSessionList> {
    const params = new URLSearchParams({ archived: String(input.archived), q: input.query })
    if (input.pinned !== undefined) params.set('pinned', String(input.pinned))
    if (input.limit !== undefined) params.set('limit', String(input.limit))
    if (input.cursor) params.set('cursor', input.cursor)
    const result = await this.protectedRequest<ChatSessionList | null>(`/chat/sessions?${params}`, {
      signal: input.signal,
    })
    if (!result || !Array.isArray(result.items))
      throw new ApiError('会话列表未能正确返回，请稍后重试。', 502, 'INVALID_RESPONSE')
    return result
  }

  async updateChatSession(id: string, update: ChatSessionUpdate): Promise<ChatSessionSummary> {
    const result = await this.protectedRequest<ChatSessionSummary | null>(
      `/chat/sessions/${encodeURIComponent(id)}`,
      { method: 'PATCH', body: JSON.stringify(update) },
    )
    if (result?.id !== id)
      throw new ApiError('会话更新未能确认，请重新加载。', 502, 'INVALID_RESPONSE')
    return result
  }

  async deleteChatSession(id: string): Promise<void> {
    try {
      await this.protectedRequest<void>(`/chat/sessions/${encodeURIComponent(id)}`, {
        method: 'DELETE',
      })
    } catch (error) {
      if (!(error instanceof ApiError && error.code === 'CHAT_SESSION_NOT_FOUND')) throw error
    }
  }

  async uploadChatAttachment(file: File, signal?: AbortSignal): Promise<ChatAttachment> {
    const form = new FormData()
    form.append('file', file)
    return this.protectedRequest<ChatAttachment>(
      '/chat/attachments',
      {
        method: 'POST',
        body: form,
        signal,
      },
      CHAT_TIMEOUT_MS,
    )
  }

  async askStream(
    question: string,
    onUpdate: (update: ChatStreamUpdate) => void,
    signal?: AbortSignal,
    sessionId?: string,
    requestId?: string,
    attachmentIds?: string[],
  ): Promise<ChatOutcome> {
    const generation = this.generation
    const deadline = AbortSignal.timeout(CHAT_TIMEOUT_MS)
    const streamSignal = signal ? AbortSignal.any([signal, deadline]) : deadline
    const incomplete = () => new ApiError('回答连接已中断，请重试。', 0, 'CHAT_STREAM_INTERRUPTED')
    try {
      const response = await this.protectedResponse(
        '/chat/stream',
        {
          method: 'POST',
          headers: { Accept: 'text/event-stream', 'X-Answer-Delivery': 'preview-v2' },
          body: JSON.stringify({
            question,
            session_id: sessionId,
            request_id: requestId,
            ...(attachmentIds?.length ? { attachment_ids: attachmentIds } : {}),
          }),
          signal: streamSignal,
        },
        generation,
        CHAT_TIMEOUT_MS,
      )
      if (!response.ok) await this.readProtected<never>(response, generation)
      if (
        !response.headers.get('content-type')?.startsWith('text/event-stream') ||
        !response.body
      ) {
        throw incomplete()
      }
      for await (const message of readChatStream(response.body, streamSignal, sessionId)) {
        this.assertCurrent(generation)
        if (message.type === 'done') return message.result
        if (message.type === 'error') {
          throw new ApiError(message.message, 503, message.code, message.requestId)
        }
        onUpdate(message)
      }
      throw incomplete()
    } catch (error) {
      if (signal?.aborted) throw new ApiError('已停止生成。', 0, 'REQUEST_CANCELLED')
      if (deadline.aborted) throw new ApiError('生成回答超时，请重试。', 0, 'CHAT_TIMEOUT')
      if (error instanceof ApiError) throw error
      throw incomplete()
    }
  }

  async getChatReference(chunkId: number): Promise<ChatReference> {
    const result = await this.protectedRequest<ChatReference | null>(
      `/chat/references/chunk/${chunkId}`,
    )
    if (!result || result.chunk_id !== chunkId || typeof result.content !== 'string')
      throw new ApiError('引用未能正确返回，请稍后重试。', 502, 'INVALID_RESPONSE')
    return result
  }

  async getChatVersionReference(versionId: string): Promise<ChatVersionReference> {
    const result = await this.protectedRequest<ChatVersionReference | null>(
      `/chat/references/version/${encodeURIComponent(versionId)}`,
    )
    if (result?.kind !== 'version' || result.version?.id !== versionId)
      throw new ApiError('版本引用未能正确返回，请稍后重试。', 502, 'INVALID_RESPONSE')
    return result
  }

  async listPipelines(): Promise<PipelineInfo[]> {
    const result = await this.protectedRequest<unknown>('/search/pipelines')
    if (!Array.isArray(result))
      throw new ApiError('检索方案未能正确返回，请稍后重试。', 502, 'INVALID_RESPONSE')
    return result as PipelineInfo[]
  }

  async listVersionPipelines(versionId: string): Promise<VersionPipeline[]> {
    const result = await this.protectedRequest<unknown>(`${versionPath(versionId)}/pipelines`)
    if (!Array.isArray(result))
      throw new ApiError('方案状态未能正确返回，请稍后重试。', 502, 'INVALID_RESPONSE')
    return result as VersionPipeline[]
  }

  async buildVersionPipeline(versionId: string, name: string): Promise<ImportJob> {
    const result = await this.protectedRequest<unknown>(
      `${versionPath(versionId)}/pipelines/${encodeURIComponent(name)}`,
      { method: 'POST' },
    )
    return validateRecord(result, '任务信息')
  }

  /** 页面图片需要鉴权，先取回 Blob 再显示。 */
  fetchSearchImage(chunkId: number): Promise<Blob> {
    return this.protectedBlob(`/search/images/${chunkId}`)
  }

  async listDocuments(query: DocumentListQuery = {}): Promise<Page<DocumentSummary>> {
    const params = pageParams(query)
    if (query.q?.trim()) params.set('q', query.q.trim())
    if (query.published !== undefined) params.set('published', String(query.published))
    if (query.category?.trim()) params.set('category', query.category.trim())
    if (query.tag?.trim()) params.set('tag', query.tag.trim())
    const result = await this.protectedRequest<unknown>(`/admin/documents?${params}`)
    return validatePage(result, hasId, '制度列表')
  }

  async getDocument(id: string): Promise<DocumentSummary> {
    return validateRecord(await this.protectedRequest<unknown>(documentPath(id)), '制度信息')
  }

  async updateDocument(
    id: string,
    input: { title?: string; issuer?: string | null; category?: string | null; tags?: string[] },
  ): Promise<DocumentSummary> {
    const result = await this.protectedRequest<unknown>(documentPath(id), {
      method: 'PATCH',
      body: JSON.stringify(input),
    })
    return validateRecord(result, '制度信息')
  }

  async deleteDocument(id: string): Promise<void> {
    await this.protectedRequest<void>(documentPath(id), { method: 'DELETE' }, SLOW_ADMIN_TIMEOUT_MS)
  }

  async getLibraryFacets(signal?: AbortSignal): Promise<LibraryFacetsResponse> {
    const result = await this.protectedRequest<LibraryFacetsResponse | null>('/library/facets', {
      signal,
    })
    if (!result || !Array.isArray(result.categories) || !Array.isArray(result.tags))
      throw new ApiError('制度分类信息未能正确返回，请稍后重试。', 502, 'INVALID_RESPONSE')
    return result
  }

  async listLibraryDocuments(
    query: LibraryListQuery = {},
    signal?: AbortSignal,
  ): Promise<Page<LibraryDocumentSummary>> {
    const params = pageParams(query)
    if (query.q?.trim()) params.set('q', query.q.trim())
    if (query.category?.trim()) params.set('category', query.category.trim())
    if (query.tag?.trim()) params.set('tag', query.tag.trim())
    if (query.validity_status) params.set('validity_status', query.validity_status)
    if (query.include_repealed !== undefined)
      params.set('include_repealed', String(query.include_repealed))
    const result = await this.protectedRequest<unknown>(`/library?${params}`, { signal })
    return validatePage(result, hasId, '制度库列表')
  }

  async getLibraryDocument(id: string): Promise<LibraryDocumentSummary> {
    return validateRecord(
      await this.protectedRequest<unknown>(`/library/${encodeURIComponent(id)}`),
      '制度详情',
    )
  }

  async listLibraryChunks(
    documentId: string,
    query: { page?: number; page_size?: number; q?: string } = {},
  ): Promise<Page<DocumentChunk>> {
    const params = pageParams(query)
    if (query.q?.trim()) params.set('q', query.q.trim())
    const result = await this.protectedRequest<unknown>(
      `/library/${encodeURIComponent(documentId)}/chunks?${params}`,
    )
    return validatePage(
      result,
      (item) => typeof (item as { id?: unknown } | null)?.id === 'number',
      '条文列表',
    )
  }

  async listLibraryVersions(documentId: string): Promise<ComparableVersionsResponse> {
    return validateRecord(
      await this.protectedRequest<unknown>(`/library/${encodeURIComponent(documentId)}/versions`),
      '制度版本列表',
    )
  }

  async diffLibraryVersions(
    documentId: string,
    query: { base_version_id?: string; target_version_id?: string } = {},
  ): Promise<VersionDiffResponse> {
    const params = new URLSearchParams()
    if (query.base_version_id) params.set('base_version_id', query.base_version_id)
    if (query.target_version_id) params.set('target_version_id', query.target_version_id)
    const suffix = params.toString() ? `?${params}` : ''
    return validateRecord(
      await this.protectedRequest<unknown>(
        `/library/${encodeURIComponent(documentId)}/diff${suffix}`,
      ),
      '新旧版本条文对比',
    )
  }

  async getGraphOverview(
    query: GraphOverviewQuery = {},
    signal?: AbortSignal,
  ): Promise<GraphResponse> {
    const params = new URLSearchParams()
    if (query.q?.trim()) params.set('q', query.q.trim())
    if (query.category?.trim()) params.set('category', query.category.trim())
    if (query.tag?.trim()) params.set('tag', query.tag.trim())
    if (query.validity_status) params.set('validity_status', query.validity_status)
    if (query.include_repealed !== undefined)
      params.set('include_repealed', String(query.include_repealed))
    if (query.external !== undefined) params.set('external', String(query.external))
    if (query.limit) params.set('limit', String(query.limit))
    return validateGraph(
      await this.protectedRequest<unknown>(`/graph/overview?${params}`, { signal }),
    )
  }

  async getGraphSubgraph(
    documentIds: readonly string[],
    signal?: AbortSignal,
  ): Promise<GraphResponse> {
    const params = new URLSearchParams()
    for (const id of documentIds) params.append('document_ids', id)
    return validateGraph(
      await this.protectedRequest<unknown>(`/graph/subgraph?${params}`, { signal }),
    )
  }

  async getGraphNeighborhood(
    documentId: string,
    depth = 1,
    signal?: AbortSignal,
  ): Promise<GraphResponse> {
    return validateGraph(
      await this.protectedRequest<unknown>(
        `/graph/documents/${encodeURIComponent(documentId)}?depth=${depth}`,
        { signal },
      ),
    )
  }

  async getGraphClauses(documentId: string, signal?: AbortSignal): Promise<DocumentClauses> {
    const result = await this.protectedRequest<DocumentClauses | null>(
      `/graph/documents/${encodeURIComponent(documentId)}/clauses`,
      { signal },
    )
    if (!result || typeof result.outgoing !== 'object' || typeof result.incoming !== 'object')
      throw new ApiError('条文关系未能正确返回，请稍后重试。', 502, 'INVALID_RESPONSE')
    return result
  }

  async getGraphCitations(
    documentId: string,
    article: string,
    signal?: AbortSignal,
  ): Promise<IncomingCitations> {
    const params = new URLSearchParams({ article })
    const result = await this.protectedRequest<IncomingCitations | null>(
      `/graph/documents/${encodeURIComponent(documentId)}/citations?${params}`,
      { signal },
    )
    if (!result || !Array.isArray(result.items))
      throw new ApiError('引用情况未能正确返回，请稍后重试。', 502, 'INVALID_RESPONSE')
    return result
  }

  async getGraphEdge(edgeId: number, signal?: AbortSignal): Promise<GraphEdgeEvidence> {
    const result = await this.protectedRequest<GraphEdgeEvidence | null>(`/graph/edges/${edgeId}`, {
      signal,
    })
    if (!result || result.id !== edgeId || typeof result.excerpt !== 'string')
      throw new ApiError('关系依据未能正确返回，请稍后重试。', 502, 'INVALID_RESPONSE')
    return result
  }

  async getGraphSummary(): Promise<GraphSummary> {
    const result = await this.protectedRequest<GraphSummary | null>('/admin/graph/summary')
    if (!result || typeof result.total !== 'number')
      throw new ApiError('关系统计未能正确返回，请稍后重试。', 502, 'INVALID_RESPONSE')
    return result
  }

  async getGraphDuplicates(): Promise<DuplicateGroup[]> {
    const result = await this.protectedRequest<{ groups?: DuplicateGroup[] } | null>(
      '/admin/graph/duplicates',
    )
    if (!result || !Array.isArray(result.groups))
      throw new ApiError('同名制度未能正确返回，请稍后重试。', 502, 'INVALID_RESPONSE')
    return result.groups
  }

  async listGraphRelations(query: GraphRelationQuery = {}): Promise<Page<AdminRelation>> {
    const params = pageParams(query)
    if (query.q?.trim()) params.set('q', query.q.trim())
    if (query.relation_type) params.set('relation_type', query.relation_type)
    if (query.method) params.set('method', query.method)
    if (query.review_status) params.set('review_status', query.review_status)
    if (query.max_confidence !== undefined)
      params.set('max_confidence', String(query.max_confidence))
    if (query.unresolved !== undefined) params.set('unresolved', String(query.unresolved))
    const result = await this.protectedRequest<unknown>(`/admin/graph/relations?${params}`)
    return validatePage(
      result,
      (item) => typeof (item as { id?: unknown } | null)?.id === 'number',
      '关系列表',
    )
  }

  async reviewGraphRelation(id: number, input: RelationReviewInput): Promise<AdminRelation> {
    const result = await this.protectedRequest<AdminRelation | null>(
      `/admin/graph/relations/${id}`,
      { method: 'PATCH', body: JSON.stringify(input) },
    )
    if (!result || result.id !== id)
      throw new ApiError('关系未能正确返回，请稍后重试。', 502, 'INVALID_RESPONSE')
    return result
  }

  async createGraphRelation(input: RelationCreateInput): Promise<AdminRelation> {
    const result = await this.protectedRequest<AdminRelation | null>('/admin/graph/relations', {
      method: 'POST',
      body: JSON.stringify(input),
    })
    if (!result || typeof result.id !== 'number')
      throw new ApiError('关系未能正确返回，请稍后重试。', 502, 'INVALID_RESPONSE')
    return result
  }

  async deleteGraphRelation(id: number): Promise<void> {
    await this.protectedRequest<unknown>(`/admin/graph/relations/${id}`, { method: 'DELETE' })
  }

  async confirmAllGraphRelations(
    input: RelationBatchConfirmInput = {},
  ): Promise<RelationBatchConfirmResult> {
    const result = await this.protectedRequest<RelationBatchConfirmResult | null>(
      '/admin/graph/relations/confirm-all',
      { method: 'POST', body: JSON.stringify(input) },
      SLOW_ADMIN_TIMEOUT_MS,
    )
    if (!result || typeof result.confirmed_count !== 'number')
      throw new ApiError('批量确认结果未能正确返回，请稍后重试。', 502, 'INVALID_RESPONSE')
    return result
  }

  async listVersions(documentId: string): Promise<DocumentVersion[]> {
    const result = await this.protectedRequest<unknown>(`${documentPath(documentId)}/versions`)
    if (!Array.isArray(result) || !result.every(hasId))
      throw new ApiError('版本列表未能正确返回，请稍后重试。', 502, 'INVALID_RESPONSE')
    return result as DocumentVersion[]
  }

  async getVersion(id: string): Promise<DocumentVersion> {
    return validateRecord(await this.protectedRequest<unknown>(versionPath(id)), '版本信息')
  }

  async updateVersion(id: string, input: Partial<VersionMetadata>): Promise<DocumentVersion> {
    const result = await this.protectedRequest<unknown>(versionPath(id), {
      method: 'PATCH',
      body: JSON.stringify(input),
    })
    return validateRecord(result, '版本信息')
  }

  async listChunks(
    versionId: string,
    query: { page?: number; page_size?: number } = {},
  ): Promise<Page<DocumentChunk>> {
    const result = await this.protectedRequest<unknown>(
      `${versionPath(versionId)}/chunks?${pageParams(query)}`,
    )
    return validatePage(
      result,
      (item) => typeof (item as { id?: unknown } | null)?.id === 'number',
      '切片列表',
    )
  }

  async updateChunk(
    versionId: string,
    chunkId: number,
    input: ChunkUpdate,
  ): Promise<DocumentChunk> {
    const result = await this.protectedRequest<unknown>(
      `${versionPath(versionId)}/chunks/${encodeURIComponent(String(chunkId))}`,
      {
        method: 'PATCH',
        body: JSON.stringify(input),
      },
    )
    return validateRecord(result, '切片信息')
  }

  /** 原文接口需要鉴权，不能直接作为 iframe 地址，所以先取回 Blob。 */
  fetchVersionFile(id: string, variant: 'original' | 'pdf'): Promise<Blob> {
    return this.protectedBlob(`${versionPath(id)}/file?variant=${variant}`)
  }

  async createImport(form: FormData): Promise<ImportJob> {
    const result = await this.protectedRequest<unknown>(
      '/admin/imports',
      { method: 'POST', body: form },
      UPLOAD_TIMEOUT_MS,
    )
    return validateRecord(result, '导入任务')
  }

  async listJobs(query: JobListQuery = {}): Promise<Page<ImportJob>> {
    const params = pageParams(query)
    if (query.status) params.set('status', query.status)
    if (query.kind) params.set('kind', query.kind)
    if (query.document_id) params.set('document_id', query.document_id)
    const result = await this.protectedRequest<unknown>(`/admin/imports?${params}`)
    return validatePage(result, hasId, '任务列表')
  }

  async listImportTasks(query: ImportTaskListQuery = {}): Promise<ImportTaskPage> {
    const params = pageParams(query)
    if (query.status) params.set('status', query.status)
    if (query.q?.trim()) params.set('q', query.q.trim())
    if (query.document_id) params.set('document_id', query.document_id)
    const result = await this.protectedRequest<unknown>(`/admin/imports/tasks?${params}`)
    const page = validatePage<ImportTask>(
      result,
      (item) => typeof (item as { version_id?: unknown } | null)?.version_id === 'string',
      '导入任务列表',
    )
    const readyCount = (result as { ready_count?: unknown } | null)?.ready_count
    return {
      ...page,
      ready_count: typeof readyCount === 'number' ? readyCount : 0,
    }
  }

  async getJob(id: string): Promise<ImportJob> {
    const result = await this.protectedRequest<unknown>(`/admin/imports/${encodeURIComponent(id)}`)
    return validateRecord(result, '任务信息')
  }

  async retryJob(id: string): Promise<ImportJob> {
    const result = await this.protectedRequest<unknown>(
      `/admin/imports/${encodeURIComponent(id)}/retry`,
      { method: 'POST' },
    )
    return validateRecord(result, '任务信息')
  }

  async reparseVersion(id: string, options?: ParseOptions): Promise<ImportJob> {
    const result = await this.protectedRequest<unknown>(`${versionPath(id)}/reparse`, {
      method: 'POST',
      ...(options ? { body: JSON.stringify(options) } : {}),
    })
    return validateRecord(result, '任务信息')
  }

  async approveVersion(id: string): Promise<ImportJob> {
    const result = await this.protectedRequest<unknown>(`${versionPath(id)}/approve`, {
      method: 'POST',
    })
    return validateRecord(result, '任务信息')
  }

  async publishVersion(id: string): Promise<DocumentVersion> {
    const result = await this.protectedRequest<unknown>(
      `${versionPath(id)}/publish`,
      { method: 'POST' },
      SLOW_ADMIN_TIMEOUT_MS,
    )
    return validateRecord(result, '版本信息')
  }

  async publishAllReadyVersions(): Promise<BatchPublishResult> {
    const result = await this.protectedRequest<BatchPublishResult | null>(
      '/admin/versions/publish-all',
      { method: 'POST' },
      SLOW_ADMIN_TIMEOUT_MS,
    )
    if (!result || typeof result.published_count !== 'number')
      throw new ApiError('批量发布结果未能正确返回，请稍后重试。', 502, 'INVALID_RESPONSE')
    return result
  }

  async withdrawVersion(id: string): Promise<DocumentVersion> {
    const result = await this.protectedRequest<unknown>(
      `${versionPath(id)}/withdraw`,
      { method: 'POST' },
      SLOW_ADMIN_TIMEOUT_MS,
    )
    return validateRecord(result, '版本信息')
  }

  async deleteVersion(id: string): Promise<void> {
    await this.protectedRequest<void>(versionPath(id), { method: 'DELETE' }, SLOW_ADMIN_TIMEOUT_MS)
  }

  async getFavoriteTree(signal?: AbortSignal): Promise<FavoriteTreeResponse> {
    const result = await this.protectedRequest<FavoriteTreeResponse | null>('/favorites/tree', {
      signal,
    })
    if (!result || !Array.isArray(result.folders))
      throw new ApiError('收藏夹目录未能正确返回，请稍后重试。', 502, 'INVALID_RESPONSE')
    return result
  }

  async lookupFavorites(keys: string[], signal?: AbortSignal): Promise<FavoriteLookupResponse> {
    const cleaned = keys.map((key) => key.trim()).filter(Boolean)
    if (!cleaned.length) return { items: {} }
    const params = new URLSearchParams({ keys: cleaned.join(',') })
    const result = await this.protectedRequest<FavoriteLookupResponse | null>(
      `/favorites/lookup?${params}`,
      { signal },
    )
    if (!result || typeof result.items !== 'object' || result.items === null)
      throw new ApiError('收藏状态未能正确返回，请稍后重试。', 502, 'INVALID_RESPONSE')
    return result
  }

  async listFavorites(
    query: {
      folder_id?: string | null
      scope?: 'root' | 'all'
      q?: string
      kind?: FavoriteKind | null
      signal?: AbortSignal
    } = {},
  ): Promise<FavoriteListResponse> {
    const params = new URLSearchParams()
    if (query.folder_id) params.set('folder_id', query.folder_id)
    if (query.scope) params.set('scope', query.scope)
    if (query.q?.trim()) params.set('q', query.q.trim())
    if (query.kind) params.set('kind', query.kind)
    const suffix = params.toString() ? `?${params}` : ''
    const result = await this.protectedRequest<FavoriteListResponse | null>(`/favorites${suffix}`, {
      signal: query.signal,
    })
    if (!result || !Array.isArray(result.folders) || !Array.isArray(result.items))
      throw new ApiError('收藏列表未能正确返回，请稍后重试。', 502, 'INVALID_RESPONSE')
    return result
  }

  async createFavoriteFolder(input: FavoriteFolderCreateInput): Promise<FavoriteFolderSummary> {
    const result = await this.protectedRequest<unknown>('/favorites/folders', {
      method: 'POST',
      body: JSON.stringify(input),
    })
    return validateRecord(result, '收藏文件夹')
  }

  async updateFavoriteFolder(
    id: string,
    input: FavoriteFolderUpdateInput,
  ): Promise<FavoriteFolderSummary> {
    const result = await this.protectedRequest<unknown>(
      `/favorites/folders/${encodeURIComponent(id)}`,
      {
        method: 'PATCH',
        body: JSON.stringify(input),
      },
    )
    return validateRecord(result, '收藏文件夹')
  }

  async deleteFavoriteFolder(id: string): Promise<void> {
    await this.protectedRequest<void>(`/favorites/folders/${encodeURIComponent(id)}`, {
      method: 'DELETE',
    })
  }

  async createFavorite(input: FavoriteCreateInput): Promise<FavoriteItem> {
    const result = await this.protectedRequest<unknown>('/favorites', {
      method: 'POST',
      body: JSON.stringify(input),
    })
    return validateRecord(result, '收藏项')
  }

  async updateFavorite(id: string, input: FavoriteUpdateInput): Promise<FavoriteItem> {
    const result = await this.protectedRequest<unknown>(`/favorites/${encodeURIComponent(id)}`, {
      method: 'PATCH',
      body: JSON.stringify(input),
    })
    return validateRecord(result, '收藏项')
  }

  async deleteFavorite(id: string): Promise<void> {
    await this.protectedRequest<void>(`/favorites/${encodeURIComponent(id)}`, {
      method: 'DELETE',
    })
  }

  async batchDeleteFavorites(input: { folder_ids?: string[]; item_ids?: string[] }): Promise<void> {
    await this.protectedRequest<void>('/favorites/batch-delete', {
      method: 'POST',
      body: JSON.stringify({
        folder_ids: input.folder_ids ?? [],
        item_ids: input.item_ids ?? [],
      }),
    })
  }

  async batchMoveFavorites(input: {
    folder_ids?: string[]
    item_ids?: string[]
    target_folder_id: string | null
  }): Promise<void> {
    await this.protectedRequest<void>('/favorites/batch-move', {
      method: 'POST',
      body: JSON.stringify({
        folder_ids: input.folder_ids ?? [],
        item_ids: input.item_ids ?? [],
        target_folder_id: input.target_folder_id,
      }),
    })
  }

  async listCrawlSources(): Promise<CrawlSource[]> {
    const result = await this.protectedRequest<unknown>('/admin/crawler/sources')
    if (!Array.isArray(result))
      throw new ApiError('采集源列表未能正确返回，请稍后重试。', 502, 'INVALID_RESPONSE')
    return result as CrawlSource[]
  }

  async createCrawlSource(input: CrawlSourcePayload): Promise<CrawlSource> {
    const result = await this.protectedRequest<unknown>('/admin/crawler/sources', {
      method: 'POST',
      body: JSON.stringify(input),
    })
    return validateRecord(result, '采集源')
  }

  async updateCrawlSource(id: string, input: CrawlSourceUpdatePayload): Promise<CrawlSource> {
    const result = await this.protectedRequest<unknown>(
      `/admin/crawler/sources/${encodeURIComponent(id)}`,
      {
        method: 'PATCH',
        body: JSON.stringify(input),
      },
    )
    return validateRecord(result, '采集源')
  }

  async deleteCrawlSource(id: string): Promise<void> {
    await this.protectedRequest<void>(`/admin/crawler/sources/${encodeURIComponent(id)}`, {
      method: 'DELETE',
    })
  }

  async triggerCrawlSource(id: string): Promise<CrawlRun> {
    const result = await this.protectedRequest<unknown>(
      `/admin/crawler/sources/${encodeURIComponent(id)}/run`,
      { method: 'POST' },
    )
    return validateRecord(result, '同步任务')
  }

  async listCrawlRuns(query: CrawlRunListQuery = {}): Promise<CrawlRunPage> {
    const params = pageParams(query)
    if (query.source_id) params.set('source_id', query.source_id)
    if (query.status) params.set('status', query.status)
    const result = await this.protectedRequest<Partial<CrawlRunPage> | null>(
      `/admin/crawler/runs?${params}`,
    )
    if (
      !result ||
      !Array.isArray(result.items) ||
      !Number.isSafeInteger(result.total) ||
      !Number.isSafeInteger(result.page) ||
      !Number.isSafeInteger(result.page_size)
    )
      throw new ApiError('同步历史未能正确返回，请稍后重试。', 502, 'INVALID_RESPONSE')
    return result as CrawlRunPage
  }

  async getCrawlRun(runId: string): Promise<CrawlRunDetail> {
    const result = await this.protectedRequest<unknown>(
      `/admin/crawler/runs/${encodeURIComponent(runId)}`,
    )
    return validateRecord(result, '同步详情')
  }

  async logout(): Promise<void> {
    const generation = this.generation
    // Wait for an already-running refresh so logout uses its current access token.
    if (this.refreshFlight) await this.refreshFlight
    await this.protectedRequest<void>('/auth/logout', {
      method: 'POST',
    })
    this.assertCurrent(generation)
    this.forgetSession('已退出登录。')
  }

  dispose() {
    this.generation++
    this.lease.release()
  }
}

export function errorMessage(error: unknown): string {
  return error instanceof ApiError ? error.message : '操作暂时无法完成，请稍后重试。'
}
