/**
 * Request and response shapes of the MAGI API, mirrored from the backend schemas
 * (`magi/casper/schemas.py` and the route modules). UUIDs and timestamps are strings.
 */

import type { RunLimit, ToolsSupport, SessionVerdictSummary } from './tools';

export type Uuid = string;
export type IsoDateTime = string;

export interface Page<T> {
  items: T[];
  total: number;
  limit: number;
  offset: number;
}

export interface PageParams {
  limit?: number;
  offset?: number;
}

// --- permissions ------------------------------------------------------------------------

export const PERMISSIONS = {
  sessionsUse: 'sessions.use',
  documentsReadShared: 'documents.read_shared',
  documentsWriteOwn: 'documents.write_own',
  documentsEditShared: 'documents.edit_shared',
  documentsShareOwn: 'documents.share_own',
  entitiesEdit: 'entities.edit',
  collectionsManage: 'collections.manage',
  providersManage: 'providers.manage',
  usersManage: 'users.manage',
  usersDelete: 'users.delete',
  rolesManage: 'roles.manage',
  auditRead: 'audit.read',
  settingsManage: 'settings.manage',
  usageRead: 'usage.read',
  feedbackRead: 'feedback.read',
  evaluationRead: 'evaluation.read',
  evaluationManage: 'evaluation.manage',
  apiKeysUse: 'api_keys.use',
  commentsWrite: 'comments.write',
  commentsModerate: 'comments.moderate',
  documentsReview: 'documents.review',
  templatesManage: 'templates.manage',
  sessionsAutonomy: 'sessions.autonomy',
  sessionsToolsApprove: 'sessions.tools.approve',
  integrationsManage: 'integrations.manage',
} as const;

export type PermissionName = (typeof PERMISSIONS)[keyof typeof PERMISSIONS];

export interface PermissionOut {
  name: string;
  description: string;
}

// --- auth -------------------------------------------------------------------------------

export type LoginState = 'mfa_pending' | 'restricted' | 'full';
export type SessionRestriction = 'password_change_required' | 'mfa_enrollment_required';

export interface User {
  id: Uuid;
  username: string;
  display_name: string;
  email: string | null;
  role_id: Uuid;
  is_active: boolean;
  must_change_password: boolean;
  mfa_enabled: boolean;
  created_at: IsoDateTime;
  last_login_at: IsoDateTime | null;
}

export interface RoleRef {
  id: Uuid;
  name: string;
}

export interface SessionInfo {
  state: LoginState;
  restriction: SessionRestriction | null;
  expires_at: IsoDateTime;
}

/** The sections that depend on more than one permission: the server decides them. */
export interface Capabilities {
  evaluation: boolean;
  resources: boolean;
  entities: boolean;
  reviews: boolean;
  session_templates: boolean;
  team: boolean;
}

export interface Me {
  user: User;
  role: RoleRef;
  permissions: string[];
  capabilities: Capabilities;
  /** `scheme://host[:port]` of the Nik in use; null or absent: no link to Nik is followed. */
  nik_origin?: string | null;
  mfa_required: boolean;
  session: SessionInfo;
  /** The instance default of the model-knowledge switch for a new session. */
  model_knowledge_default: boolean;
  /** Steps an answer may take, without and with autonomy, and after a grave verdict. */
  tool_steps_manual?: number;
  tool_steps_default?: number;
  tool_steps_investigation?: number;
  /** Percent: how sure a grave verdict must be to allow more steps. */
  verdict_confidence_floor?: number;
  /** Whether the instance allows suggested follow-ups. */
  suggestions_enabled?: boolean;
  /** Sharing a personal document needs a review. Absent on a server that does not say. */
  sharing_review_required?: boolean;
  /** The caller's preferred answer language; null: the instance's. */
  answer_language?: AnswerLanguage | null;
  answer_language_default?: AnswerLanguage;
  /** Sent to the model with every question of the caller. */
  personal_instructions?: string;
}

export type AnswerLanguage = 'auto' | 'it' | 'en';
export type ReasoningMode = 'off' | 'low' | 'medium' | 'high';

/** What the client knows about the login session. Cached under one query key. */
export type SessionStatus =
  { kind: 'anonymous' } | { kind: 'mfa_pending' } | { kind: 'authenticated'; me: Me };

export interface BootstrapState {
  needed: boolean;
}

export interface BootstrapRequest {
  username: string;
  display_name: string;
  password: string;
}

export interface BootstrapResponse {
  username: string;
}

export interface LoginRequest {
  username: string;
  password: string;
  transport: 'cookie';
}

export interface LoginResponse {
  state: LoginState;
  /** Always null with cookie transport. */
  token: string | null;
  expires_at: IsoDateTime;
}

export type SecondFactor = { code: string } | { recovery_code: string };

export interface SessionStateResponse {
  state: LoginState;
  restriction: SessionRestriction | null;
}

export interface MfaEnrollResponse {
  secret: string;
  otpauth_uri: string;
}

export interface RecoveryCodesResponse {
  recovery_codes: string[];
}

// --- users and roles --------------------------------------------------------------------

/** The proof is asked for when the role manages users. */
export interface UserCreate extends IdentityConfirmation {
  username: string;
  display_name: string;
  email?: string | null;
  role_id: Uuid;
  /** Temporary password; the user must change it at the first login. */
  password: string;
}

/** The proof is asked for when the new role makes the user manage users. */
export interface UserUpdate extends IdentityConfirmation {
  display_name?: string;
  email?: string | null;
  role_id?: Uuid;
  is_active?: boolean;
}

export interface UserListParams extends PageParams {
  q?: string;
  is_active?: boolean;
  role_id?: Uuid;
}

export interface Role {
  id: Uuid;
  name: string;
  description: string;
  is_system: boolean;
  mfa_required: boolean;
  permissions: string[];
  user_count: number;
  created_at: IsoDateTime;
  updated_at: IsoDateTime;
}

/** What `GET /roles` returns to a holder of `users.manage` without `roles.manage`. */
export interface RoleBrief {
  id: Uuid;
  name: string;
  description: string;
  is_system: boolean;
}

/** The proof is asked for when the role gains `users.manage`. */
export interface RoleCreate extends IdentityConfirmation {
  name: string;
  description?: string;
  mfa_required?: boolean;
  permissions?: string[];
}

export type RoleUpdate = Partial<RoleCreate>;

export interface SecuritySettings {
  mfa_required_for_all: boolean;
}

// --- audit ------------------------------------------------------------------------------

export interface AuditEvent {
  id: Uuid;
  at: IsoDateTime;
  actor_id: Uuid | null;
  actor_username: string | null;
  action: string;
  target_type: string;
  target_id: string | null;
  /** Public id of the API key the action was made with, if any. */
  api_key_public_id: string | null;
  details: Record<string, unknown>;
}

export interface AuditCatalogue {
  actions: string[];
  target_types: string[];
}

export interface AuditListParams extends PageParams {
  actor_id?: Uuid;
  actor?: string;
  action?: string;
  target_type?: string;
  target_id?: string;
  from?: IsoDateTime;
  to?: IsoDateTime;
}

// --- providers --------------------------------------------------------------------------

export type ProviderLocality = 'local' | 'trusted' | 'external';

export type HealthLabel = 'ok' | 'degraded' | 'down' | 'unknown';

export interface ProviderHealth {
  status: HealthLabel;
  detail: string;
  /** Null when no check has run yet. */
  checked_at?: IsoDateTime | null;
}

export interface Provider {
  id: string;
  display_name: string;
  kind: string;
  enabled: boolean;
  configured: boolean;
  /** The kind needs a stored or environment credential (Gemini may use ADC instead). */
  requires_key: boolean;
  /** What the write-only `api_key` field takes for this kind. */
  credential: 'api_key' | 'service_account';
  allows_custom_base_url: boolean;
  key_source: 'database' | 'environment' | null;
  health: ProviderHealth;
  /** Where the provider runs; the TLP policy decides by it. Absent on an older server. */
  locality?: ProviderLocality;
  /** The fields below are present only with `providers.manage`. */
  base_url?: string | null;
  settings?: Record<string, unknown> | null;
  /** Names of the settings this kind accepts. */
  setting_keys?: string[] | null;
  /** A stored key exists but cannot be decrypted with the current secret key. */
  key_unreadable?: boolean | null;
}

export interface ProviderModel {
  id: string;
  display_name: string;
  context_window: number | null;
  /** Reads images; null or absent: unknown, images are allowed. */
  vision?: boolean | null;
  reasoning?: boolean | null;
  /** Can call tools; null: not known, it is tried. */
  tools?: boolean | null;
  /** Added by hand: the provider may not list it. */
  manual?: boolean;
  /** What an administrator set over the provider's own answer; null: nothing. */
  vision_override?: boolean | null;
  reasoning_override?: boolean | null;
  tools_override?: boolean | null;
}

/** A field left out is unchanged; null clears an override. */
export interface ProviderModelPatch {
  display_name?: string | null;
  vision?: boolean | null;
  reasoning?: boolean | null;
  tools?: boolean | null;
}

export interface ProviderModelAdd extends ProviderModelPatch {
  model_id: string;
}

export interface ProviderPatch {
  enabled?: boolean;
  locality?: ProviderLocality;
  display_name?: string;
  /** Empty string or null clears the stored value. */
  base_url?: string | null;
  /** Write-only. Empty string clears the stored key. */
  api_key?: string;
  /** Replaces the stored settings as a whole. */
  settings?: Record<string, unknown>;
}

export interface ProviderTestResult {
  status: HealthLabel;
  detail: string;
  checked_at?: IsoDateTime | null;
}

// --- collections ------------------------------------------------------------------------

export interface Collection {
  id: Uuid;
  name: string;
  description: string;
  allowed_providers: string[];
  /** Documents the requesting user can see. */
  document_count: number;
  /** Set when the collection is archived: it takes no new documents and is not searched. */
  archived_at: IsoDateTime | null;
  created_at: IsoDateTime;
  updated_at: IsoDateTime;
  /** How often its documents are to be reviewed; null: no schedule. */
  review_interval_days?: number | null;
}

export interface CollectionCreate {
  name: string;
  description?: string;
  allowed_providers: string[];
  review_interval_days?: number | null;
}

export type CollectionPatch = Partial<CollectionCreate> & { archived?: boolean };

// --- documents --------------------------------------------------------------------------

export type DocType =
  'manual' | 'runbook' | 'technology' | 'incident_report' | 'research' | 'other';
export type Tlp = 'clear' | 'green' | 'amber' | 'amber_strict' | 'red';
export type DocumentVisibility = 'personal' | 'shared';
export type DocumentKind = 'native' | 'imported';

export const DOC_TYPES: readonly DocType[] = [
  'manual',
  'runbook',
  'technology',
  'incident_report',
  'research',
  'other',
];
export const TLP_LEVELS: readonly Tlp[] = ['clear', 'green', 'amber', 'amber_strict', 'red'];

/** A provider that may read a document, and whether the TLP policy keeps it out anyway. */
export interface ProviderReach {
  provider_id: string;
  tlp_excluded: boolean;
}

// --- folders ----------------------------------------------------------------------------

export interface Folder {
  id: Uuid;
  collection_id: Uuid;
  parent_id: Uuid | null;
  name: string;
  /** 1 to `max_depth`. */
  depth: number;
  /** Documents the caller sees, in the folder itself and with its sub-folders. */
  document_count: number;
  total_document_count: number;
  created_at: IsoDateTime;
  updated_at: IsoDateTime;
}

export interface FolderList {
  collection_id: Uuid;
  max_depth: number;
  root_document_count: number;
  /** Flat, parents before children, siblings by name. */
  items: Folder[];
}

// --- deleted users ----------------------------------------------------------------------

export interface UserDeletion {
  user_id: Uuid;
  username: string;
  display_name: string;
  /** Null: the role is gone and a restore must name one. */
  role_id: Uuid | null;
  role_name: string | null;
  deleted_at: IsoDateTime;
  deleted_by_name: string | null;
  purge_at: IsoDateTime;
  /** Null, like `total_bytes`, when the caller could not restore this user. */
  item_count: number | null;
  total_bytes: number | null;
  mfa_required: boolean;
  password_required: boolean;
  /** Another person has to approve a restore. */
  restore_needs_approval: boolean;
  /** Somebody else could approve. Null, like the next two, for a user the caller cannot restore. */
  second_approver_available: boolean | null;
  restore_request: RestoreRequest | null;
  /** The last request was rejected. */
  restore_rejection: RestoreRejection | null;
}

/** A request to restore a deleted user, waiting for another person. */
export interface RestoreRequest {
  id: Uuid;
  user_id: Uuid;
  username: string;
  /** Null: the role was deleted meanwhile, and the request cannot be approved. */
  role_id: Uuid | null;
  role_name: string | null;
  requested_by_name: string;
  requested_at: IsoDateTime;
  expires_at: IsoDateTime;
  mine: boolean;
  may_decide: boolean;
}

export interface RestoreRejection {
  rejected_by_name: string | null;
  rejected_at: IsoDateTime;
  reason: string;
}

/** 202: somebody else decides. */
export interface RestoreRequested {
  request: RestoreRequest;
  second_approver_available: boolean;
}

/** The only answer that holds the temporary password. */
export interface UserRestored {
  user: User;
  temporary_password: string;
}

/** Metadata of one kept item: never its content. */
export interface DeletedItem {
  id: Uuid;
  kind: 'document' | 'file' | 'session' | 'template';
  title: string;
  size: number | null;
  created_at: IsoDateTime;
  updated_at: IsoDateTime;
  trashed: boolean;
}

export interface UserRestore extends IdentityConfirmation {
  username?: string;
  role_id?: Uuid;
}

export interface RestoreDecision extends IdentityConfirmation {
  /** The request that was shown. */
  request_id: Uuid;
}

export interface DocumentSummary {
  /** Absent on an older server: the client then works it out from the policy. */
  providers?: ProviderReach[];
  id: Uuid;
  collection_id: Uuid;
  /** Null: in no folder. */
  folder_id?: Uuid | null;
  author_id: Uuid;
  author_display_name: string;
  author_deleted: boolean;
  owned: boolean;
  title: string;
  kind: DocumentKind | string;
  doc_type: DocType | string;
  tags: string[];
  tlp: Tlp | string;
  visibility: DocumentVisibility | string;
  /** Null: the collection's list applies. */
  allowed_providers: string[] | null;
  current_version_id: Uuid | null;
  current_version: number | null;
  /** Indexing state, for example `pending`, `indexed`, `failed`. */
  index_status: string;
  index_error: string | null;
  original_mime: string | null;
  original_size: number | null;
  original_sha256: string | null;
  text_modified: boolean;
  /** Set when an import produced no text (for example a scanned PDF). */
  import_note: string | null;
  deleted_at: IsoDateTime | null;
  created_at: IsoDateTime;
  updated_at: IsoDateTime;
  /** Where the text comes from. Missing in older responses. */
  text_source?: TextSource | null;
  /** OCR summary, when pages were read with OCR. */
  ocr?: OcrInfo | null;
  /** Set when the document was built from a structured indicator file. */
  import_format?: ImportFormat | null;
  // Team work (wave 17); absent in older responses.
  comment_count?: number;
  open_threads?: number;
  review_by?: string | null;
  review_overdue?: boolean;
  review_owner_id?: Uuid | null;
  review_owner_name?: string | null;
  last_reviewed_at?: IsoDateTime | null;
  last_reviewed_by_name?: string | null;
  last_reviewed_by_deleted?: boolean;
  /** The author's request to share it that waits for a decision. */
  pending_share_request_id?: Uuid | null;
}

export type TextSource = 'native' | 'extracted' | 'ocr' | 'mixed' | 'structured';
export type ImportFormat = 'stix' | 'misp' | 'ioc_list';

export interface OcrInfo {
  pages: number;
  ocr_pages: number;
  /** 0..100 */
  mean_confidence: number;
}

/** A section of a document: the server computes its id from the heading path. */
export interface DocumentHeading {
  id: string;
  level: number;
  title: string;
  path: string;
  /** 1-based line of the content. */
  line: number;
}

export interface DocumentDetail extends DocumentSummary {
  content: string;
  /** Absent on an older server. */
  headings?: DocumentHeading[];
}

export interface DocumentVersion {
  id: Uuid;
  number: number;
  content_hash: string;
  size: number;
  created_by: Uuid | null;
  created_at: IsoDateTime;
  note: string | null;
}

export interface DocumentVersionDetail extends DocumentVersion {
  content: string;
}

export interface ContentSaved {
  /** False when the content was identical to the current version. */
  created: boolean;
  version_number: number;
  document: DocumentSummary;
}

export interface DocumentCreate {
  title: string;
  collection_id: Uuid;
  folder_id?: Uuid;
  content?: string;
  doc_type?: DocType;
  tlp?: Tlp;
  visibility?: DocumentVisibility;
  allowed_providers?: string[] | null;
  tags?: string[];
}

export interface DocumentPatch {
  title?: string;
  collection_id?: Uuid;
  folder_id?: Uuid | null;
  doc_type?: DocType;
  tlp?: Tlp;
  visibility?: DocumentVisibility;
  allowed_providers?: string[] | null;
  tags?: string[];
  review_by?: string | null;
  review_owner_id?: Uuid | null;
}

export type BulkAction =
  | { action: 'move'; collection_id?: Uuid; folder_id?: Uuid | null }
  | { action: 'tag'; add: string[]; remove: string[] }
  | { action: 'set_tlp'; tlp: Tlp }
  | { action: 'set_visibility'; visibility: DocumentVisibility }
  | { action: 'delete' }
  | { action: 'restore' };

export interface BulkResult {
  id: Uuid;
  status: 'done' | 'unchanged' | 'refused' | 'not_found';
  /** Only for `refused` and `not_found`. */
  code?: string;
  message?: string;
}

export interface BulkOut {
  results: BulkResult[];
  done: number;
  failed: number;
}

export interface DocumentImport {
  file: File;
  collection_id: Uuid;
  folder_id?: Uuid;
  title?: string;
  doc_type?: DocType;
  /** `as_stated`: use the marking written in the file. */
  tlp?: Tlp | 'as_stated';
  visibility?: DocumentVisibility;
  tags?: string[];
}

export type DocumentSortField =
  'updated_at' | 'title' | 'created_at' | 'doc_type' | 'tlp' | 'review_by';

export type ReviewState = 'due' | 'overdue' | 'none';

export interface DocumentListParams extends PageParams {
  collection_id?: Uuid;
  /** One folder without its sub-folders; `root`: documents in no folder. */
  folder_id?: Uuid | 'root';
  kind?: DocumentKind;
  doc_type?: DocType;
  tag?: string;
  /** Case-insensitive title filter. */
  q?: string;
  scope?: 'all' | 'mine' | 'shared';
  /** List the trash instead of live documents. */
  deleted?: boolean;
  tlp?: Tlp;
  visibility?: DocumentVisibility;
  sort?: DocumentSortField;
  order?: 'asc' | 'desc';
  review?: ReviewState;
}

// --- entities ---------------------------------------------------------------------------

export type EntityType =
  'ip' | 'domain' | 'hash' | 'cve' | 'asn' | 'mitre' | 'url' | 'email' | 'filename';
export const ENTITY_TYPES: readonly EntityType[] = [
  'ip',
  'domain',
  'hash',
  'cve',
  'asn',
  'mitre',
  'url',
  'email',
  'filename',
];

export interface Entity {
  type: EntityType | string;
  value: string;
  /** `detected` by the extractor or `manual`. */
  origin: 'detected' | 'manual' | 'import' | string;
  occurrences: number | null;
  /** Other readable documents holding it. Missing in older responses. */
  seen_elsewhere?: number;
}

export interface RemovedEntity {
  type: EntityType | string;
  value: string;
}

export interface DocumentEntities {
  items: Entity[];
  /** Detected by the extractor but removed by a person. */
  removed: RemovedEntity[];
  /** True when the list may be incomplete. */
  partial: boolean;
  index_status: string;
}

export interface EntityOverrideIn {
  type: EntityType;
  value: string;
  action: 'add' | 'remove';
}

export interface EntityOverride {
  type: string;
  value: string;
  action: string;
}

export interface EntityTypeCount {
  type: EntityType | string;
  count: number;
}

export interface EntitySearchItem {
  type: EntityType | string;
  value: string;
  documents: number;
}

export interface EntitySearchPage {
  items: EntitySearchItem[];
  total: number;
}

export interface EntitySearchParams extends PageParams {
  q?: string;
  type?: string;
}

export type EntitySource = 'regex' | 'manual' | 'import';

export interface EntityDocumentRow {
  document_id: Uuid;
  title: string;
  doc_type: string;
  collection_id: Uuid;
  collection_name: string;
  tlp: string;
  visibility: string;
  updated_at: IsoDateTime;
  occurrences: number;
  source: EntitySource | string;
}

export interface EntitySessionRef {
  session_id: Uuid;
  title: string;
  last_cited_at: IsoDateTime;
}

export interface EntityDetail {
  type: EntityType | string;
  value: string;
  documents: number;
  first_seen: IsoDateTime | null;
  last_seen: IsoDateTime | null;
  items: EntityDocumentRow[];
  total: number;
  cooccurring: EntitySearchItem[];
  sessions: EntitySessionRef[];
}

export interface RelatedDocument {
  document_id: Uuid;
  title: string;
  doc_type: string;
  collection_name: string;
  tlp: string;
  updated_at: IsoDateTime;
  score: number;
  shared: EntitySearchItem[];
}

export interface RelatedDocuments {
  items: RelatedDocument[];
}

// --- search -----------------------------------------------------------------------------

export type MatchReason = 'exact' | 'semantic' | 'entity';

export interface SearchRequest {
  query: string;
  collection_ids?: Uuid[] | null;
  provider_id?: string | null;
  exclude_document_ids?: Uuid[];
  limit?: number;
  group_by_document?: boolean;
}

export interface SearchHit {
  chunk_id: Uuid;
  document_id: Uuid;
  version_id: Uuid;
  title: string;
  collection_id: Uuid;
  collection_name: string;
  heading_path: string;
  /** The section of the passage, as `headings` of the document names it; empty above the first. */
  heading_id?: string;
  snippet: string;
  reasons: (MatchReason | string)[];
  scores: Record<string, number>;
  score: number;
  /** Score of the second stage (0..1), when it ordered the results. */
  rerank_score?: number | null;
  tlp: string;
  doc_type: string;
  tags: string[];
  visibility: string;
  matched_chunks: number;
}

export interface SearchResponse {
  items: SearchHit[];
}

// --- chat sessions and messages ---------------------------------------------------------

export type SessionVisibility = 'private' | 'shared';
/** What the whole team may do in a session. */
export type TeamAccess = 'none' | 'read' | 'write';
/** A named participant's level. */
export type MemberLevel = 'read' | 'write';
/** The caller's effective level in a session. */
export type SessionLevel = 'owner' | MemberLevel;

export interface ChatSession {
  id: Uuid;
  owner_id: Uuid;
  owner_display_name: string;
  /** The owner's account was deleted and nobody could take the session over. */
  owner_deleted: boolean;
  /** When the session passed to its present owner, because the one before was deleted. */
  owner_transferred_at: IsoDateTime | null;
  owned: boolean;
  title: string;
  provider: string;
  model: string;
  visibility: SessionVisibility;
  team_access: TeamAccess;
  my_level: SessionLevel;
  created_at: IsoDateTime;
  updated_at: IsoDateTime;
  archived_at: IsoDateTime | null;
  /** The answer may come from the model's own knowledge when sources are missing. */
  model_knowledge?: boolean | null;
  /** Suggested follow-ups in this session, while the instance allows them. */
  suggestions_enabled?: boolean;
  /** Copied from a session template and sent to the model with every question. */
  instructions?: string | null;
  /** Only in the answer to the creation of a session from a template. */
  template?: TemplateApplied | null;
  /** Null: each asker's preference, then the instance setting. */
  answer_language?: AnswerLanguage | null;
  reasoning?: ReasoningMode;
  /** Answers may go on by themselves for more steps. */
  autonomy?: boolean;
  /** The session's own limit of steps with autonomy; null: the instance's. */
  step_limit?: number | null;
  /** Steps the next autonomous answer may take. */
  step_allowance?: number;
  /** Latest verdict in the session list; the header reads `/verdict`. */
  verdict?: SessionVerdictSummary | null;
  /** The incident the session is about: a Nik playbook started it. */
  integration?: SessionIncident | null;
  /** What MAGI last read of that incident. */
  incident?: IncidentSummary | null;
  /** The caller's own labels and pin: nobody else sees them. */
  labels?: SessionLabel[];
  pinned?: boolean;
  /** Sent files not removed, and those of them on variants that are not active.
   * Null in the list of sessions. */
  attachment_count?: number | null;
  attachment_inactive_count?: number | null;
}

export interface SessionIncident {
  kind: 'nik';
  incident_id: string;
  incident_number: string | null;
  /** Its screen in the other system. */
  incident_url: string | null;
}

export interface IncidentSummary {
  number: string | null;
  /** The text of Nik, usually `low|medium|high|critical`. */
  severity: string | null;
  tlp: Tlp;
  web_url: string | null;
}

export interface SessionLabel {
  id: Uuid;
  name: string;
}

/** A session whose owner was deleted: enough to delete it, nothing of what it holds. */
export interface OwnerlessSession {
  id: Uuid;
  archived_at: IsoDateTime | null;
  members: number;
  messages: number;
}

export interface SessionMember {
  user_id: Uuid;
  display_name: string;
  deleted: boolean;
  level: MemberLevel;
  added_at: IsoDateTime;
}

export interface MemberCandidate {
  id: Uuid;
  display_name: string;
}

export interface ChatSessionCreate {
  title: string;
  provider: string;
  model: string;
  model_knowledge?: boolean;
  template_id?: Uuid;
  answer_language?: AnswerLanguage | null;
  reasoning?: ReasoningMode;
}

/** What a new session took from its template, and how much was left out. */
export interface TemplateApplied {
  template_id: Uuid;
  first_message: string | null;
  collections_dropped: number;
  pins_unavailable: number;
  pins_not_allowed: number;
  pins_over_limit: number;
}

export interface ChatSessionUpdate {
  suggestions_enabled?: boolean;
  model_knowledge?: boolean;
  title?: string;
  provider?: string;
  model?: string;
  visibility?: SessionVisibility;
  team_access?: TeamAccess;
  archived?: boolean;
  answer_language?: AnswerLanguage | null;
  reasoning?: ReasoningMode;
  autonomy?: boolean;
  /** Null: back to the instance's values. */
  step_limit?: number | null;
  /** Needed to share a session whose answers used documents that are still personal. */
  acknowledge_personal_sources?: boolean;
}

export interface SessionListParams extends PageParams {
  scope?: 'mine' | 'shared' | 'all';
  include_archived?: boolean;
  /** Matches the title, or a question or answer the caller may read. */
  q?: string;
  /** One of the caller's labels. */
  label?: Uuid;
  pinned?: boolean;
}

export interface Citation {
  label: string;
  document_id: Uuid;
  version: number;
  title: string;
  /** Section of the document the cited text comes from; empty when unknown. */
  heading_path: string;
  review_overdue?: boolean;
  last_reviewed_at?: IsoDateTime | null;
}

export type MessageStatus = 'complete' | 'streaming' | 'error' | 'cancelled';

/** Who asked a question; known to every reader of the session. */
export interface AskedBy {
  id: Uuid;
  display_name: string;
  /** The account was deleted: the name is only a placeholder. */
  deleted: boolean;
}

/** `GET /users/{id}/deletion-preview`: what stays, what ends, and what `DELETE` asks for. */
export interface DeletionPreview {
  user_id: Uuid;
  username: string;
  display_name: string;
  shared_documents: number;
  shared_sessions: number;
  shared_templates: number;
  comments: number;
  active_logins: number;
  active_keys: number;
  mfa_required: boolean;
  password_required: boolean;
}

/** The caller proves who they are: a TOTP code or their current password. */
export interface IdentityConfirmation {
  mfa_code?: string;
  current_password?: string;
}

export type AttachmentKind = 'image' | 'file';
export type TextStatus = 'none' | 'pending' | 'ready' | 'error' | 'truncated';

/** A file of a question (`AttachmentOut`). The name is untrusted text. */
export interface Attachment {
  id: Uuid;
  filename: string;
  media_type: string;
  kind: AttachmentKind;
  size: number;
  tlp: Tlp;
  width: number | null;
  height: number | null;
  text_status: TextStatus;
  /** Strictest marking found in the file: `tlp` is never lower. */
  tlp_marked: Tlp | null;
  /** The marking raised the level that was asked for. */
  tlp_raised: boolean;
  /** Tombstone of a sent file: the name stays, there is no content. */
  removed: boolean;
  /** What became of it for the question it is read with; null when unknown or withheld. */
  status: AttachmentUse | null;
}

/** What became of an attachment of the question in the request (`done` event). */
export type AttachmentUse = 'sent' | 'cut' | 'left_out' | 'unreadable';

export interface AttachmentStatus {
  id: Uuid;
  status: AttachmentUse;
}

/** One of several answers to a turn (asked again, edited, compared). */
export interface Variant {
  id: Uuid;
  question_id: Uuid;
  /** Null when the answer is withheld from the caller. */
  provider: string | null;
  model: string | null;
  status: MessageStatus;
  created_at: IsoDateTime;
  active: boolean;
}

export interface SaveAttachmentBody {
  folder_id?: Uuid;
  collection_id: Uuid;
  title?: string;
  doc_type: DocType;
  tlp: Tlp;
  visibility: DocumentVisibility;
  tags: string[];
}

export interface Message {
  id: Uuid;
  seq: number;
  role: 'user' | 'assistant';
  /** Who asked (user messages); null for answers. */
  author_id?: Uuid | null;
  author_display_name?: string | null;
  author_deleted: boolean;
  /** Who asked: the author of a question, and for an answer whoever asked it. */
  asked_by?: AskedBy | null;
  content: string;
  status: MessageStatus;
  provider: string | null;
  model: string | null;
  input_tokens: number | null;
  output_tokens: number | null;
  reasoning_tokens?: number | null;
  /** Decimal number; null without a known price, on questions and withheld answers. */
  cost?: string | null;
  currency?: string | null;
  /** Answers: who had it regenerated or compared, when it is not who asked. */
  regenerated_by?: AskedBy | null;
  stop_reason: string | null;
  error_kind: string | null;
  created_at: IsoDateTime;
  completed_at: IsoDateTime | null;
  /** Sources the answer cited that the caller may read. */
  citations: Citation[];
  /**
   * A viewer of a shared session cannot read one of the answer's sources: the content
   * is empty and there are no citations.
   */
  redacted?: boolean;
  /** How well sources back the answer; null for old and withheld answers. */
  grounding?: Grounding | null;
  /** The knowledge switch as it was for that turn. */
  model_knowledge?: boolean | null;
  /** Up to three follow-up questions written by a model: plain text, never sent for the user. */
  suggestions?: string[];
  my_feedback?: MyFeedback | null;
  feedback_summary?: FeedbackCounts | null;
  /** Answers: whether tools could be used; null when withheld or none were declared. */
  tools?: ToolsSupport | null;
  /** The limit that ended the run: it can be continued. */
  limit_reached?: RunLimit | null;
  /** Answers: when it last went on after a restart of the server interrupted it. */
  resumed_at?: IsoDateTime | null;
  continues_id?: Uuid | null;
  step_count?: number;
  tool_call_count?: number;
  /** Questions only. */
  attachments?: Attachment[];
  /** The first message of the turn this one is another variant of. */
  replaces_id?: Uuid | null;
  /** False for a variant the session does not go on from. */
  active?: boolean;
  /** Answers with more than one variant only. */
  variants?: Variant[];
}

// --- answer quality: grounding, feedback, evaluation -------------------------------------

export type Grounding = 'sourced' | 'partial' | 'none' | 'attachments';
export type FeedbackRating = 'up' | 'down';
export type FeedbackReason =
  'wrong_source' | 'missing_source' | 'invented' | 'incomplete' | 'other';

export interface MyFeedback {
  rating: FeedbackRating;
  reasons?: FeedbackReason[] | null;
  note?: string | null;
}

export interface FeedbackCounts {
  up: number;
  down: number;
}

export interface FeedbackBody {
  rating: FeedbackRating;
  reasons?: FeedbackReason[];
  note?: string;
}

export interface FeedbackItem {
  id: Uuid;
  rating: FeedbackRating;
  reasons: FeedbackReason[];
  note: string | null;
  created_at: IsoDateTime;
  author_name: string;
  session_id: Uuid;
  session_title: string;
  message_id: Uuid;
  question_excerpt: string;
  provider: string | null;
  model: string | null;
  grounding: Grounding | null;
}

export interface FeedbackListParams {
  rating?: FeedbackRating;
  reason?: FeedbackReason;
  provider?: string;
  from?: string;
  to?: string;
  q?: string;
  limit?: number;
  offset?: number;
}

export interface FeedbackSummaryRow {
  provider: string;
  model: string;
  up: number;
  down: number;
}

export type EvalKind = 'exact' | 'semantic' | 'entity' | 'off_topic';

export interface EvalCaseBody {
  question: string;
  kind: EvalKind;
  collection_ids: Uuid[];
  expected_document_ids: Uuid[];
  expected_phrases: string[];
  notes: string;
  enabled: boolean;
  /** Statements a good answer contains (answer runs only). */
  expected_facts?: string[];
  expected_answer_notes?: string;
}

export interface EvalCase extends EvalCaseBody {
  id: Uuid;
  /**
   * Facts and notes exist but arrive blank: an expected document they restate is no longer
   * shared. They must not be sent back unless the user replaces them.
   */
  facts_withheld?: boolean;
}

export interface EvalMetrics {
  recall_at_5?: number | null;
  recall_at_10?: number | null;
  mrr?: number | null;
  off_topic_rejection?: number | null;
  cases?: number | null;
}

export interface EvalAnswerMetrics {
  faithfulness: number | null;
  coverage: number | null;
  judged: number;
  judge_partial: number;
  judge_skipped: number;
  judge_failed: number;
  answer_errors: number;
}

export type EvalMode = 'retrieval' | 'answer';
export type JudgeStatus = 'judged' | 'judge_partial' | 'judge_skipped' | 'judge_failed';

export interface EvalJudge {
  provider_id: string;
  model: string;
}

export interface EvalRunList {
  items: EvalRun[];
  total: number;
  /** The configured judge; null: answer runs are not available. */
  judge?: EvalJudge | null;
}

export interface EvalRetrieved {
  document_id: Uuid;
  /** Null once the document is no longer live and shared. */
  title: string | null;
  score: number;
  reason: string;
}

export interface EvalResult {
  /** Null when the case has been deleted since. */
  case_id: Uuid | null;
  question: string;
  kind: EvalKind;
  hit_rank: number | null;
  retrieved: EvalRetrieved[];
  passed: boolean;
  /** Answer runs only. The answer and the reasons are untrusted model text. */
  answer?: string | null;
  answer_withheld?: boolean;
  answer_error?: string | null;
  judge_status?: JudgeStatus | null;
  faithfulness?: number | null;
  faithfulness_reason?: string | null;
  coverage?: number | null;
  coverage_reason?: string | null;
}

export interface EvalRun {
  id: Uuid;
  label: string | null;
  status: 'pending' | 'running' | 'done' | 'failed' | 'stopped_budget';
  mode?: EvalMode;
  model?: string | null;
  judge_provider?: string | null;
  judge_model?: string | null;
  provider_id?: string | null;
  started_at: IsoDateTime;
  finished_at: IsoDateTime | null;
  /** Display name. */
  started_by?: string | null;
  started_by_deleted?: boolean;
  error?: string | null;
  settings?: Record<string, unknown> | null;
  metrics?: {
    overall?: EvalMetrics | null;
    by_kind?: Record<string, EvalMetrics> | null;
    answer?: EvalAnswerMetrics | null;
  } | null;
  results?: EvalResult[] | null;
  /** Empty for runs made before steps were counted. */
  steps?: EvalStep[];
}

export interface EvalStep {
  key: 'search' | 'answer' | 'judge' | 'save';
  status: 'pending' | 'running' | 'done' | 'failed' | 'stopped';
  done: number;
  total: number;
}

export interface EvalRunCreate {
  mode?: EvalMode;
  model?: string;
  provider_id?: string;
  case_ids?: Uuid[];
  label?: string;
}

// --- sources, context -------------------------------------------------------------------

export type SourceState = 'pinned' | 'excluded';

export interface SessionSource {
  document_id: Uuid;
  title: string;
  deleted: boolean;
  /** Answers whose context held the document. */
  times_retrieved: number;
  /** Answers that cited the document. */
  times_cited: number;
  state: SourceState | null;
  last_used_at: IsoDateTime | null;
  review_overdue?: boolean;
  last_reviewed_at?: IsoDateTime | null;
}

export interface SourceStateBody {
  state: SourceState | 'none';
}

export interface SourceStateOut {
  document_id: Uuid;
  state: SourceState | null;
}

export interface CollectionSelection {
  /** Empty: every collection the user can use. */
  collection_ids: Uuid[];
}

export interface ContextItem {
  /** Above 1: found by a tool, first sent with that step. */
  step?: number;
  ordinal: number;
  label: string;
  /** `pinned` or `retrieved`. */
  origin: string;
  document_id: Uuid;
  version: number;
  title: string;
  heading_path: string;
  content: string;
  token_count: number;
  reasons: string[];
  scores: Record<string, unknown>;
  cited: boolean;
  review_overdue?: boolean;
  last_reviewed_at?: IsoDateTime | null;
}

export interface AtFieldExcluded {
  id: string;
  name: string;
  /** Why it was left out: absent or `collection` for the collection's provider list. */
  reason?: 'collection' | 'tlp' | 'attachment_tlp' | 'tool' | (string & {});
  /** TLP entries: the level and how many documents it leaves out (never a title). */
  tlp?: string;
  count?: number;
}

export interface ContextComposition {
  instructions: number;
  pinned: number;
  retrieved: number;
  history: number;
  question: number;
  total: number;
  /** Tokens of the summary of older turns, when one was sent. */
  summary?: number;
  /** Tokens of the instructions taken from a session template. */
  template_instructions?: number;
  /** Only in the context shown to the asker. */
  personal_instructions?: number;
  attachments?: number;
  /** Tokens of the tool declarations and of their results. */
  tools?: number;
  tool_results?: number;
  history_pairs?: number;
  dropped?: unknown;
  warnings?: string[];
  [key: string]: unknown;
}

export interface MessageContext {
  message_id: Uuid;
  question_message_id: Uuid | null;
  /** Null, like `model` and `budget_tokens`, when the answer is withheld from the reader. */
  provider: string | null;
  model: string | null;
  prompt_version: string;
  budget_tokens: number | null;
  composition: ContextComposition;
  at_field_excluded: AtFieldExcluded[];
  search_query: string;
  created_at: IsoDateTime;
  items: ContextItem[];
  /** Personal instructions went with the question; null except for who had the answer written. */
  personal_instructions?: boolean | null;
  /** Exactly what was sent. Session owner only. */
  system_prompt: string | null;
  user_turn: string | null;
  /** The prompt is not shown to this viewer (null prompts above). */
  prompt_withheld?: boolean;
  summary?: SessionSummary | null;
}

/** Older turns summarized by a model and sent in their place: untrusted plain text. */
export interface SessionSummary {
  id: Uuid;
  text: string;
  turns: number;
  up_to_message_id: Uuid;
  provider: string;
  model: string;
  created_at: IsoDateTime;
  sources: { document_id: Uuid; version: number; title: string }[];
}

export interface UsedVersion {
  document_id: Uuid;
  title: string;
  deleted: boolean;
  number: number;
  content: string;
  note: string | null;
  created_at: IsoDateTime;
}

export interface SaveAsDocumentBody {
  title: string;
  collection_id: Uuid;
}

// --- streaming events -------------------------------------------------------------------

export type StreamPhase = 'melchior' | 'at_field' | 'tools' | 'balthasar';

export type PhaseEvent =
  | {
      phase: 'melchior';
      warnings: (string | { code: string; message?: string })[];
      personal_sources_disabled: boolean;
    }
  | { phase: 'at_field'; excluded: AtFieldExcluded[]; retrieved_count?: number }
  | { phase: 'balthasar'; retrieved_count?: number; step?: number }
  | { phase: 'tools'; step: number };

export interface DoneCitation {
  label: string;
  document_id: Uuid;
  version_id: Uuid;
  title: string;
  heading_path: string;
}

export interface DoneEvent {
  message_id: Uuid;
  stop_reason: string | null;
  usage: {
    input_tokens: number;
    output_tokens: number;
    cost?: string | null;
    currency?: string | null;
  } | null;
  citations: DoneCitation[];
  context: { total_tokens: number; items: number; cited: number };
  /** The current question's attachments. */
  attachments?: AttachmentStatus[];
}

/** Error kinds the backend sends in an `error` event, plus client-side ones. */
export interface StreamError {
  kind: string;
  message: string;
}

// --- health -----------------------------------------------------------------------------

export interface HealthResponse {
  status: string;
  version: string;
}

export interface ReadyResponse {
  status: string;
}

// --- status -----------------------------------------------------------------------------

export type ModuleLevel = 'operational' | 'degraded' | 'down';

export interface ModuleStatusOut {
  status: ModuleLevel;
  /** A written reason (English, from the backend). */
  label: string;
  /** Only for holders of `providers.manage` or `settings.manage`. */
  details: Record<string, unknown> | null;
}

export interface SystemStatusResponse {
  verdict: ModuleLevel;
  critical: boolean;
  checked_at: IsoDateTime;
  detailed: boolean;
  /** The process that answered, the API processes and their live streams; with the details. */
  instance_id?: Uuid | null;
  processes?: number | null;
  live_connections?: number | null;
  casper: ModuleStatusOut;
  melchior: ModuleStatusOut;
  balthasar: ModuleStatusOut;
}

// --- live channel (`GET /sessions/{id}/events`) ------------------------------------------

export interface Participant {
  user_id: Uuid;
  display_name: string;
  level: SessionLevel;
}

export interface Floor {
  holder_id: Uuid | null;
  holder_display_name: string | null;
  expires_at: IsoDateTime | null;
}

// --- session search (`GET /sessions/search`) ----------------------------------------------

export type SessionSearchOwner = 'mine' | 'shared' | 'all';

export interface SessionSearchParams extends PageParams {
  q: string;
  owner?: SessionSearchOwner;
  /** Date (YYYY-MM-DD); the range is applied by the server. */
  from?: string;
  to?: string;
}

export interface SessionSearchItem {
  session_id: Uuid;
  title: string;
  message_id: Uuid;
  role: 'user' | 'assistant';
  created_at: IsoDateTime;
  /** Plain text; the matched terms sit between U+0001 and U+0002 (never HTML). */
  snippet: string;
  rank: number;
}

export interface SessionSearchPage {
  items: SessionSearchItem[];
  total: number;
}

// --- import outcome ----------------------------------------------------------------------

export interface ImportWarning {
  /** `lines_skipped`, `patterns_not_converted`, `tlp_raised`, `ocr_memory_limit`, or newer. */
  code: string;
  params: Record<string, string | number>;
  /** English sentence, shown for a code this client does not know. */
  message: string;
}

/** Why the imported document has its TLP. */
export type TlpSource = 'requested' | 'file' | 'file_stricter' | 'default';

export type ImportResult = DocumentSummary & {
  warnings?: ImportWarning[];
  tlp_source?: TlpSource;
};

// --- entities of an answer (`GET /messages/{id}/entities`) --------------------------------

export interface AnswerEntity {
  id: Uuid;
  type: string;
  /** Normalised: the text may write it defanged or in another case. */
  value: string;
}

export interface AnswerEntities {
  message_id: Uuid;
  items: AnswerEntity[];
}

// --- status history (`GET /status/history`) ----------------------------------------------

export interface StatusEvent {
  id: number;
  at: IsoDateTime;
  module: 'casper' | 'melchior' | 'balthasar';
  /** `module`, or `provider:<id>`. */
  check_name: string;
  from_state: ModuleLevel | null;
  to_state: ModuleLevel;
  detail: string;
}

export interface StatusHistory {
  items: StatusEvent[];
  total: number;
}

// --- team work: comments, share requests, session templates ------------------------------

export interface CommentAnchor {
  quote: string;
  prefix: string;
  suffix: string;
}

export interface Mention {
  user_id: Uuid;
  display_name: string;
  deleted: boolean;
}

export type MentionCandidate = Mention;

export interface Comment {
  id: Uuid;
  document_id: Uuid;
  parent_id: Uuid | null;
  version_number: number;
  /** A note only the author of the document reads, whatever its visibility. */
  private: boolean;
  deleted: boolean;
  author_id: Uuid | null;
  author_display_name: string | null;
  author_deleted: boolean;
  own: boolean;
  /** Untrusted text written by a person. */
  body: string;
  anchor: CommentAnchor | null;
  mentions: Mention[];
  created_at: IsoDateTime;
  edited_at: IsoDateTime | null;
  resolved_at: IsoDateTime | null;
  resolved_by_name: string | null;
  resolved_by_deleted: boolean;
  can_edit: boolean;
  can_delete: boolean;
  can_resolve: boolean;
}

export interface CommentThread extends Comment {
  replies: Comment[];
}

export type CommentFilter = 'all' | 'open' | 'resolved';

export interface CommentPage extends Page<CommentThread> {
  comment_count: number;
  open_threads: number;
}

export interface CommentCreate {
  body: string;
  /** Who is told: an `@name` in the text alone is only text. */
  mention_user_ids?: Uuid[];
  parent_id?: Uuid;
  anchor?: CommentAnchor;
}

export type ShareRequestStatus = 'pending' | 'approved' | 'rejected' | 'withdrawn';

export interface ShareRequest {
  id: Uuid;
  status: ShareRequestStatus;
  version_number: number;
  version_changed: boolean;
  /** Pending, but the document is no longer described as submitted: not approvable. */
  metadata_changed: boolean;
  requested_by: Uuid;
  requested_by_name: string;
  requested_by_deleted: boolean;
  own: boolean;
  can_decide: boolean;
  note: string;
  created_at: IsoDateTime;
  decided_by_name: string | null;
  decided_by_deleted: boolean;
  decided_at: IsoDateTime | null;
  decision_note: string;
  document_id: Uuid | null;
  document_title: string | null;
}

export interface SharedDocument {
  id: Uuid;
  title: string;
  kind: string;
  doc_type: string;
  tags: string[];
  tlp: string;
  collection_id: Uuid;
  collection_name: string;
  allowed_providers: string[] | null;
  providers: ProviderReach[];
  text_source: string;
  content: string;
}

export interface ShareRequestDetail extends ShareRequest {
  /** The document as it was when the request was made. */
  document: SharedDocument;
  /** What else readers get with an approval. */
  text_modified: boolean;
  has_original: boolean;
  earlier_versions: number;
  comments_becoming_visible: number;
}

export interface ShareRequestListParams extends PageParams {
  status?: ShareRequestStatus;
  scope?: 'all' | 'mine' | 'to_review';
}

export type TemplateScope = 'all' | 'mine' | 'shared';

export interface SessionTemplateBody {
  name: string;
  visibility: 'personal' | 'shared';
  description: string;
  instructions: string;
  collection_ids: Uuid[];
  pinned_document_ids: Uuid[];
  model_knowledge: boolean | null;
  suggestions_enabled: boolean | null;
  provider_id: string | null;
  model: string | null;
  first_message: string | null;
}

export interface SessionTemplate extends Omit<SessionTemplateBody, 'pinned_document_ids'> {
  id: Uuid;
  owner_id: Uuid;
  owner_display_name: string;
  owner_deleted: boolean;
  owned: boolean;
  can_edit: boolean;
  pinned_documents: { document_id: Uuid; title: string }[];
  collections_unavailable: number | null;
  pins_unavailable: number | null;
  created_at: IsoDateTime;
  updated_at: IsoDateTime;
}
