/**
 * Thin typed functions over the REST resources. They return the parsed body and throw
 * ApiError; caching and invalidation are left to the caller (see `queryKeys`).
 */
import { allPages } from './allPages';
import { api, baseHeaders, buildUrl, failureFromResponse, itemsIn } from './client';
import type { Listing } from './client';
import { ApiError, ErrorCode, networkError } from './errors';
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
  DeletedItem,
  Folder,
  FolderList,
  UserDeletion,
  RestoreDecision,
  RestoreRequested,
  UserRestore,
  UserRestored,
  DeletionPreview,
  BulkAction,
  BulkOut,
  DocumentCreate,
  DocumentDetail,
  DocumentEntities,
  DocumentImport,
  DocumentListParams,
  DocumentPatch,
  DocumentSummary,
  DocumentVersion,
  DocumentVersionDetail,
  EvalCase,
  EvalCaseBody,
  EvalRun,
  EvalRunCreate,
  EvalRunList,
  SessionSummary,
  EntityDetail,
  EntityOverride,
  EntityOverrideIn,
  EntitySearchPage,
  EntitySearchParams,
  EntityType,
  EntityTypeCount,
  FeedbackBody,
  FeedbackItem,
  FeedbackListParams,
  FeedbackSummaryRow,
  IdentityConfirmation,
  MemberCandidate,
  MemberLevel,
  Message,
  MessageContext,
  MyFeedback,
  Page,
  PageParams,
  PermissionOut,
  Provider,
  OwnerlessSession,
  ProviderModel,
  ProviderModelAdd,
  ProviderModelPatch,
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
  SessionLabel,
  SessionListParams,
  SessionMember,
  SessionSearchPage,
  SessionSearchParams,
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
  ImportResult,
} from './types';

type Signal = { signal?: AbortSignal };
const withSignal = (o?: Signal) => (o?.signal ? { signal: o.signal } : {});

// --- providers --------------------------------------------------------------------------
export const providersApi = {
  list: (o?: Signal) =>
    api.get<Listing<Provider>>('/providers', undefined, withSignal(o)).then(itemsIn<Provider>),
  models: (id: string, o?: Signal) =>
    api
      .get<Listing<ProviderModel>>(
        `/providers/${encodeURIComponent(id)}/models`,
        undefined,
        withSignal(o),
      )
      .then(itemsIn<ProviderModel>),
  update: (id: string, body: ProviderPatch) =>
    api.patch<Provider>(`/providers/${encodeURIComponent(id)}`, body),
  test: (id: string) => api.post<ProviderTestResult>(`/providers/${encodeURIComponent(id)}/test`),
};

const modelPath = (providerId: string, modelId: string) =>
  `/providers/${encodeURIComponent(providerId)}/models/${encodeURIComponent(modelId)}`;

/** Models added by hand and capability overrides (`providers.manage`). */
export const providerModelsApi = {
  add: (providerId: string, body: ProviderModelAdd) =>
    api.post<ProviderModel>(`/providers/${encodeURIComponent(providerId)}/models`, body),
  update: (providerId: string, modelId: string, body: ProviderModelPatch) =>
    api.patch<ProviderModel>(modelPath(providerId, modelId), body),
  remove: (providerId: string, modelId: string) => api.delete(modelPath(providerId, modelId)),
};

// --- personal labels and pins -----------------------------------------------------------
export const labelsApi = {
  list: (o?: Signal) =>
    api
      .get<Listing<SessionLabel>>('/session-labels', undefined, withSignal(o))
      .then(itemsIn<SessionLabel>),
  create: (name: string) => api.post<SessionLabel>('/session-labels', { name }),
  rename: (id: Uuid, name: string) => api.patch<SessionLabel>(`/session-labels/${id}`, { name }),
  remove: (id: Uuid) => api.delete(`/session-labels/${id}`),
  attach: (id: Uuid, sessionId: Uuid) =>
    api.put<void>(`/session-labels/${id}/sessions/${sessionId}`),
  detach: (id: Uuid, sessionId: Uuid) => api.delete(`/session-labels/${id}/sessions/${sessionId}`),
};

// --- collections ------------------------------------------------------------------------
export const collectionsApi = {
  list: (o?: Signal) =>
    api
      .get<Listing<Collection>>('/collections', undefined, withSignal(o))
      .then(itemsIn<Collection>),
  create: (body: CollectionCreate) => api.post<Collection>('/collections', body),
  update: (id: Uuid, body: CollectionPatch) => api.patch<Collection>(`/collections/${id}`, body),
  remove: (id: Uuid) => api.delete(`/collections/${id}`),
};

// --- folders ----------------------------------------------------------------------------
export const foldersApi = {
  list: (collectionId: Uuid, o?: Signal) =>
    api.get<FolderList>(`/collections/${collectionId}/folders`, undefined, withSignal(o)),
  create: (collectionId: Uuid, body: { name: string; parent_id?: Uuid | null }) =>
    api.post<Folder>(`/collections/${collectionId}/folders`, body),
  update: (id: Uuid, body: { name?: string; parent_id?: Uuid | null }) =>
    api.patch<Folder>(`/folders/${id}`, body),
  remove: (id: Uuid) => api.delete(`/folders/${id}`),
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
    return api.upload<ImportResult>('/documents/import', form);
  },
  update: (id: Uuid, body: DocumentPatch) => api.patch<DocumentSummary>(`/documents/${id}`, body),
  remove: (id: Uuid) => api.delete(`/documents/${id}`),
  restore: (id: Uuid) => api.post<DocumentSummary>(`/documents/${id}/restore`),
  bulk: (body: BulkAction & { ids: Uuid[] }) => api.post<BulkOut>('/documents/bulk', body),
  saveContent: (id: Uuid, content: string, note?: string | null) =>
    api.put<ContentSaved>(`/documents/${id}/content`, { content, ...(note ? { note } : {}) }),
  reindex: (id: Uuid) => api.post<DocumentSummary>(`/documents/${id}/reindex`),
  /** URL of the original file of an imported document (use as a link, not through fetch). */
  originalUrl: (id: Uuid) => `/api/v1/documents/${id}/original`,
  restoreVersion: (id: Uuid, number: number) =>
    api.post<ContentSaved>(`/documents/${id}/versions/${number}/restore`),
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
  types: (o?: Signal) =>
    api
      .get<Listing<EntityTypeCount>>('/entities/types', undefined, withSignal(o))
      .then(itemsIn<EntityTypeCount>),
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
  /** Full-text search over the question and answer text of the sessions the caller can read. */
  search: (params: SessionSearchParams, o?: Signal) =>
    api.get<SessionSearchPage>('/sessions/search', { ...params }, withSignal(o)),
  create: (body: ChatSessionCreate) => api.post<ChatSession>('/sessions', body),
  update: (id: Uuid, body: ChatSessionUpdate) => api.patch<ChatSession>(`/sessions/${id}`, body),
  remove: (id: Uuid) => api.delete(`/sessions/${id}`),
  pin: (id: Uuid) => api.put<void>(`/sessions/${id}/pin`),
  unpin: (id: Uuid) => api.delete(`/sessions/${id}/pin`),
  /** Archived sessions of deleted users that nobody took over (`users.delete`). */
  ownerless: (params: PageParams = {}, o?: Signal) =>
    api.get<Page<OwnerlessSession>>('/sessions/ownerless', { ...params }, withSignal(o)),
  /** Sending a message is streamed: use `streamMessage` from `api/sse`. */
  messages: (id: Uuid, params: PageParams = {}, o?: Signal) =>
    api.get<Page<Message>>(`/sessions/${id}/messages`, { ...params }, withSignal(o)),
  sources: (id: Uuid, o?: Signal) =>
    api
      .get<Listing<SessionSource>>(`/sessions/${id}/sources`, undefined, withSignal(o))
      .then(itemsIn<SessionSource>),
  setSource: (id: Uuid, documentId: Uuid, state: SourceState | 'none') =>
    api.put<SourceStateOut>(`/sessions/${id}/sources/${documentId}`, { state }),
  collections: (id: Uuid, o?: Signal) =>
    api.get<CollectionSelection>(`/sessions/${id}/collections`, undefined, withSignal(o)),
  setCollections: (id: Uuid, collectionIds: Uuid[]) =>
    api.put<CollectionSelection>(`/sessions/${id}/collections`, { collection_ids: collectionIds }),
  messageContext: (id: Uuid, messageId: Uuid, o?: Signal) =>
    api.get<MessageContext>(
      `/sessions/${id}/messages/${messageId}/context`,
      undefined,
      withSignal(o),
    ),
  summary: (id: Uuid, o?: Signal) =>
    api.get<{ summary: SessionSummary | null }>(
      `/sessions/${id}/summary`,
      undefined,
      withSignal(o),
    ),
  usedVersion: (id: Uuid, documentId: Uuid, number: number, o?: Signal) =>
    api.get<UsedVersion>(
      `/sessions/${id}/sources/${documentId}/versions/${number}`,
      undefined,
      withSignal(o),
    ),
  /** Every question and answer of the turn of a message, oldest first. */
  variants: (id: Uuid, messageId: Uuid, o?: Signal) =>
    api
      .get<Listing<Message>>(
        `/sessions/${id}/messages/${messageId}/variants`,
        undefined,
        withSignal(o),
      )
      .then(itemsIn<Message>),
  activate: (id: Uuid, answerId: Uuid) =>
    api
      .post<Listing<Message>>(`/sessions/${id}/messages/${answerId}/activate`)
      .then(itemsIn<Message>),
  saveAsDocument: (id: Uuid, body: SaveAsDocumentBody) =>
    api.post<DocumentSummary>(`/sessions/${id}/save-as-document`, body),
  // Collaboration: members, draft, floor, stop.
  members: (id: Uuid, o?: Signal) =>
    api
      .get<Listing<SessionMember>>(`/sessions/${id}/members`, undefined, withSignal(o))
      .then(itemsIn<SessionMember>),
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
  /** The proof, here and below, is asked for over somebody who manages users. */
  resetPassword: (id: Uuid, password: string, proof: IdentityConfirmation = {}) =>
    api.post<User>(`/users/${id}/reset-password`, { password, ...proof }),
  resetMfa: (id: Uuid, proof: IdentityConfirmation = {}) =>
    api.post<User>(`/users/${id}/reset-mfa`, proof),
  deletionPreview: (id: Uuid, o?: Signal) =>
    api.get<DeletionPreview>(`/users/${id}/deletion-preview`, undefined, withSignal(o)),
  remove: (id: Uuid, body: IdentityConfirmation) => api.post<void>(`/users/${id}/delete`, body),
  /** Deleted accounts whose personal material is still kept. */
  deletions: (params: PageParams = {}, o?: Signal) =>
    api.get<Page<UserDeletion>>('/users/deletions', { ...params }, withSignal(o)),
  /** Audited by the server at every call. */
  deletionItems: (id: Uuid, params: PageParams = {}, o?: Signal) =>
    api.get<Page<DeletedItem>>(`/users/deletions/${id}/items`, { ...params }, withSignal(o)),
  /** Asks for it, or restores at once where no second person is needed. */
  restore: (id: Uuid, body: UserRestore) =>
    api.post<RestoreRequested | UserRestored>(`/users/deletions/${id}/restore`, body),
  approveRestore: (id: Uuid, body: RestoreDecision) =>
    api.post<UserRestored>(`/users/deletions/${id}/restore-request/approve`, body),
  rejectRestore: (id: Uuid, body: RestoreDecision & { reason?: string }) =>
    api.post<void>(`/users/deletions/${id}/restore-request/reject`, body),
  withdrawRestore: (id: Uuid) => api.delete(`/users/deletions/${id}/restore-request`),
  purge: (id: Uuid, body: IdentityConfirmation) =>
    api.post<void>(`/users/deletions/${id}/purge`, body),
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

// --- answer feedback --------------------------------------------------------------------
export const feedbackApi = {
  put: (sessionId: Uuid, messageId: Uuid, body: FeedbackBody) =>
    api.put<MyFeedback>(`/sessions/${sessionId}/messages/${messageId}/feedback`, body),
  remove: (sessionId: Uuid, messageId: Uuid) =>
    api.delete(`/sessions/${sessionId}/messages/${messageId}/feedback`),
  list: (params: FeedbackListParams = {}, o?: Signal) =>
    api.get<{ items: FeedbackItem[]; total: number }>('/feedback', { ...params }, withSignal(o)),
  summary: (params: { from?: string; to?: string } = {}, o?: Signal) =>
    api
      .get<Listing<FeedbackSummaryRow>>('/feedback/summary', { ...params }, withSignal(o))
      .then(itemsIn<FeedbackSummaryRow>),
};

// --- evaluation -------------------------------------------------------------------------
/** The collections come as a bare list or as a page: both are accepted. */
export function itemsOf<T>(body: T[] | { items?: T[] | null } | null | undefined): T[] {
  if (Array.isArray(body)) return body;
  return body?.items ?? [];
}

/** A text request (YAML in or out): the JSON client does not fit. */
async function textRequest(
  path: string,
  options: { method: 'GET' | 'POST'; body?: string; accept: string },
): Promise<string> {
  const headers: Record<string, string> = {
    Accept: options.accept,
    ...baseHeaders(options.method),
  };
  if (options.body !== undefined) headers['Content-Type'] = 'application/yaml';
  let response: Response;
  try {
    response = await fetch(buildUrl(path), {
      method: options.method,
      headers,
      body: options.body,
      credentials: 'same-origin',
      cache: 'no-store',
    });
  } catch (cause) {
    throw networkError(cause);
  }
  if (!response.ok) throw await failureFromResponse(response);
  return response.text();
}

export interface CasesImported {
  imported?: number;
  created?: number;
  updated?: number;
}

export const evaluationApi = {
  /** Every case: the server answers in pages. */
  cases: (o?: Signal) =>
    allPages<EvalCase>((params) => api.get('/evaluation/cases', { ...params }, withSignal(o))),
  createCase: (body: EvalCaseBody) => api.post<EvalCase>('/evaluation/cases', body),
  updateCase: (id: Uuid, body: Partial<EvalCaseBody>) =>
    api.patch<EvalCase>(`/evaluation/cases/${id}`, body),
  removeCase: (id: Uuid) => api.delete(`/evaluation/cases/${id}`),
  /** A case draft built from one piece of feedback; nothing is saved. */
  caseFromFeedback: (feedbackId: Uuid) =>
    api.post<Omit<EvalCaseBody, 'enabled'>>('/evaluation/cases/from-feedback', {
      feedback_id: feedbackId,
    }),
  exportYaml: () =>
    textRequest('/evaluation/cases/export', { method: 'GET', accept: 'application/yaml' }),
  importYaml: async (yaml: string): Promise<CasesImported> => {
    const text = await textRequest('/evaluation/cases/import', {
      method: 'POST',
      body: yaml,
      accept: 'application/json',
    });
    if (!text) return {};
    try {
      return JSON.parse(text) as CasesImported;
    } catch {
      throw new ApiError(200, ErrorCode.badResponse, 'The response was not valid JSON');
    }
  },
  runs: (params: PageParams = {}, o?: Signal) =>
    api.get<EvalRunList>('/evaluation/runs', { ...params }, withSignal(o)),
  run: (id: Uuid, o?: Signal) =>
    api.get<EvalRun>(`/evaluation/runs/${id}`, undefined, withSignal(o)),
  createRun: (body: EvalRunCreate) => api.post<EvalRun>('/evaluation/runs', body),
  removeRun: (id: Uuid) => api.delete(`/evaluation/runs/${id}`),
};
