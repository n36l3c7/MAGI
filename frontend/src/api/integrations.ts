/** The Nik integration (wave 22): settings, trust, operations and accounts. */
import { api } from './client';
import type { Page, Tlp, Uuid } from './types';

export type TlsTrust = 'system' | 'pinned';
export type CheckName = 'tls' | 'health' | 'account' | 'openapi' | 'public_url';

export interface ConnectionTest {
  ok: boolean;
  /** `error` with `ok`: a warning about something to set. */
  checks: { name: CheckName; ok: boolean; error: string | null }[];
  /** The Nik account behind the key. */
  account: { username: string; display_name: string; roles: string[] } | null;
  api_version: string | null;
  operations: number | null;
  at: string;
}

export interface ServiceUser {
  id: Uuid;
  username: string;
  display_name: string;
  active: boolean;
  missing_permissions: string[];
  extra_permissions: string[];
}

export interface NikIntegration {
  kind: 'nik';
  enabled: boolean;
  base_url: string;
  /** The key itself is never returned. */
  has_api_key: boolean;
  tlp: Tlp;
  tls_trust: TlsTrust;
  certificate_fingerprint: string | null;
  service_user: ServiceUser | null;
  default_provider: string | null;
  default_model: string | null;
  add_assignee: boolean;
  add_followers: boolean;
  /** Playbooks may ask for runs that go on by themselves. */
  allow_autonomy: boolean;
  catalogue: {
    api_version: string;
    fetched_at: string;
    operations: number;
    unavailable: number;
    excluded: number;
    refresh_error: string | null;
  } | null;
  last_test: ConnectionTest | null;
  updated_at: string;
}

export interface NikPatch {
  enabled?: boolean;
  base_url?: string;
  api_key?: string | null;
  tlp?: Tlp;
  tls_trust?: TlsTrust;
  certificate_fingerprint?: string;
  service_user_id?: Uuid | null;
  default_provider?: string | null;
  default_model?: string | null;
  add_assignee?: boolean;
  add_followers?: boolean;
  allow_autonomy?: boolean;
}

export interface Certificate {
  base_url: string;
  fingerprint: string;
  subject: string;
  issuer: string;
  names: string[];
  not_before: string;
  not_after: string;
  /** The system authorities vouch for it: nothing to accept. */
  trusted: boolean;
}

export interface NameList {
  count: number;
  names: string[];
}

export interface RefreshResult {
  operations: number;
  added: NameList;
  removed: NameList;
  changed: NameList;
  /** Of those changed, the ones that were on: switched off until looked at. */
  needs_review: NameList;
  /** Another name, same method and path: the settings followed. */
  renamed: { count: number; names: { from: string; to: string }[] };
}

export type OperationKind = 'read' | 'write';

export interface Operation {
  name: string;
  method: string;
  path: string;
  title: string;
  description: string;
  tags: string[];
  /** In force; `declared_*` is what Nik says. */
  kind: OperationKind;
  declared_kind: OperationKind;
  destructive: boolean;
  declared_destructive: boolean;
  pinned: boolean;
  available: boolean;
  unavailable_reason: string | null;
  enabled: boolean;
  force_write: boolean;
  safe: boolean;
  safe_outdated: boolean;
  /** Switched off because Nik changed it: switching it on accepts the new definition. */
  needs_review: boolean;
  /** Arguments MAGI does not check, only Nik does. */
  loosened: string[];
  /** What Nik says its key needs for it (one of these). */
  nik_permission: string[];
  /** Of all that Nik publishes of it: sent back to allow what was shown, and nothing else. */
  definition: string | null;
}

export interface OperationList extends Page<Operation> {
  /** Of the whole catalogue, whatever the filters. */
  tags: { tag: string; operations: number; enabled: number }[];
  enabled: number;
  available: number;
  needs_review: number;
  excluded: number;
  /** Of all the operations together, for `bulk`. */
  definition: string | null;
}

export interface OperationParams {
  tag?: string;
  kind?: OperationKind;
  enabled?: boolean;
  available?: boolean;
  needs_review?: boolean;
  q?: string;
  limit?: number;
  offset?: number;
}

export type AccountState = 'exists' | 'missing' | 'disabled' | 'unknown';

export interface NikAccount {
  user_id: Uuid;
  username: string;
  display_name: string;
  active: boolean;
  external_username: string;
  /** Set by hand; else it is the MAGI username. */
  mapped: boolean;
  state: AccountState;
  is_service_user: boolean;
}

type Signal = { signal?: AbortSignal };
const withSignal = (o?: Signal) => (o?.signal ? { signal: o.signal } : {});
const BASE = '/integrations/nik';

export const nikApi = {
  get: (o?: Signal) =>
    api.get<NikIntegration | null>(BASE, undefined, { ...withSignal(o), nullable: true }),
  update: (body: NikPatch) => api.patch<NikIntegration>(BASE, body),
  remove: () => api.delete(BASE),
  probe: () => api.post<Certificate>(`${BASE}/probe`, {}),
  test: () => api.post<ConnectionTest>(`${BASE}/test`),
  refresh: () => api.post<RefreshResult>(`${BASE}/refresh`),
  operations: (params: OperationParams, o?: Signal) =>
    api.get<OperationList>(`${BASE}/operations`, { ...params }, withSignal(o)),
  /** `definition` as it was shown: `409 operation_changed` when it is another one now. */
  enableOperation: (name: string, definition: string | null) =>
    api.patch<Operation>(`${BASE}/operations/${encodeURIComponent(name)}`, {
      enabled: true,
      definition,
    }),
  disableOperation: (name: string) =>
    api.patch<Operation>(`${BASE}/operations/${encodeURIComponent(name)}`, { enabled: false }),
  /** To enable, with the `definition` of the list. */
  bulk: (body: {
    enabled: boolean;
    tag?: string;
    kind?: OperationKind;
    definition?: string | null;
  }) =>
    api.post<{ matched: number; changed: number; needs_review: number }>(
      `${BASE}/operations/bulk`,
      body,
    ),
  serviceUserCandidates: (params: { q?: string; limit?: number }, o?: Signal) =>
    api.get<Page<ServiceUser>>(`${BASE}/service-user-candidates`, { ...params }, withSignal(o)),
  accounts: (params: { q?: string; user_id?: Uuid; limit?: number; offset?: number }, o?: Signal) =>
    api.get<Page<NikAccount>>(`${BASE}/accounts`, { ...params }, withSignal(o)),
  setAccount: (userId: Uuid, external_username: string | null) =>
    api.put<NikAccount>(`${BASE}/accounts/${userId}`, { external_username }),
};
