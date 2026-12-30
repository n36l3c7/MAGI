/** In-app notifications: the contract of wave 12 (`/notifications`). */
import { api } from './client';
import type { PageParams, Uuid } from './types';

export const NOTIFICATION_KINDS = [
  'session.invited',
  'session.level_changed',
  'session.owner_changed',
  'document.changed',
  'document.index_failed',
  'feedback.received',
  'provider.down',
  'provider.model_without_tools',
  'evaluation.run_finished',
  'budget.warning',
  'api_key.expiring',
  'comment.mention',
  'comment.reply',
  'comment.on_my_document',
  'share_request.created',
  'share_request.decided',
  'document.review_due',
  'run.confirmation_wanted',
  'run.answer_wanted',
  'run.finished',
  'user_restore.requested',
  'user_restore.decided',
  'user_restore.rule_changed',
] as const;

export type NotificationKind = (typeof NOTIFICATION_KINDS)[number];

/** Security notices: the server refuses to switch them off. */
export const ALWAYS_ON_KINDS: readonly NotificationKind[] = ['user_restore.rule_changed'];

export interface NotificationParams {
  session_title?: string;
  document_title?: string;
  actor_name?: string;
  level?: string;
  /** `team`: the session was opened to the whole team. */
  scope?: string;
  provider_name?: string;
  /** The model id that refused tools. */
  model?: string;
  run_label?: string;
  /** Outcome of an evaluation run (strings; a metric nothing measured is left out). */
  status?: string;
  /** How the run ended: `done`, `failed` or `stopped_budget`. */
  outcome?: string;
  cases?: string;
  failed_cases?: string;
  recall_at_5?: string;
  recall_at_10?: string;
  mrr?: string;
  off_topic_rejection?: string;
  percent?: number | string;
  key_name?: string;
  /** The deleted user somebody asked to restore. */
  user_name?: string;
  /** Of a review: `soon` or `due`, and the date. */
  stage?: string;
  review_by?: string;
}

export interface NotificationLink {
  type:
    'session' | 'document' | 'run' | 'provider' | 'api_keys' | 'share_request' | 'user_deletion';
  id: string;
  message_id?: string;
  comment_id?: string;
}

export interface NotificationItem {
  id: Uuid;
  /** A kind this client does not know is shown with a generic sentence. */
  kind: NotificationKind | (string & {});
  created_at: string;
  read_at: string | null;
  /** The account that caused it was deleted: its name is only a placeholder. */
  actor_deleted?: boolean;
  /** Computed when read; empty when the target is not readable any more. */
  params: NotificationParams;
  link: NotificationLink | null;
}

export interface NotificationPage {
  items: NotificationItem[];
  total: number;
  unread: number;
}

export interface NotificationListParams extends PageParams {
  unread?: boolean;
}

/** A switch that is not a kind: on until the user turns it off. */
export const TEAM_SHARED_PREFERENCE = 'session.team_shared';

export type NotificationPreferences = Record<NotificationKind, boolean> & {
  [TEAM_SHARED_PREFERENCE]?: boolean;
};

export interface EmailSwitch {
  email: boolean;
  /** The kind can be sent by e-mail at all. */
  email_available: boolean;
}

export type EmailPreferences = Partial<Record<NotificationKind, EmailSwitch>> & {
  /** Alert mails can go out from this instance. */
  mail_enabled?: boolean;
};

type Signal = { signal?: AbortSignal };
const withSignal = (o?: Signal) => (o?.signal ? { signal: o.signal } : {});

export const notificationsApi = {
  list: (params: NotificationListParams = {}, o?: Signal) =>
    api.get<NotificationPage>('/notifications', { ...params }, withSignal(o)),
  read: (id: Uuid) => api.post<void>(`/notifications/${id}/read`),
  readAll: () => api.post<void>('/notifications/read-all'),
  remove: (id: Uuid) => api.delete(`/notifications/${id}`),
  preferences: (o?: Signal) =>
    api.get<Partial<NotificationPreferences>>(
      '/notifications/preferences',
      undefined,
      withSignal(o),
    ),
  savePreferences: (body: NotificationPreferences) =>
    api.put<Partial<NotificationPreferences>>('/notifications/preferences', body),
  emailPreferences: (o?: Signal) =>
    api.get<EmailPreferences>('/notifications/preferences/email', undefined, withSignal(o)),
  saveEmailPreferences: (body: Partial<Record<NotificationKind, boolean>>) =>
    api.put<EmailPreferences>('/notifications/preferences/email', body),
};
