/**
 * Thin typed functions over the REST resources. They return the parsed body and throw
 * ApiError; caching and invalidation are left to the caller (see `queryKeys`).
 */
import { api } from './client';
import type {
  AuditCatalogue,
  AuditEvent,
  AuditListParams,
  ChatSession,
  ChatSessionCreate,
  ChatSessionUpdate,
  Collection,
  CollectionCreate,
  CollectionPatch,
  CollectionSelection,
  ContentSaved,
  DocumentCreate,
  DocumentDetail,
  DocumentEntities,
  DocumentImport,
  DocumentListParams,
  DocumentPatch,
  DocumentSummary,
  DocumentVersion,
  DocumentVersionDetail,
  EntityDetail,
  EntityOverride,
  EntityOverrideIn,
  EntitySearchPage,
  EntitySearchParams,
  EntityType,
  EntityTypeCount,
  MemberCandidate,
  MemberLevel,
  Message,
  MessageContext,
  Page,
  PageParams,
  PermissionOut,
  Provider,
  ProviderModel,
  ProviderPatch,
  ProviderTestResult,
  RelatedDocuments,
  Role,
  RoleBrief,
  RoleCreate,
  RoleUpdate,
  SaveAsDocumentBody,
  SearchRequest,
  SearchResponse,
  SecuritySettings,
  SessionListParams,
  SessionMember,
  SessionSource,
  SourceState,
  SourceStateOut,
  SystemStatusResponse,
  UsedVersion,
  User,
  UserCreate,
  UserListParams,
  UserUpdate,
  Uuid,
} from './types';

type Signal = { signal?: AbortSignal };
const withSignal = (o?: Signal) => (o?.signal ? { signal: o.signal } : {});

// --- providers --------------------------------------------------------------------------
export const providersApi = {
  list: (o?: Signal) => api.get<Provider[]>('/providers', undefined, withSignal(o)),
  models: (id: string, o?: Signal) =>
    api.get<ProviderModel[]>(
      `/providers/${encodeURIComponent(id)}/models`,
      undefined,
      withSignal(o),
    ),
  update: (id: string, body: ProviderPatch) =>
    api.patch<Provider>(`/providers/${encodeURIComponent(id)}`, body),
  test: (id: string) => api.post<ProviderTestResult>(`/providers/${encodeURIComponent(id)}/test`),
};

// --- collections ------------------------------------------------------------------------
export const collectionsApi = {
  list: (o?: Signal) => api.get<Collection[]>('/collections', undefined, withSignal(o)),
  create: (body: CollectionCreate) => api.post<Collection>('/collections', body),
  update: (id: Uuid, body: CollectionPatch) => api.patch<Collection>(`/collections/${id}`, body),
  remove: (id: Uuid) => api.delete(`/collections/${id}`),
};

// --- documents --------------------------------------------------------------------------
export const documentsApi = {
  list: (params: DocumentListParams = {}, o?: Signal) =>
    api.get<Page<DocumentSummary>>('/documents', { ...params }, withSignal(o)),
  get: (id: Uuid, o?: Signal) =>
    api.get<DocumentDetail>(`/documents/${id}`, undefined, withSignal(o)),
  create: (body: DocumentCreate) => api.post<DocumentSummary>('/documents', body),
  import: ({ file, tags, ...fields }: DocumentImport) => {
    const form = new FormData();
    form.append('file', file);
    for (const [key, value] of Object.entries(fields)) {
      if (value !== undefined && value !== null) form.append(key, String(value));
    }
    for (const tag of tags ?? []) form.append('tags', tag);
    return api.upload<DocumentSummary & { warnings?: string[] }>('/documents/import', form);
  },
  update: (id: Uuid, body: DocumentPatch) => api.patch<DocumentSummary>(`/documents/${id}`, body),
  remove: (id: Uuid) => api.delete(`/documents/${id}`),
  restore: (id: Uuid) => api.post<DocumentSummary>(`/documents/${id}/restore`),
  saveContent: (id: Uuid, content: string, note?: string | null) =>
    api.put<ContentSaved>(`/documents/${id}/content`, { content, ...(note ? { note } : {}) }),
  reindex: (id: Uuid) => api.post<DocumentSummary>(`/documents/${id}/reindex`),
  /** URL of the original file of an imported document (use as a link, not through fetch). */
  originalUrl: (id: Uuid) => `/api/v1/documents/${id}/original`,
  versions: (id: Uuid, params: PageParams = {}, o?: Signal) =>
    api.get<Page<DocumentVersion>>(`/documents/${id}/versions`, { ...params }, withSignal(o)),
  related: (id: Uuid, limit?: number, o?: Signal) =>
    api.get<RelatedDocuments>(
      `/documents/${id}/related`,
      limit ? { limit } : undefined,
      withSignal(o),
    ),
  version: (id: Uuid, number: number, o?: Signal) =>
    api.get<DocumentVersionDetail>(`/documents/${id}/versions/${number}`, undefined, withSignal(o)),
};

// --- entities ---------------------------------------------------------------------------
export const entitiesApi = {
  ofDocument: (id: Uuid, o?: Signal) =>
    api.get<DocumentEntities>(`/documents/${id}/entities`, undefined, withSignal(o)),
  setOverride: (id: Uuid, body: EntityOverrideIn) =>
    api.post<EntityOverride>(`/documents/${id}/entities/overrides`, body),
  clearOverride: (id: Uuid, type: EntityType, value: string) =>
    api.delete(`/documents/${id}/entities/overrides`, { type, value }),
  types: (o?: Signal) => api.get<EntityTypeCount[]>('/entities/types', undefined, withSignal(o)),
  search: (params: EntitySearchParams = {}, o?: Signal) =>
    api.get<EntitySearchPage>('/entities/search', { ...params }, withSignal(o)),
  /** The value travels in the query string: it may contain slashes. */
  detail: (type: string, value: string, o?: Signal) =>
    api.get<EntityDetail>(`/entities/${encodeURIComponent(type)}/detail`, { value }, withSignal(o)),
  documentsWith: (type: EntityType, value: string, params: PageParams = {}, o?: Signal) =>
    api.get<Page<DocumentSummary>>('/entities', { type, value, ...params }, withSignal(o)),
};

// --- search -----------------------------------------------------------------------------
export const searchApi = {
  search: (body: SearchRequest, o?: Signal) =>
    api.post<SearchResponse>('/search', body, withSignal(o)),
};

// --- chat sessions, messages, sources ---------------------------------------------------
export const sessionsApi = {
  list: (params: SessionListParams = {}, o?: Signal) =>
    api.get<Page<ChatSession>>('/sessions', { ...params }, withSignal(o)),
  get: (id: Uuid, o?: Signal) => api.get<ChatSession>(`/sessions/${id}`, undefined, withSignal(o)),
  create: (body: ChatSessionCreate) => api.post<ChatSession>('/sessions', body),
  update: (id: Uuid, body: ChatSessionUpdate) => api.patch<ChatSession>(`/sessions/${id}`, body),
  remove: (id: Uuid) => api.delete(`/sessions/${id}`),
  /** Sending a message is streamed: use `streamMessage` from `api/sse`. */
  messages: (id: Uuid, params: PageParams = {}, o?: Signal) =>
    api.get<Page<Message>>(`/sessions/${id}/messages`, { ...params }, withSignal(o)),
  sources: (id: Uuid, o?: Signal) =>
    api.get<SessionSource[]>(`/sessions/${id}/sources`, undefined, withSignal(o)),
  setSource: (id: Uuid, documentId: Uuid, state: SourceState | 'none') =>
    api.put<SourceStateOut>(`/sessions/${id}/sources/${documentId}`, { state }),
  collections: (id: Uuid, o?: Signal) =>
    api.get<CollectionSelection>(`/sessions/${id}/collections`, undefined, withSignal(o)),
  setCollections: (id: Uuid, collectionIds: Uuid[]) =>
    api.put<CollectionSelection>(`/sessions/${id}/collections`, { collection_ids: collectionIds }),
  messageContext: (messageId: Uuid, o?: Signal) =>
    api.get<MessageContext>(`/messages/${messageId}/context`, undefined, withSignal(o)),
  usedVersion: (id: Uuid, documentId: Uuid, number: number, o?: Signal) =>
    api.get<UsedVersion>(
      `/sessions/${id}/sources/${documentId}/versions/${number}`,
      undefined,
      withSignal(o),
    ),
  saveAsDocument: (id: Uuid, body: SaveAsDocumentBody) =>
    api.post<DocumentSummary>(`/sessions/${id}/save-as-document`, body),
  // Collaboration: members, draft, floor, stop.
  members: (id: Uuid, o?: Signal) =>
    api.get<SessionMember[]>(`/sessions/${id}/members`, undefined, withSignal(o)),
  putMember: (
    id: Uuid,
    userId: Uuid,
    body: { level: MemberLevel; acknowledge_personal_sources?: boolean },
  ) => api.put<SessionMember>(`/sessions/${id}/members/${userId}`, body),
  removeMember: (id: Uuid, userId: Uuid) => api.delete(`/sessions/${id}/members/${userId}`),
  memberCandidates: (id: Uuid, params: { q?: string } & PageParams = {}, o?: Signal) =>
    api.get<Page<MemberCandidate>>(
      `/sessions/${id}/member-candidates`,
      { ...params },
      withSignal(o),
    ),
  putDraft: (id: Uuid, text: string) =>
    api.put<void>(`/sessions/${id}/draft`, { text }, { silent: true }),
  deleteDraft: (id: Uuid) => api.delete(`/sessions/${id}/draft`, undefined, { silent: true }),
  takeFloor: (id: Uuid) => api.post<void>(`/sessions/${id}/floor/take`),
  stop: (id: Uuid, messageId: Uuid) => api.post<void>(`/sessions/${id}/messages/${messageId}/stop`),
};

// --- users, roles, settings, audit ------------------------------------------------------
export const usersApi = {
  list: (params: UserListParams = {}, o?: Signal) =>
    api.get<Page<User>>('/users', { ...params }, withSignal(o)),
  get: (id: Uuid) => api.get<User>(`/users/${id}`),
  create: (body: UserCreate) => api.post<User>('/users', body),
  update: (id: Uuid, body: UserUpdate) => api.patch<User>(`/users/${id}`, body),
  resetPassword: (id: Uuid, password: string) =>
    api.post<User>(`/users/${id}/reset-password`, { password }),
  resetMfa: (id: Uuid) => api.post<User>(`/users/${id}/reset-mfa`),
};

export const rolesApi = {
  list: (params: PageParams = {}, o?: Signal) =>
    api.get<Page<Role> | Page<RoleBrief>>('/roles', { ...params }, withSignal(o)),
  get: (id: Uuid) => api.get<Role>(`/roles/${id}`),
  create: (body: RoleCreate) => api.post<Role>('/roles', body),
  update: (id: Uuid, body: RoleUpdate) => api.patch<Role>(`/roles/${id}`, body),
  remove: (id: Uuid) => api.delete(`/roles/${id}`),
  permissions: (o?: Signal) =>
    api.get<Page<PermissionOut>>('/permissions', undefined, withSignal(o)),
};

export const settingsApi = {
  getSecurity: (o?: Signal) =>
    api.get<SecuritySettings>('/settings/security', undefined, withSignal(o)),
  putSecurity: (body: SecuritySettings) => api.put<SecuritySettings>('/settings/security', body),
};

export const auditApi = {
  list: (params: AuditListParams = {}, o?: Signal) =>
    api.get<Page<AuditEvent>>('/audit', { ...params }, withSignal(o)),
  catalogue: (o?: Signal) => api.get<AuditCatalogue>('/audit/actions', undefined, withSignal(o)),
};

export const statusApi = {
  get: (o?: Signal) => api.get<SystemStatusResponse>('/status', undefined, withSignal(o)),
};
