export interface User {
  id: string
  username: string
  email: string
  role: 'user' | 'admin'
  status: 'active' | 'disabled'
  last_login_at: string | null
  created_at: string
  updated_at: string
}

export interface TokenPair {
  access_token: string
  refresh_token: string
  token_type: 'bearer'
  expires_in: number
  user: User
}

export type ProfileInput = Pick<User, 'username' | 'email'>

export interface UserListQuery {
  page?: number
  page_size?: number
  q?: string
  role?: User['role']
  status?: User['status']
}

export interface UserPage {
  items: User[]
  total: number
  page: number
  page_size: number
}

export interface RegisterInput {
  username: string
  email: string
  password: string
  confirm_password: string
}

export interface SessionSnapshot {
  user: User | null
  expiresAt: number | null
  hasSession: boolean
  notice: string | null
}

export interface Page<T> {
  items: T[]
  total: number
  page: number
  page_size: number
}

export type VersionStatus =
  'uploaded' | 'parsing' | 'parsed' | 'indexing' | 'ready' | 'published' | 'archived' | 'failed'
export type ValidityStatus = 'unknown' | 'effective' | 'not_yet_effective' | 'amended' | 'repealed'
export type ParseStatus = 'completed' | 'needs_ocr' | 'empty'
export type JobKind = 'parse' | 'index' | 'cleanup' | 'pipeline'
export type JobStatus = 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled'

export interface VersionBrief {
  id: string
  status: VersionStatus
  version_note: string | null
  validity_status: ValidityStatus
  published_at: string | null
  created_at: string
}

export interface DocumentSummary {
  id: string
  external_id: string | null
  title: string
  issuer: string | null
  category?: string | null
  tags?: string[]
  version_count: number
  published_version: VersionBrief | null
  latest_version: VersionBrief | null
  created_at: string
  updated_at: string
}

export interface DocumentListQuery {
  page?: number
  page_size?: number
  q?: string
  published?: boolean
  category?: string
  tag?: string
}

export interface FacetCount {
  name: string
  count: number
}

export interface LibraryFacetsResponse {
  total_documents: number
  total_chunks: number
  categories: FacetCount[]
  tags: FacetCount[]
  validity_counts: Record<string, number>
}

export interface LibraryPublishedVersion {
  id: string
  document_number: string | null
  version_note: string | null
  published_date: string | null
  effective_date: string | null
  validity_status: ValidityStatus
  validity_checked_at: string | null
  source_url: string | null
  page_count: number | null
  chunk_count: number
  published_at: string | null
}

export interface LibraryDocumentSummary {
  id: string
  title: string
  issuer: string | null
  category: string | null
  tags: string[]
  version: LibraryPublishedVersion
  updated_at: string
}

export interface LibraryListQuery {
  page?: number
  page_size?: number
  q?: string
  category?: string
  tag?: string
  validity_status?: ValidityStatus
  include_repealed?: boolean
}

export interface ImportJob {
  id: string
  version_id: string
  document_id: string
  document_title: string
  file_name: string
  kind: JobKind
  // 附加方案任务的入库方案名
  ingest: string | null
  status: JobStatus
  stage: string | null
  progress_current: number
  progress_total: number | null
  attempts: number
  max_attempts: number
  run_after: string
  error_code: string | null
  error_message: string | null
  created_at: string
  started_at: string | null
  finished_at: string | null
  updated_at: string
}

export interface JobListQuery {
  page?: number
  page_size?: number
  status?: JobStatus
  kind?: JobKind
  document_id?: string
}

export interface ImportTask {
  version_id: string
  document_id: string
  document_title: string
  file_name: string
  version_status: VersionStatus
  parse_status: ParseStatus | null
  published_at: string | null
  created_at: string
  updated_at: string
  latest_job_id: string
  parse_job: ImportJob | null
  index_job: ImportJob | null
  pipeline_jobs: ImportJob[]
  has_active_job: boolean
  can_approve: boolean
  can_publish: boolean
  can_retry: boolean
  replaces_published: boolean
}

export interface ImportTaskPage extends Page<ImportTask> {
  ready_count: number
}

export interface ImportTaskListQuery {
  page?: number
  page_size?: number
  status?: VersionStatus
  q?: string
  document_id?: string
}

export interface BatchPublishResult {
  published_count: number
  skipped_count: number
  failed_count: number
  published_version_ids: string[]
}

export interface ParseOptions {
  ocr: string
  chunker: string
  max_chunk_chars: number
  chunk_overlap: number
}

export interface VersionMetadata {
  document_number: string | null
  version_note: string | null
  published_date: string | null
  effective_date: string | null
  validity_status: ValidityStatus
  validity_checked_at: string | null
  source_url: string | null
  download_url: string | null
  expected_articles: number | null
}

export interface DocumentVersion extends VersionMetadata {
  id: string
  document_id: string
  status: VersionStatus
  file_name: string
  file_type: string
  size_bytes: number
  sha256: string
  has_pdf: boolean
  parse_options: Partial<ParseOptions>
  parser_version: string | null
  parse_status: ParseStatus | null
  page_count: number | null
  chunk_count: number
  parse_stats: Record<string, unknown> | null
  parse_warnings: string[] | null
  index_model: string | null
  indexed_at: string | null
  latest_job: ImportJob | null
  published_at: string | null
  created_at: string
  updated_at: string
}

export interface DocumentChunk {
  id: number
  ordinal: number
  external_id: string | null
  chapter: string
  section: string
  article: string
  heading: string
  part: number
  part_count: number
  content: string
  page_start: number | null
  page_end: number | null
  sources: string[]
}

export interface ChunkUpdate {
  chapter?: string
  section?: string
  article?: string
  heading?: string
  content?: string
}

export interface PipelineInfo {
  name: string
  label: string
  description: string
  ingest: string
  channels: string[]
  default: boolean
  available: boolean
  unavailable_reason: string | null
}

export type PipelineIndexStatus = 'not_built' | 'building' | 'ready' | 'failed'

export interface VersionPipeline {
  pipeline: PipelineInfo
  status: PipelineIndexStatus
  supported: boolean
  unit_count: number
  page_count: number | null
  index_model: string | null
  indexed_at: string | null
}

export interface SearchInput {
  query: string
  top_k?: number
  pipeline?: string
  document_ids?: string[]
  include_repealed?: boolean
  include_not_yet_effective?: boolean
  validity_status?: ValidityStatus
  rerank?: boolean
}

export interface SearchHit {
  chunk_id: number
  score: number
  dense_rank: number | null
  dense_score: number | null
  keyword_rank: number | null
  keyword_score: number | null
  visual_rank: number | null
  visual_score: number | null
  graph_rank?: number | null
  graph_score?: number | null
  rerank_rank?: number | null
  rerank_score?: number | null
  document: { id: string; title: string; issuer: string | null }
  version: {
    id: string
    document_number: string | null
    version_note: string | null
    published_date: string | null
    effective_date: string | null
    expiry_date?: string | null
    validity_status: ValidityStatus
    source_url: string | null
  }
  ordinal: number
  chapter: string
  section: string
  article: string
  heading: string
  content: string
  page_start: number | null
  page_end: number | null
  bbox: number[] | null
  modality: string | null
  has_image: boolean
  temporal_note?: string | null
  confidence?: SearchConfidence | null
}

export type SearchConfidenceLevel = 'high' | 'medium' | 'low'

export interface SearchConfidence {
  score: number
  level: SearchConfidenceLevel
  reasons: string[]
}

export interface SearchCoverage {
  as_of: string
  document_count: number
  version_count: number
  unique_hit_count: number
  gaps: string[]
}

export interface SearchOutcome {
  query: string
  pipeline: string
  results: SearchHit[]
  coverage?: SearchCoverage | null
  // Legacy payload only; not a rating for the complete result set.
  confidence?: SearchConfidence | null
}

export interface ComparableVersion {
  id: string
  status: 'published' | 'archived'
  version_note: string | null
  document_number: string | null
  published_date: string | null
  effective_date: string | null
  validity_status: ValidityStatus
  chunk_count: number
  created_at: string
}

export interface ComparableVersionsResponse {
  document_id: string
  document_title: string
  items: ComparableVersion[]
}

export interface ArticleDiffItem {
  article: string
  change_type: 'added' | 'removed' | 'modified' | 'unchanged'
  base_chapter: string
  target_chapter: string
  base_content: string | null
  target_content: string | null
  diff_lines: string[]
}

export interface VersionDiffResponse {
  document_id: string
  document_title: string
  base_version: ComparableVersion
  target_version: ComparableVersion
  summary: {
    total_base: number
    total_target: number
    added_count: number
    removed_count: number
    modified_count: number
    unchanged_count: number
  }
  items: ArticleDiffItem[]
}

type ChatSource = Pick<
  SearchHit,
  | 'chunk_id'
  | 'document'
  | 'version'
  | 'chapter'
  | 'section'
  | 'article'
  | 'heading'
  | 'page_start'
  | 'page_end'
>

interface ChatChunkCitation extends ChatSource {
  kind?: 'chunk'
  number: number
}

export interface ChatReference extends ChatSource {
  content: string
}

export interface ChatVersionReference {
  kind: 'version'
  document: SearchHit['document']
  version: SearchHit['version'] & { validity_checked_at: string | null }
}

interface ChatVersionCitation extends ChatVersionReference {
  number: number
}

export type ChatCitation = ChatChunkCitation | ChatVersionCitation

export interface ChatEvidenceReview {
  state: 'linked' | 'needs_review' | 'insufficient'
  notes: string[]
}

export type ChatAnswerCheckState =
  'verified' | 'conflict' | 'insufficient' | 'unchecked' | 'not_applicable'

export interface ChatAnswerCheck {
  subject: string
  state: ChatAnswerCheckState
  detail: string
  citations: number[]
}

export interface ChatAttachment {
  id: string
  file_name: string
  file_type: string
  char_count: number
  page_count: number | null
  ocr_used: boolean
  truncated: boolean
  excerpt: string
}

export interface ChatVerifiedSummary {
  kind: 'decision' | 'article' | 'status'
  title: string
  metrics: [string, string][]
}

export interface ChatAnswerContent {
  verified?: ChatVerifiedSummary
  answer: string
  citations: ChatCitation[]
  as_of?: string | null
  checks?: ChatAnswerCheck[] | null
  evidence_review?: ChatEvidenceReview | null
}

export interface ChatOutcome extends ChatAnswerContent {
  status: 'answered' | 'partial' | 'insufficient_evidence'
  turn_id?: string
}

export type ChatStepState = 'running' | 'completed' | 'failed' | 'interrupted'

interface ChatModelStep {
  attempt: number
  state: ChatStepState
}

export interface ChatToolStep {
  id: string
  tool:
    | 'search_knowledge'
    | 'get_article'
    | 'get_document_status'
    | 'get_related_documents'
    | 'compare_document_versions'
    | 'calculate_regulatory_ratio'
    | 'get_document_outline'
    | 'reuse_answer_evidence'
  state: ChatStepState
  target?: string | null
  summary?: string | null
}

export type ChatExecutionStep = ChatModelStep | ChatToolStep

export interface ChatTurn {
  id: string
  question: string
  state: 'running' | 'completed' | 'interrupted' | 'failed'
  result: ChatOutcome | null
  execution?: ChatExecutionStep[]
  tool_steps?: ChatToolStep[]
}

export interface ChatSessionCreated {
  id: string
}

export interface ChatSessionSummary extends ChatSessionCreated {
  title: string
  archived: boolean
  pinned: boolean
  updated_at: string
}

export type ChatSessionUpdate = Partial<Pick<ChatSessionSummary, 'title' | 'archived' | 'pinned'>>

export interface ChatSessionList {
  items: ChatSessionSummary[]
  next_cursor: string | null
}

export interface ChatSessionHistory extends ChatSessionSummary {
  turns: ChatTurn[]
  through_seq: number
  next_before_seq: number | null
}

// Additional review data is available only for a complete single checkpoint.
// This is still a running turn until the independent done frame arrives.
export type ChatParagraph = Omit<ChatAnswerContent, 'answer'> & {
  type: 'paragraph'
  text: string
  status?: 'answered'
}

export interface ChatToolPreview {
  tool_id: string
  kind: 'ui:version-diff' | 'ui:calculator' | 'ui:deadline'
  spec: Record<string, unknown> | null
}

export type ChatStreamUpdate =
  | { type: 'turn'; turn_id: string }
  | { type: 'progress'; stage: 'retrieving' | 'generating' }
  | { type: 'model'; step: ChatModelStep }
  | { type: 'tool'; step: ChatToolStep }
  | { type: 'answer_delta'; text: string }
  | { type: 'card_placeholder'; kind: string | null }
  | ({ type: 'tool_preview' } & ChatToolPreview)
  | ChatParagraph

export type FavoriteKind = 'qa' | 'chunk' | 'link'

export interface FavoriteFolderSummary {
  id: string
  parent_id: string | null
  name: string
  position: number
  item_count: number
  subfolder_count: number
  created_at: string
  updated_at: string
}

export interface FavoriteTreeResponse {
  folders: FavoriteFolderSummary[]
  root_item_count: number
  total_item_count: number
}

export interface FavoriteChunkPayload {
  chunk_id: number
  document_id: string
  document_title: string
  issuer: string | null
  version_id: string
  document_number: string | null
  version_note: string | null
  validity_status: ValidityStatus
  effective_date: string | null
  source_url: string | null
  chapter: string
  section: string
  article: string
  heading: string
  page_start: number | null
  page_end: number | null
  content: string
}

export interface FavoriteQaPayload {
  session_id: string
  turn_id: string
  question: string
  answer: string
  status: ChatOutcome['status']
  citations: ChatCitation[]
}

export interface FavoriteLinkPayload {
  url: string
}

export interface FavoriteItem {
  id: string
  folder_id: string | null
  kind: FavoriteKind
  title: string
  subtitle: string
  note: string | null
  source_key: string | null
  payload: FavoriteChunkPayload | FavoriteQaPayload | FavoriteLinkPayload | Record<string, unknown>
  created_at: string
  updated_at: string
}

export interface FavoriteListResponse {
  folders: FavoriteFolderSummary[]
  items: FavoriteItem[]
}

export interface FavoriteSourceMatch {
  id: string
  folder_id: string | null
}

export interface FavoriteLookupResponse {
  items: Record<string, FavoriteSourceMatch>
}

export interface FavoriteFolderCreateInput {
  name: string
  parent_id?: string | null
}

export interface FavoriteFolderUpdateInput {
  name?: string
  parent_id?: string | null
}

export interface FavoriteCreateInput {
  kind: FavoriteKind
  folder_id?: string | null
  title?: string
  note?: string | null
  chunk_id?: number
  session_id?: string
  turn_id?: string
  url?: string
}

export interface FavoriteUpdateInput {
  title?: string
  note?: string | null
  folder_id?: string | null
  url?: string
}

export type CrawlAdapter = 'generic' | 'szse' | 'nfra' | 'csrc' | 'gov_cn' | 'pbc' | 'safe' | 'flk'
export type CrawlSourceStatus = 'idle' | 'queued' | 'running' | 'succeeded' | 'failed'
export type CrawlTrigger = 'manual' | 'scheduled'
export type CrawlRunStatus = 'queued' | 'running' | 'succeeded' | 'failed'
export type CrawlItemStatus = 'created' | 'updated' | 'unchanged' | 'failed'

export interface CrawlSource {
  id: string
  name: string
  adapter: CrawlAdapter
  enabled: boolean
  allowed_hosts: string[]
  seeds: string[]
  link_pattern: string
  title_include_pattern: string | null
  title_exclude_pattern: string | null
  max_depth: number
  max_tasks: number
  interval_seconds: number
  timeout_seconds: number
  max_bytes: number
  respect_robots: boolean
  user_agent: string
  default_issuer: string | null
  default_category: string | null
  default_tags: string[] | null
  schedule_interval_minutes: number | null
  next_run_at: string | null
  last_run_at: string | null
  last_status: CrawlSourceStatus
  created_at: string
  updated_at: string
}

export interface CrawlSourcePayload {
  name: string
  adapter: CrawlAdapter
  enabled: boolean
  allowed_hosts: string[]
  seeds: string[]
  link_pattern: string
  title_include_pattern?: string | null
  title_exclude_pattern?: string | null
  max_depth: number
  max_tasks: number
  interval_seconds: number
  timeout_seconds: number
  max_bytes?: number
  respect_robots: boolean
  user_agent?: string
  default_issuer?: string | null
  default_category?: string | null
  default_tags?: string[] | null
  schedule_interval_minutes?: number | null
}

export type CrawlSourceUpdatePayload = Partial<CrawlSourcePayload>

export interface CrawlRun {
  id: string
  source_id: string
  source_name: string
  trigger: CrawlTrigger
  status: CrawlRunStatus
  discovered_count: number
  created_count: number
  updated_count: number
  unchanged_count: number
  failed_count: number
  error_message: string | null
  created_at: string
  started_at: string | null
  finished_at: string | null
}

export interface CrawlRunPage {
  items: CrawlRun[]
  total: number
  page: number
  page_size: number
}

export interface CrawlRunListQuery {
  source_id?: string
  status?: CrawlRunStatus
  page?: number
  page_size?: number
}

export interface CrawlItem {
  id: number
  source_id: string
  last_run_id: string | null
  download_url: string
  source_page_url: string | null
  title: string | null
  last_sha256: string | null
  last_status: CrawlItemStatus
  last_error: string | null
  document_id: string | null
  latest_version_id: string | null
  latest_job_id: string | null
  first_seen_at: string
  last_seen_at: string
}

export interface CrawlRunDetail extends CrawlRun {
  items: CrawlItem[]
  items_total: number
}
