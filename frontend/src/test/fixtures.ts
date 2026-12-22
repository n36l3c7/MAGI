import type {
  Capabilities,
  Me,
  ModuleLevel,
  ModuleStatusOut,
  Provider,
  Role,
  SessionRestriction,
  SystemStatusResponse,
  User,
} from '../api/types';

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
  modelKnowledgeDefault?: boolean;
}

/** What the server answers in `capabilities` for these permissions (`schemas.Capabilities`). */
export function capabilitiesOf(permissions: readonly string[]): Capabilities {
  const any = (...wanted: string[]) => wanted.some((p) => permissions.includes(p));
  const documents = any('documents.read_shared', 'documents.write_own');
  return {
    evaluation:
      permissions.includes('evaluation.read') && permissions.includes('documents.read_shared'),
    resources: documents,
    entities: documents,
    reviews: any('documents.share_own', 'documents.review'),
    session_templates: any('sessions.use', 'templates.manage'),
    team: any('users.manage', 'roles.manage', 'audit.read', 'settings.manage'),
  };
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
    capabilities: capabilitiesOf(options.permissions ?? READER_PERMISSIONS),
    mfa_required: options.mfaRequired ?? false,
    model_knowledge_default: options.modelKnowledgeDefault ?? true,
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
    kind: 'claude',
    enabled: true,
    configured: true,
    requires_key: true,
    credential: 'api_key',
    allows_custom_base_url: false,
    key_source: 'environment',
    health: { status: 'ok', detail: '' },
    ...overrides,
  };
}

/** A JSON error body in the backend's shape. */
export const errorBody = (code: string, message = code) => ({ detail: { code, message } });

type ModuleOverride = Partial<ModuleStatusOut>;

interface StatusOverrides {
  verdict?: ModuleLevel;
  critical?: boolean;
  detailed?: boolean;
  casper?: ModuleOverride;
  melchior?: ModuleOverride;
  balthasar?: ModuleOverride;
}

/** A GET /status body: every module operational unless overridden. */
export function makeStatus(overrides: StatusOverrides = {}): SystemStatusResponse {
  const module = (override: ModuleOverride = {}): ModuleStatusOut => ({
    status: 'operational',
    label: 'The API and the database are working',
    details: null,
    ...override,
  });
  const casper = module(overrides.casper);
  const melchior = module({ label: 'Search and indexing are working', ...overrides.melchior });
  const balthasar = module({
    label: 'The configured model providers are answering',
    ...overrides.balthasar,
  });
  const rank = { operational: 0, degraded: 1, down: 2 } as const;
  const worst = [casper, melchior, balthasar]
    .map((m) => m.status)
    .reduce((a, b) => (rank[b] > rank[a] ? b : a));
  return {
    verdict: overrides.verdict ?? worst,
    critical: overrides.critical ?? false,
    checked_at: '2026-12-21T10:15:00Z',
    detailed: overrides.detailed ?? false,
    casper,
    melchior,
    balthasar,
  };
}

export function makeUser(overrides: Partial<User> = {}): User {
  return {
    id: '33333333-3333-4333-8333-333333333333',
    username: 'bruno',
    display_name: 'Bruno Verdi',
    email: null,
    role_id: '22222222-2222-4222-8222-222222222222',
    is_active: true,
    must_change_password: false,
    mfa_enabled: false,
    created_at: '2026-02-01T10:00:00Z',
    last_login_at: null,
    ...overrides,
  };
}

export function makeRole(overrides: Partial<Role> = {}): Role {
  return {
    id: '22222222-2222-4222-8222-222222222222',
    name: 'editor',
    description: '',
    is_system: true,
    mfa_required: false,
    permissions: ['sessions.use', 'documents.read_shared'],
    user_count: 1,
    created_at: '2026-01-01T10:00:00Z',
    updated_at: '2026-01-01T10:00:00Z',
    ...overrides,
  };
}

export const page = <T>(
  items: T[],
  extra: { limit?: number; offset?: number; total?: number } = {},
) => ({
  items,
  total: extra.total ?? items.length,
  limit: extra.limit ?? 25,
  offset: extra.offset ?? 0,
});
