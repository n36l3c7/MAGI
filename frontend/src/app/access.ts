import type { SessionStatus } from '../api/types';
import { paths } from './paths';

/** Which kind of screen is asking. */
export type Area =
  'app' | 'setup' | 'login' | 'mfa' | 'forced-password' | 'forced-mfa' | 'recovery';

interface LocationLike {
  pathname: string;
  search: string;
  hash?: string;
}

const NEXT_PARAM = 'next';

/** Accepts only in-app absolute paths: never a full URL, `//host` or a login screen. */
export function safeNext(value: string | null | undefined): string | null {
  if (!value || !value.startsWith('/') || value.startsWith('//') || value.includes('\\'))
    return null;
  if (/^\/(login|forced|setup|recover|recover-request)(\/|\?|#|$)/.test(value)) return null;
  return value;
}

export function nextFromSearch(search: string): string | null {
  return safeNext(new URLSearchParams(search).get(NEXT_PARAM));
}

function withNext(path: string, next: string | null): string {
  return next && next !== '/' ? `${path}?${NEXT_PARAM}=${encodeURIComponent(next)}` : path;
}

function areaPath(area: Area): string {
  switch (area) {
    case 'setup':
      return paths.setup;
    case 'login':
      return paths.login;
    case 'mfa':
      return paths.loginMfa;
    case 'forced-password':
      return paths.forcedPassword;
    case 'forced-mfa':
      return paths.forcedMfa;
    case 'recovery':
      return paths.recoverRequest;
    case 'app':
      return paths.home;
  }
}

/**
 * Decides where a screen must send the user, or null to render it.
 *
 * - anonymous: only the login, first-run and password recovery screens; the intended location rides along as `next`.
 * - second factor pending: only the MFA step.
 * - restricted session: only the forced step that matches the restriction.
 * - full session: the app; the public and forced screens bounce to `next` or home.
 */
export function resolveRedirect(
  session: SessionStatus,
  area: Area,
  location: LocationLike,
): string | null {
  const here = safeNext(`${location.pathname}${location.search}${location.hash ?? ''}`);
  const carried = nextFromSearch(location.search);

  if (session.kind === 'anonymous') {
    if (area === 'login' || area === 'setup' || area === 'recovery') return null;
    return withNext(paths.login, area === 'app' ? here : null);
  }

  if (session.kind === 'mfa_pending') {
    if (area === 'mfa') return null;
    return withNext(paths.loginMfa, area === 'app' ? here : carried);
  }

  const { restriction } = session.me.session;
  if (restriction === 'password_change_required') {
    return area === 'forced-password'
      ? null
      : withNext(paths.forcedPassword, area === 'app' ? here : carried);
  }
  if (restriction === 'mfa_enrollment_required') {
    return area === 'forced-mfa'
      ? null
      : withNext(paths.forcedMfa, area === 'app' ? here : carried);
  }

  if (session.me.session.state !== 'full') {
    // An unknown restricted state: treat like a password change, the safest forced step.
    return area === 'forced-password' ? null : paths.forcedPassword;
  }
  return area === 'app' ? null : (carried ?? areaPath('app'));
}
