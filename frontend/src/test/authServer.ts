import { listing } from './listing';
import { http, HttpResponse } from 'msw';
import type { Me, SessionRestriction } from '../api/types';
import { errorBody, makeMe, makeProvider } from './fixtures';
import { server } from './server';

type ServerSession = 'anonymous' | 'mfa_pending' | Me;

export interface RecordedCall {
  method: string;
  path: string;
  body: unknown;
  csrf: string | null;
}

const ok = (state: string, restriction: SessionRestriction | null = null) => ({
  state,
  restriction,
});

/**
 * A small in-memory stand-in for the auth endpoints. `session` is what `/auth/me` reports;
 * the other handlers move it along like the real backend does.
 */
export function mockAuthServer(initial: ServerSession = 'anonymous') {
  const api = {
    session: initial as ServerSession,
    calls: [] as RecordedCall[],
    /** The password the login (and the re-authentication prompts) accept. */
    validPassword: 'correct horse battery',
    /** What a successful login produces. */
    afterLogin: 'full' as 'full' | 'mfa_pending' | SessionRestriction,
    permissions: undefined as string[] | undefined,
    mfaEnabled: false,
    totp: '123456',
    recoveryCode: 'abcd-efgh-ijkl',
    lockedOut: false,
    /** No account yet: the first-run page is open. */
    bootstrapNeeded: false,
    /** How often the bootstrap state was read. Kept apart from `calls`. */
    bootstrapChecks: 0,
  };

  const record = async (request: Request) => {
    let body: unknown = null;
    try {
      body = await request.clone().json();
    } catch {
      /* no body */
    }
    api.calls.push({
      method: request.method,
      path: new URL(request.url).pathname.replace('/api/v1', ''),
      body,
      csrf: request.headers.get('X-MAGI-CSRF'),
    });
    return body as Record<string, unknown> | null;
  };

  const meFor = (restriction: SessionRestriction | null) =>
    makeMe({
      restriction,
      mfaEnabled: api.mfaEnabled,
      ...(api.permissions ? { permissions: api.permissions } : {}),
    });

  server.use(
    http.get('/api/v1/auth/me', () => {
      if (api.session === 'anonymous') {
        return HttpResponse.json(errorBody('not_authenticated'), { status: 401 });
      }
      if (api.session === 'mfa_pending') {
        return HttpResponse.json(errorBody('mfa_verification_required'), { status: 403 });
      }
      return HttpResponse.json(api.session);
    }),

    http.get('/api/v1/auth/bootstrap', () => {
      api.bootstrapChecks += 1;
      return HttpResponse.json({ needed: api.bootstrapNeeded });
    }),

    http.post('/api/v1/auth/bootstrap', async ({ request }) => {
      const body = await record(request);
      if (!api.bootstrapNeeded) {
        return HttpResponse.json(errorBody('already_set_up'), { status: 409 });
      }
      api.bootstrapNeeded = false;
      api.validPassword = String(body?.['password']);
      return HttpResponse.json({ username: body?.['username'] }, { status: 201 });
    }),

    http.post('/api/v1/auth/login', async ({ request }) => {
      const body = await record(request);
      if (api.lockedOut || body?.['password'] !== api.validPassword) {
        return HttpResponse.json(errorBody('invalid_credentials', 'Invalid credentials'), {
          status: 401,
        });
      }
      if (api.afterLogin === 'mfa_pending') api.session = 'mfa_pending';
      else api.session = meFor(api.afterLogin === 'full' ? null : api.afterLogin);
      return HttpResponse.json({
        state: api.afterLogin === 'mfa_pending' ? 'mfa_pending' : 'full',
        token: null,
        expires_at: '2026-12-22T10:00:00Z',
      });
    }),

    http.post('/api/v1/auth/mfa/verify', async ({ request }) => {
      const body = await record(request);
      const good = body?.['code'] === api.totp || body?.['recovery_code'] === api.recoveryCode;
      if (!good) return HttpResponse.json(errorBody('invalid_code'), { status: 401 });
      api.session = meFor(null);
      return HttpResponse.json({ state: 'full', token: null, expires_at: '2026-12-22T10:00:00Z' });
    }),

    http.post('/api/v1/auth/logout', async ({ request }) => {
      await record(request);
      api.session = 'anonymous';
      return new HttpResponse(null, { status: 204 });
    }),

    http.post('/api/v1/auth/password', async ({ request }) => {
      const body = await record(request);
      if (body?.['current_password'] !== api.validPassword) {
        return HttpResponse.json(errorBody('invalid_password'), { status: 403 });
      }
      if (body?.['new_password'] === api.validPassword) {
        return HttpResponse.json(errorBody('password_policy'), { status: 400 });
      }
      api.validPassword = String(body?.['new_password']);
      api.session = meFor(null);
      return HttpResponse.json(ok('full'));
    }),

    http.post('/api/v1/auth/mfa/enroll', async ({ request }) => {
      const body = await record(request);
      if (body?.['password'] !== api.validPassword) {
        return HttpResponse.json(errorBody('invalid_password'), { status: 403 });
      }
      return HttpResponse.json({
        secret: 'JBSWY3DPEHPK3PXP',
        otpauth_uri: 'otpauth://totp/MAGI:alice?secret=JBSWY3DPEHPK3PXP&issuer=MAGI',
      });
    }),

    http.post('/api/v1/auth/mfa/confirm', async ({ request }) => {
      const body = await record(request);
      if (body?.['code'] !== api.totp) {
        return HttpResponse.json(errorBody('invalid_code'), { status: 400 });
      }
      api.mfaEnabled = true;
      api.session = meFor(null);
      return HttpResponse.json({
        recovery_codes: ['aaaa-1111-bbbb', 'cccc-2222-dddd', 'eeee-3333-ffff'],
      });
    }),

    http.post('/api/v1/auth/mfa/disable', async ({ request }) => {
      const body = await record(request);
      const factorOk = body?.['code'] === api.totp || body?.['recovery_code'] === api.recoveryCode;
      if (body?.['password'] !== api.validPassword || !factorOk) {
        return HttpResponse.json(errorBody('invalid_password'), { status: 403 });
      }
      api.mfaEnabled = false;
      api.session = meFor(null);
      return HttpResponse.json(ok('full'));
    }),

    http.post('/api/v1/auth/mfa/recovery-codes', async ({ request }) => {
      const body = await record(request);
      if (body?.['password'] !== api.validPassword || body?.['code'] !== api.totp) {
        return HttpResponse.json(errorBody('invalid_mfa_code'), { status: 403 });
      }
      return HttpResponse.json({ recovery_codes: ['new1-1111', 'new2-2222'] });
    }),

    http.get('/api/v1/providers', () => HttpResponse.json(listing([makeProvider()]))),

    // The sections the guards can land on load empty lists: these tests are about the session.
    http.get('/api/v1/collections', () => HttpResponse.json(listing([]))),
    http.get('/api/v1/documents', () =>
      HttpResponse.json({ items: [], total: 0, limit: 25, offset: 0 }),
    ),
    http.get('/api/v1/sessions', () =>
      HttpResponse.json({ items: [], total: 0, limit: 25, offset: 0 }),
    ),
  );

  return api;
}
