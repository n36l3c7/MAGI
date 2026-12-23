import type { IconName } from '../components';
import type { StringKey } from '../i18n';
import { PERMISSIONS, type Capabilities, type Me } from '../api/types';
import { paths } from './paths';

/**
 * Sections whose rule joins more than one permission: the server says in `/auth/me` whether
 * the user has them.
 */
const CAPABILITY_ROUTES: Readonly<Record<string, keyof Capabilities>> = {
  [paths.resources]: 'resources',
  [paths.resourcesTlp]: 'resources',
  [paths.resourcesReviews]: 'reviews',
  [paths.sessionTemplates]: 'session_templates',
  [paths.entities]: 'entities',
  [paths.team]: 'team',
  [paths.statusEvaluation]: 'evaluation',
};

/**
 * The other routes and the permission each needs; `null` means any signed-in user. This only
 * decides what the interface shows: the backend checks every call.
 */
export const ROUTE_ACCESS: Readonly<Record<string, string | null>> = {
  [paths.sessions]: PERMISSIONS.sessionsUse,
  // GET /providers needs `sessions.use`; `providers.manage` only adds the configuration.
  [paths.models]: PERMISSIONS.sessionsUse,
  // GET /status answers any member; the page itself shows the details only to those who may.
  [paths.status]: null,
  // Tabs of Stato, each behind its own permission.
  [paths.statusFeedback]: PERMISSIONS.feedbackRead,
  [paths.statusUsage]: PERMISSIONS.usageRead,
  [paths.statusSettings]: PERMISSIONS.settingsManage,
  [paths.statusTools]: PERMISSIONS.settingsManage,
  [paths.statusIntegrations]: PERMISSIONS.integrationsManage,
  // Everyone may see their own usage.
  [paths.profileUsage]: null,
  // Personal API keys: whoever lost `api_keys.use` still lists and revokes theirs.
  [paths.profileKeys]: null,
  [paths.account]: null,
  // Every signed-in user has notifications.
  [paths.notifications]: null,
};

/** What of `/auth/me` decides the navigation. */
export type Access = Pick<Me, 'permissions' | 'capabilities'>;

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

export function canAccessRoute(path: string, me: Access): boolean {
  const capability = CAPABILITY_ROUTES[path];
  if (capability) return me.capabilities[capability];
  const required = ROUTE_ACCESS[path];
  if (required === undefined) return false;
  return required === null || me.permissions.includes(required);
}

export function visibleNavItems(me: Access): NavItem[] {
  return NAV_ITEMS.filter((item) => canAccessRoute(item.path, me));
}

/** Where `/` goes: the first section the user can open. */
export function homePath(me: Access): string | null {
  return visibleNavItems(me)[0]?.path ?? null;
}
