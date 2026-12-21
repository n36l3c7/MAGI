import type { Me, Provider, SessionRestriction } from '../api/types';

export const ALL_PERMISSIONS = [
  'sessions.use',
  'documents.read_shared',
  'documents.write_own',
  'documents.edit_shared',
  'documents.share_own',
  'entities.edit',
  'collections.manage',
  'providers.manage',
  'users.manage',
  'roles.manage',
  'audit.read',
  'settings.manage',
];

export const READER_PERMISSIONS = ['sessions.use', 'documents.read_shared', 'documents.write_own'];

interface MeOptions {
  permissions?: string[];
  restriction?: SessionRestriction | null;
  mfaEnabled?: boolean;
  mfaRequired?: boolean;
  roleName?: string;
  displayName?: string;
}

export function makeMe(options: MeOptions = {}): Me {
  const restriction = options.restriction ?? null;
  return {
    user: {
      id: '11111111-1111-4111-8111-111111111111',
      username: 'alice',
      display_name: options.displayName ?? 'Alice Rossi',
      email: 'alice@example.test',
      role_id: '22222222-2222-4222-8222-222222222222',
      is_active: true,
      must_change_password: restriction === 'password_change_required',
      mfa_enabled: options.mfaEnabled ?? false,
      created_at: '2026-01-01T10:00:00Z',
      last_login_at: '2026-12-20T09:30:00Z',
    },
    role: { id: '22222222-2222-4222-8222-222222222222', name: options.roleName ?? 'editor' },
    permissions: options.permissions ?? READER_PERMISSIONS,
    mfa_required: options.mfaRequired ?? false,
    session: {
      state: restriction ? 'restricted' : 'full',
      restriction,
      expires_at: '2026-12-22T10:00:00Z',
    },
  };
}

export function makeProvider(overrides: Partial<Provider> = {}): Provider {
  return {
    id: 'claude',
    display_name: 'Claude',
    kind: 'anthropic',
    enabled: true,
    configured: true,
    key_source: 'environment',
    health: { status: 'ok', detail: '' },
    ...overrides,
  };
}

/** A JSON error body in the backend's shape. */
export const errorBody = (code: string, message = code) => ({ detail: { code, message } });
