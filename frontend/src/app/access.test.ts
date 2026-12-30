import { describe, expect, it } from 'vitest';
import type { SessionStatus } from '../api/types';
import { capabilitiesOf, makeMe } from '../test/fixtures';
import { nextFromSearch, resolveRedirect, safeNext, type Area } from './access';
import { canAccessRoute, homePath, visibleNavItems } from './navigation';

const anonymous: SessionStatus = { kind: 'anonymous' };
const mfaPending: SessionStatus = { kind: 'mfa_pending' };
const full = (permissions?: string[]): SessionStatus => ({
  kind: 'authenticated',
  me: makeMe(permissions ? { permissions } : {}),
});
const needsPassword: SessionStatus = {
  kind: 'authenticated',
  me: makeMe({ restriction: 'password_change_required' }),
};
const needsMfa: SessionStatus = {
  kind: 'authenticated',
  me: makeMe({ restriction: 'mfa_enrollment_required' }),
};

const at = (pathname: string, search = '') => ({ pathname, search });

describe('safeNext', () => {
  it.each([
    ['/sessions', '/sessions'],
    ['/resources?scope=mine', '/resources?scope=mine'],
    [null, null],
    ['', null],
    ['https://evil.test', null],
    ['//evil.test/x', null],
    ['/\\evil.test', null],
    ['javascript:alert(1)', null],
    ['/login', null],
    ['/login/mfa?x=1', null],
    ['/forced/password', null],
  ])('%s -> %s', (input, expected) => {
    expect(safeNext(input)).toBe(expected);
  });

  it('reads the next parameter of a query string', () => {
    expect(nextFromSearch('?next=%2Fresources%3Fq%3Da')).toBe('/resources?q=a');
    expect(nextFromSearch('?next=https%3A%2F%2Fevil.test')).toBeNull();
  });
});

describe('resolveRedirect', () => {
  it('sends an anonymous visitor to the login keeping the intended location', () => {
    expect(resolveRedirect(anonymous, 'app', at('/resources', '?scope=mine'))).toBe(
      '/login?next=%2Fresources%3Fscope%3Dmine',
    );
  });

  it('does not add next for the home page', () => {
    expect(resolveRedirect(anonymous, 'app', at('/'))).toBe('/login');
  });

  it.each(['mfa', 'forced-password', 'forced-mfa'] as Area[])(
    'sends an anonymous visitor from %s to the login',
    (area) => {
      expect(resolveRedirect(anonymous, area, at('/x'))).toBe('/login');
    },
  );

  it('lets an anonymous visitor see the login', () => {
    expect(resolveRedirect(anonymous, 'login', at('/login'))).toBeNull();
  });

  it('keeps a pending second factor on the MFA step', () => {
    expect(resolveRedirect(mfaPending, 'mfa', at('/login/mfa'))).toBeNull();
    expect(resolveRedirect(mfaPending, 'login', at('/login', '?next=%2Fstatus'))).toBe(
      '/login/mfa?next=%2Fstatus',
    );
    expect(resolveRedirect(mfaPending, 'app', at('/status'))).toBe('/login/mfa?next=%2Fstatus');
    expect(resolveRedirect(mfaPending, 'forced-password', at('/forced/password'))).toBe(
      '/login/mfa',
    );
  });

  it('confines a password-change session to the forced password page', () => {
    expect(resolveRedirect(needsPassword, 'forced-password', at('/forced/password'))).toBeNull();
    expect(resolveRedirect(needsPassword, 'app', at('/resources'))).toBe(
      '/forced/password?next=%2Fresources',
    );
    expect(resolveRedirect(needsPassword, 'forced-mfa', at('/forced/mfa'))).toBe(
      '/forced/password',
    );
    expect(resolveRedirect(needsPassword, 'login', at('/login'))).toBe('/forced/password');
  });

  it('confines an MFA-enrolment session to the forced enrolment page', () => {
    expect(resolveRedirect(needsMfa, 'forced-mfa', at('/forced/mfa'))).toBeNull();
    expect(resolveRedirect(needsMfa, 'app', at('/sessions'))).toBe('/forced/mfa?next=%2Fsessions');
    expect(resolveRedirect(needsMfa, 'forced-password', at('/forced/password'))).toBe(
      '/forced/mfa',
    );
  });

  it('lets a full session use the app and bounces it off the public and forced pages', () => {
    expect(resolveRedirect(full(), 'app', at('/resources'))).toBeNull();
    expect(resolveRedirect(full(), 'login', at('/login'))).toBe('/');
    expect(resolveRedirect(full(), 'login', at('/login', '?next=%2Fresources'))).toBe('/resources');
    expect(resolveRedirect(full(), 'login', at('/login', '?next=https%3A%2F%2Fevil.test'))).toBe(
      '/',
    );
    expect(resolveRedirect(full(), 'mfa', at('/login/mfa'))).toBe('/');
    expect(resolveRedirect(full(), 'forced-password', at('/forced/password'))).toBe('/');
    expect(resolveRedirect(full(), 'forced-mfa', at('/forced/mfa'))).toBe('/');
  });
});

describe('navigation by permission', () => {
  const access = (permissions: string[]) => ({
    permissions,
    capabilities: capabilitiesOf(permissions),
  });
  const labels = (permissions: string[]) => visibleNavItems(access(permissions)).map((i) => i.path);

  it('shows only Stato to someone with no permission', () => {
    expect(labels([])).toEqual(['/status']);
  });

  it('shows Sessioni, Risorse and Modelli to a reader', () => {
    expect(labels(['sessions.use', 'documents.read_shared', 'documents.write_own'])).toEqual([
      '/sessions',
      '/resources',
      '/entities',
      '/models',
      '/status',
    ]);
  });

  it('hides Sessioni and Modelli without sessions.use', () => {
    expect(labels(['documents.read_shared'])).toEqual(['/resources', '/entities', '/status']);
  });

  it.each(['users.manage', 'roles.manage', 'audit.read', 'settings.manage'])(
    '%s opens Team',
    (permission) => {
      expect(labels([permission])).toContain('/team');
    },
  );

  it('providers.manage alone does not open Modelli: the provider list needs sessions.use', () => {
    expect(labels(['providers.manage'])).toEqual(['/status']);
    expect(labels(['sessions.use'])).toContain('/models');
  });

  it('knows nothing about unlisted routes', () => {
    expect(canAccessRoute('/segreto', access(['users.manage']))).toBe(false);
  });

  it('follows the capabilities of the server, not the permissions behind them', () => {
    const granted = access(['documents.read_shared', 'users.manage', 'evaluation.read']);
    const denied = {
      ...granted,
      capabilities: capabilitiesOf([]),
    };
    for (const path of ['/resources', '/entities', '/team', '/status/evaluation']) {
      expect(canAccessRoute(path, granted)).toBe(true);
      expect(canAccessRoute(path, denied)).toBe(false);
    }
    const allowed = {
      permissions: [],
      capabilities: { ...capabilitiesOf([]), reviews: true, session_templates: true },
    };
    expect(canAccessRoute('/resources/reviews', allowed)).toBe(true);
    expect(canAccessRoute('/sessions/templates', allowed)).toBe(true);
  });

  it('picks the first reachable section as home', () => {
    expect(homePath(access(['documents.write_own']))).toBe('/resources');
    expect(homePath(access([]))).toBe('/status');
  });
});
