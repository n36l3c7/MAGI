/** Wave 14: personal API keys (`/api-keys`, `/users/{id}/api-keys`). */
import { api } from './client';
import type { Uuid } from './types';

type Signal = { signal?: AbortSignal };
const withSignal = (o?: Signal) => (o?.signal ? { signal: o.signal } : {});

/** Permissions a key can never carry, whatever the owner holds. */
export const KEY_FORBIDDEN_SCOPES: readonly string[] = [
  'users.manage',
  'roles.manage',
  'providers.manage',
  'settings.manage',
  'collections.manage',
  'audit.read',
];

export interface ApiKey {
  id: Uuid;
  name: string;
  /** The 8 character public id; the visible prefix is `magi_<public_id>`. */
  public_id: string;
  /** Permission names; null or empty means "all the permissions the key may carry". */
  scopes: string[] | null;
  created_at: string;
  expires_at: string;
  last_used_at: string | null;
  last_used_ip: string | null;
  revoked_at: string | null;
}

export interface ApiKeyList {
  items: ApiKey[];
  /** Instance maximum of `expires_in_days` (setting `api_key_max_days`). */
  max_days: number;
  /** Most active keys per user. */
  max_keys: number;
  /** A fresh TOTP code is needed to create a key. */
  mfa_required: boolean;
}

export interface ApiKeyCreate {
  name: string;
  expires_in_days: number;
  scopes?: string[];
  mfa_code?: string;
}

/** The creation answer: the key itself, shown once, plus the stored record. */
export type ApiKeyCreated = ApiKey & { key: string };

export const apiKeysApi = {
  list: (o?: Signal) => api.get<ApiKeyList | ApiKey[]>('/api-keys', undefined, withSignal(o)),
  create: (body: ApiKeyCreate) => api.post<ApiKeyCreated>('/api-keys', body),
  revoke: (id: Uuid) => api.delete(`/api-keys/${id}`),
  ofUser: (userId: Uuid, o?: Signal) =>
    api.get<{ items: ApiKey[] } | ApiKey[]>(`/users/${userId}/api-keys`, undefined, withSignal(o)),
  revokeOfUser: (userId: Uuid, keyId: Uuid) => api.delete(`/users/${userId}/api-keys/${keyId}`),
};

export const apiKeyQueryKeys = {
  own: ['api-keys', 'own'] as const,
  ofUser: (userId: Uuid) => ['api-keys', 'user', userId] as const,
};

/** Normalizes the list answer; the server may send the bare array. */
export function readKeyList(
  raw: ApiKeyList | ApiKey[] | { items: ApiKey[] },
): Partial<ApiKeyList> & {
  items: ApiKey[];
} {
  return Array.isArray(raw) ? { items: raw } : raw;
}
