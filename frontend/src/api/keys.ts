import type {
  AuditListParams,
  DocumentListParams,
  PageParams,
  SessionListParams,
  UserListParams,
  Uuid,
} from './types';

/** Central query-key factory: the same key means the same data everywhere. */
export const queryKeys = {
  session: ['auth', 'session'] as const,
  status: ['status'] as const,
  /** Whether the first account is still to be made. Under `auth` like the session. */
  bootstrap: ['auth', 'bootstrap'] as const,
  /** Public, under `auth`: signing out does not drop it. */
  health: ['auth', 'health'] as const,
  /** Under `status`, so that a refresh of the status reads the history again. */
  statusHistory: (module: string) => ['status', 'history', module] as const,
  providers: ['providers'] as const,
  providerModels: (id: string) => ['providers', id, 'models'] as const,
  collections: ['collections'] as const,
  documents: ['documents'] as const,
  documentList: (params: DocumentListParams) => ['documents', 'list', params] as const,
  /** Under `documents`: a change of a document refreshes the counts of the folders. */
  folders: (collectionId: Uuid) => ['documents', 'folders', collectionId] as const,
  document: (id: Uuid) => ['documents', 'detail', id] as const,
  documentVersions: (id: Uuid, params?: PageParams) =>
    ['documents', 'detail', id, 'versions', params ?? {}] as const,
  documentVersion: (id: Uuid, number: number) =>
    ['documents', 'detail', id, 'versions', number] as const,
  documentEntities: (id: Uuid) => ['documents', 'detail', id, 'entities'] as const,
  documentRelated: (id: Uuid) => ['documents', 'detail', id, 'related'] as const,
  entityTypes: ['entities', 'types'] as const,
  entitySearch: (params: unknown) => ['entities', 'search', params] as const,
  entityDetail: (type: string, value: string) => ['entities', 'detail', type, value] as const,
  entityDocuments: (type: string, value: string, params?: PageParams) =>
    ['entities', type, value, params ?? {}] as const,
  search: (body: unknown) => ['search', body] as const,
  sessions: ['sessions'] as const,
  sessionLabels: ['session-labels'] as const,
  ownerlessSessions: (params: PageParams) => ['sessions', 'ownerless', params] as const,
  sessionList: (params: SessionListParams) => ['sessions', 'list', params] as const,
  chatSession: (id: Uuid) => ['sessions', 'detail', id] as const,
  messages: (sessionId: Uuid, params?: PageParams) =>
    ['sessions', 'detail', sessionId, 'messages', params ?? {}] as const,
  sessionMembers: (sessionId: Uuid) => ['sessions', 'detail', sessionId, 'members'] as const,
  memberCandidates: (sessionId: Uuid, q: string) =>
    ['sessions', 'detail', sessionId, 'member-candidates', q] as const,
  sources: (sessionId: Uuid) => ['sessions', 'detail', sessionId, 'sources'] as const,
  variants: (sessionId: Uuid, messageId: Uuid) =>
    ['sessions', 'detail', sessionId, 'variants', messageId] as const,
  /** Outside `sessions`: a change of the session must not download the files again. */
  attachment: (sessionId: Uuid, id: Uuid) => ['attachments', sessionId, id] as const,
  sessionSummary: (sessionId: Uuid) => ['sessions', 'detail', sessionId, 'summary'] as const,
  sessionCollections: (sessionId: Uuid) =>
    ['sessions', 'detail', sessionId, 'collections'] as const,
  steps: (sessionId: Uuid, messageId: Uuid, version: string | number = 'saved') =>
    ['sessions', 'detail', sessionId, 'steps', messageId, version] as const,
  nikActivity: (sessionId: Uuid) => ['sessions', 'detail', sessionId, 'nik-activity'] as const,
  stepContext: (sessionId: Uuid, messageId: Uuid, step: number) =>
    ['sessions', 'detail', sessionId, 'steps', messageId, 'context', step] as const,
  toolApprovals: (sessionId: Uuid) => ['sessions', 'detail', sessionId, 'tool-approvals'] as const,
  verdict: (sessionId: Uuid) => ['sessions', 'detail', sessionId, 'verdict'] as const,
  /** Outside `sessions`: polled on its own. */
  pendingCalls: ['pending-tool-calls'] as const,
  tools: ['tools'] as const,
  nik: ['integrations', 'nik', 'settings'] as const,
  nikOperations: ['integrations', 'nik', 'operations'] as const,
  nikOperationList: (params: unknown) => ['integrations', 'nik', 'operations', params] as const,
  nikCandidates: (params: unknown) => ['integrations', 'nik', 'candidates', params] as const,
  nikAccounts: ['integrations', 'nik', 'accounts'] as const,
  nikAccountList: (params: unknown) => ['integrations', 'nik', 'accounts', params] as const,
  messageEntities: (messageId: Uuid) => ['messages', messageId, 'entities'] as const,
  messageContext: (messageId: Uuid) => ['messages', messageId, 'context'] as const,
  usedVersion: (sessionId: Uuid, documentId: Uuid, number: number) =>
    ['sessions', 'detail', sessionId, 'sources', documentId, 'versions', number] as const,
  users: (params: UserListParams) => ['users', params] as const,
  roles: (params?: PageParams) => ['roles', params ?? {}] as const,
  permissions: ['permissions'] as const,
  securitySettings: ['settings', 'security'] as const,
  audit: (params: AuditListParams) => ['audit', params] as const,
  auditCatalogue: ['audit', 'catalogue'] as const,
  feedback: ['feedback'] as const,
  feedbackList: (params: unknown) => ['feedback', 'list', params] as const,
  feedbackSummary: (params: unknown) => ['feedback', 'summary', params] as const,
  evalCases: ['evaluation', 'cases'] as const,
  sessionSearch: (params: unknown) => ['sessions', 'search', params] as const,
  notifications: ['notifications'] as const,
  notificationsUnread: ['notifications', 'unread'] as const,
  notificationLists: ['notifications', 'list'] as const,
  notificationList: (params: unknown) => ['notifications', 'list', params] as const,
  notificationPreferences: ['notifications', 'preferences'] as const,
  notificationEmailPreferences: ['notifications', 'preferences', 'email'] as const,
  mailSettings: ['settings', 'mail'] as const,
  usage: (params: unknown) => ['usage', 'all', params] as const,
  usageMe: (params: unknown) => ['usage', 'me', params] as const,
  sessionExportMeta: (id: Uuid) => ['sessions', 'detail', id, 'export-meta'] as const,
  usagePrices: ['usage', 'prices'] as const,
  usageBudgets: ['usage', 'budgets'] as const,
  instanceSettings: ['settings', 'instance'] as const,
  tlpPolicy: ['tlp-policy'] as const,
  comments: (documentId: Uuid) => ['comments', documentId] as const,
  commentList: (documentId: Uuid, params: unknown) =>
    ['comments', documentId, 'list', params] as const,
  mentionable: (documentId: Uuid, q: string) => ['mentionable', documentId, q] as const,
  shareRequests: ['share-requests'] as const,
  shareRequestList: (params: unknown) => ['share-requests', 'list', params] as const,
  /** Outside `shareRequests`: invalidating the lists must never read (and audit) a detail. */
  shareRequestDetail: (id: Uuid) => ['share-request-detail', id] as const,
  sessionTemplates: ['session-templates'] as const,
  sessionTemplateList: (params: unknown) => ['session-templates', 'list', params] as const,
  /** Under `documents`: a change of a document refreshes the counts. */
  reviewCounts: ['documents', 'review-counts'] as const,
  evalRuns: ['evaluation', 'runs'] as const,
  evalRun: (id: Uuid) => ['evaluation', 'runs', id] as const,
};
