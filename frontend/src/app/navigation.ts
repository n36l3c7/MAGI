import type { IconName } from '../components';
import type { StringKey } from '../i18n';
import { PERMISSIONS } from '../api/types';
import { paths } from './paths';

/**
 * Single map of route -> permissions. A user sees (and may open) a route when they hold
 * at least ONE of the listed permissions; an empty list means any signed-in user.
 * This only decides what the interface shows: the backend checks every call.
 */
export const ROUTE_ACCESS: Readonly<Record<string, readonly string[]>> = {
  [paths.sessions]: [PERMISSIONS.sessionsUse],
  [paths.resources]: [PERMISSIONS.documentsReadShared, PERMISSIONS.documentsWriteOwn],
  [paths.resourcesTlp]: [PERMISSIONS.documentsReadShared, PERMISSIONS.documentsWriteOwn],
  // The queue of sharing requests: who asks (`share_own`) and who decides.
  [paths.resourcesReviews]: [PERMISSIONS.documentsShareOwn, PERMISSIONS.documentsReview],
  [paths.sessionTemplates]: [PERMISSIONS.sessionsUse, PERMISSIONS.templatesManage],
  // Same visibility rule as the documents the entities come from.
  [paths.entities]: [PERMISSIONS.documentsReadShared, PERMISSIONS.documentsWriteOwn],
  // GET /providers needs `sessions.use`; `providers.manage` only adds the configuration.
  [paths.models]: [PERMISSIONS.sessionsUse],
  // One tab per permission: the page shows the tabs the role allows.
  [paths.team]: [
    PERMISSIONS.usersManage,
    PERMISSIONS.rolesManage,
    PERMISSIONS.auditRead,
    PERMISSIONS.settingsManage,
  ],
  // GET /status answers any member; the page itself shows the details only to those who may.
  [paths.status]: [],
  // Tabs of Stato, each behind its own permission.
  [paths.statusFeedback]: [PERMISSIONS.feedbackRead],
  [paths.statusEvaluation]: [PERMISSIONS.evaluationRead],
  [paths.statusUsage]: [PERMISSIONS.usageRead],
  [paths.statusSettings]: [PERMISSIONS.settingsManage],
  // Everyone may see their own usage.
  [paths.profileUsage]: [],
  // Personal API keys: whoever lost `api_keys.use` still lists and revokes theirs.
  [paths.profileKeys]: [],
  [paths.account]: [],
  // Every signed-in user has notifications.
  [paths.notifications]: [],
};

export interface NavItem {
  path: string;
  label: StringKey;
  icon: IconName;
}

/** Navigation order. */
export const NAV_ITEMS: readonly NavItem[] = [
  { path: paths.sessions, label: 'nav.sessions', icon: 'sessions' },
  { path: paths.resources, label: 'nav.resources', icon: 'resources' },
  { path: paths.entities, label: 'nav.entities', icon: 'search' },
  { path: paths.models, label: 'nav.models', icon: 'models' },
  { path: paths.team, label: 'nav.team', icon: 'team' },
  { path: paths.status, label: 'nav.status', icon: 'status' },
];

/** Permissions a route needs in addition to one of `ROUTE_ACCESS` (all of them). */
const ROUTE_ALSO_REQUIRES: Readonly<Record<string, readonly string[]>> = {
  // The server refuses the evaluation to those who cannot read the shared documents.
  [paths.statusEvaluation]: [PERMISSIONS.documentsReadShared],
};

export function canAccessRoute(path: string, permissions: readonly string[]): boolean {
  const required = ROUTE_ACCESS[path];
  if (!required) return false;
  const also = ROUTE_ALSO_REQUIRES[path] ?? [];
  if (!also.every((permission) => permissions.includes(permission))) return false;
  return required.length === 0 || required.some((permission) => permissions.includes(permission));
}

export function visibleNavItems(permissions: readonly string[]): NavItem[] {
  return NAV_ITEMS.filter((item) => canAccessRoute(item.path, permissions));
}

/** Where `/` goes: the first section the user can open. */
export function homePath(permissions: readonly string[]): string | null {
  return visibleNavItems(permissions)[0]?.path ?? null;
}
