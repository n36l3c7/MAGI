/** Comments, share requests, session templates and document reviews (wave 17). */
import { api } from './client';
import type {
  Comment,
  CommentCreate,
  CommentFilter,
  CommentPage,
  DocumentSummary,
  MentionCandidate,
  Page,
  PageParams,
  SessionTemplate,
  SessionTemplateBody,
  ShareRequest,
  ShareRequestDetail,
  ShareRequestListParams,
  TemplateScope,
  Uuid,
} from './types';

type Signal = { signal?: AbortSignal };
const withSignal = (o?: Signal) => (o?.signal ? { signal: o.signal } : {});

export const commentsApi = {
  list: (documentId: Uuid, params: { status?: CommentFilter } & PageParams, o?: Signal) =>
    api.get<CommentPage>(`/documents/${documentId}/comments`, { ...params }, withSignal(o)),
  create: (documentId: Uuid, body: CommentCreate) =>
    api.post<Comment>(`/documents/${documentId}/comments`, body),
  update: (id: Uuid, body: string, mentions: Uuid[]) =>
    api.patch<Comment>(`/comments/${id}`, { body, mention_user_ids: mentions }),
  remove: (id: Uuid) => api.delete(`/comments/${id}`),
  resolve: (id: Uuid) => api.post<Comment>(`/comments/${id}/resolve`),
  reopen: (id: Uuid) => api.post<Comment>(`/comments/${id}/reopen`),
  /** Who may read the document: the people a mention can reach. */
  mentionable: (documentId: Uuid, q: string, limit: number, o?: Signal) =>
    api.get<{ items: MentionCandidate[] }>(
      `/documents/${documentId}/mentionable`,
      { q, limit },
      withSignal(o),
    ),
};

export const shareRequestsApi = {
  create: (documentId: Uuid, note: string) =>
    api.post<ShareRequest>(`/documents/${documentId}/share-requests`, { note }),
  list: (params: ShareRequestListParams, o?: Signal) =>
    api.get<Page<ShareRequest>>('/share-requests', { ...params }, withSignal(o)),
  /** Every read by a reviewer is audited: call it only when a person asked to open it. */
  get: (id: Uuid, o?: Signal) =>
    api.get<ShareRequestDetail>(`/share-requests/${id}`, undefined, withSignal(o)),
  approve: (id: Uuid, note: string) =>
    api.post<ShareRequest>(`/share-requests/${id}/approve`, { note }),
  reject: (id: Uuid, note: string) =>
    api.post<ShareRequest>(`/share-requests/${id}/reject`, { note }),
  withdraw: (id: Uuid) => api.post<ShareRequest>(`/share-requests/${id}/withdraw`),
};

export const templatesApi = {
  list: (params: { scope?: TemplateScope } & PageParams, o?: Signal) =>
    api.get<Page<SessionTemplate>>('/session-templates', { ...params }, withSignal(o)),
  create: (body: SessionTemplateBody) => api.post<SessionTemplate>('/session-templates', body),
  update: (id: Uuid, body: Partial<SessionTemplateBody>) =>
    api.patch<SessionTemplate>(`/session-templates/${id}`, body),
  remove: (id: Uuid) => api.delete(`/session-templates/${id}`),
};

export const reviewsApi = {
  markReviewed: (documentId: Uuid, reviewBy?: string | null) =>
    api.post<DocumentSummary>(
      `/documents/${documentId}/reviewed`,
      reviewBy === undefined ? {} : { review_by: reviewBy },
    ),
  counts: (o?: Signal) =>
    api.get<{ due: number; overdue: number; none: number }>(
      '/documents/review-counts',
      undefined,
      withSignal(o),
    ),
};
