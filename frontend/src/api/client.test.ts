import { listing } from '../test/listing';
import { http, HttpResponse } from 'msw';
import { describe, expect, it, vi } from 'vitest';
import { errorBody } from '../test/fixtures';
import { server } from '../test/server';
import { api, buildUrl } from './client';
import { ApiError, errorFromBody } from './errors';
import { subscribeApiEvents, type ApiEvent } from './events';

function listen() {
  const events: ApiEvent[] = [];
  const stop = subscribeApiEvents((e) => events.push(e));
  return { events, stop };
}

describe('buildUrl', () => {
  it('prefixes /api/v1, drops empty values and repeats array parameters', () => {
    expect(
      buildUrl('/documents', {
        q: 'a b',
        page: 2,
        none: undefined,
        empty: '',
        t: ['x', 'y'],
        f: false,
      }),
    ).toBe('/api/v1/documents?q=a+b&page=2&t=x&t=y&f=false');
  });
  it('keeps absolute paths as they are', () => {
    expect(buildUrl('/health/ready', undefined, true)).toBe('/health/ready');
  });
});

describe('request', () => {
  it('sends credentials same-origin and no CSRF header on GET', async () => {
    let csrf: string | null = 'unset';
    let credentials: RequestCredentials | undefined;
    server.use(
      http.get('/api/v1/collections', ({ request }) => {
        csrf = request.headers.get('X-MAGI-CSRF');
        credentials = request.credentials;
        return HttpResponse.json(listing([]));
      }),
    );
    await api.get('/collections');
    expect(csrf).toBeNull();
    expect(credentials).toBe('same-origin');
  });

  it.each(['post', 'put', 'patch', 'delete'] as const)(
    'adds X-MAGI-CSRF: 1 on %s',
    async (method) => {
      let csrf: string | null = null;
      let contentType: string | null = null;
      server.use(
        http[method]('/api/v1/things', ({ request }) => {
          csrf = request.headers.get('X-MAGI-CSRF');
          contentType = request.headers.get('Content-Type');
          return new HttpResponse(null, { status: 204 });
        }),
      );
      if (method === 'delete') await api.delete('/things');
      else await api[method]('/things', { a: 1 });
      expect(csrf).toBe('1');
      if (method !== 'delete') expect(contentType).toBe('application/json');
    },
  );

  it('sends multipart uploads without a JSON content type', async () => {
    // jsdom's FormData cannot cross the MSW interceptor, so the call itself is inspected.
    const spy = vi
      .spyOn(globalThis, 'fetch')
      .mockResolvedValue(
        new Response('{}', { status: 201, headers: { 'Content-Type': 'application/json' } }),
      );
    const form = new FormData();
    form.append('file', new File(['x'], 'a.md'));
    await api.upload('/documents/import', form);
    const [url, init] = spy.mock.calls[0]!;
    expect(url).toBe('/api/v1/documents/import');
    expect(init?.body).toBe(form);
    const headers = init?.headers as Record<string, string>;
    expect(headers['X-MAGI-CSRF']).toBe('1');
    expect(headers['Content-Type']).toBeUndefined();
  });

  it('returns undefined for 204', async () => {
    server.use(http.delete('/api/v1/x', () => new HttpResponse(null, { status: 204 })));
    await expect(api.delete('/x')).resolves.toBeUndefined();
  });

  it('maps the {detail:{code,message}} body to an ApiError', async () => {
    server.use(
      http.get('/api/v1/documents/:id', () =>
        HttpResponse.json(errorBody('document_not_found', 'Document not found'), { status: 404 }),
      ),
    );
    const error = await api.get('/documents/1').catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({
      status: 404,
      code: 'document_not_found',
      message: 'Document not found',
    });
  });

  it('maps a 422 to validation_error with field messages', async () => {
    server.use(
      http.post('/api/v1/roles', () =>
        HttpResponse.json(
          {
            detail: [
              { type: 'string_too_short', loc: ['body', 'name'], msg: 'too short' },
              { type: 'value_error', loc: ['body', 'permissions', 0], msg: 'unknown' },
              { type: 'x', loc: ['body', 'name'], msg: 'second message ignored' },
            ],
          },
          { status: 422 },
        ),
      ),
    );
    const error = await api.post('/roles', {}).catch((e: unknown) => e);
    expect(error).toMatchObject({
      status: 422,
      code: 'validation_error',
      fields: { name: 'too short', 'permissions.0': 'unknown' },
    });
  });

  it('maps unexpected bodies and non-JSON failures', async () => {
    const withExtras = errorFromBody(409, {
      detail: {
        code: 'personal_sources_require_acknowledgement',
        message: 'm',
        personal_sources: 2,
      },
    });
    expect(withExtras.details).toEqual({ personal_sources: 2 });
    expect(errorFromBody(409, { detail: { code: 'x', message: 'm' } }).details).toBeUndefined();
    expect(errorFromBody(502, null)).toMatchObject({ status: 502, code: 'http_502' });
    expect(errorFromBody(400, { detail: 'plain' })).toMatchObject({
      code: 'http_400',
      message: 'plain',
    });
    server.use(
      http.get('/api/v1/x', () => new HttpResponse('<html>bad gateway</html>', { status: 502 })),
    );
    await expect(api.get('/x')).rejects.toMatchObject({ status: 502, code: 'http_502' });
  });

  it('maps a network failure to status 0', async () => {
    server.use(http.get('/api/v1/x', () => HttpResponse.error()));
    await expect(api.get('/x')).rejects.toMatchObject({ status: 0, code: 'network_error' });
  });

  it('rejects a 200 with a body that is not JSON', async () => {
    server.use(http.get('/api/v1/x', () => new HttpResponse('nope', { status: 200 })));
    await expect(api.get('/x')).rejects.toMatchObject({ code: 'bad_response' });
  });

  describe('session events', () => {
    it('raises "unauthenticated" on 401 not_authenticated', async () => {
      const { events, stop } = listen();
      server.use(
        http.get('/api/v1/x', () =>
          HttpResponse.json(errorBody('not_authenticated'), { status: 401 }),
        ),
      );
      await expect(api.get('/x')).rejects.toMatchObject({ status: 401 });
      stop();
      expect(events).toEqual([{ type: 'unauthenticated' }]);
    });

    it('does not raise it for a failed login (401 invalid_credentials)', async () => {
      const { events, stop } = listen();
      server.use(
        http.post('/api/v1/auth/login', () =>
          HttpResponse.json(errorBody('invalid_credentials'), { status: 401 }),
        ),
      );
      await expect(api.post('/auth/login', {})).rejects.toMatchObject({
        code: 'invalid_credentials',
      });
      stop();
      expect(events).toEqual([]);
    });

    it.each(['mfa_verification_required', 'password_change_required', 'mfa_enrollment_required'])(
      'raises "restricted" for 403 %s',
      async (code) => {
        const { events, stop } = listen();
        server.use(
          http.get('/api/v1/x', () => HttpResponse.json(errorBody(code), { status: 403 })),
        );
        await expect(api.get('/x')).rejects.toMatchObject({ status: 403, code });
        stop();
        expect(events).toEqual([{ type: 'restricted', code }]);
      },
    );

    it('does not raise events for an ordinary 403 permission_denied', async () => {
      const { events, stop } = listen();
      server.use(
        http.get('/api/v1/x', () =>
          HttpResponse.json(errorBody('permission_denied'), { status: 403 }),
        ),
      );
      await expect(api.get('/x')).rejects.toMatchObject({ code: 'permission_denied' });
      stop();
      expect(events).toEqual([]);
    });

    it('stays silent when asked to', async () => {
      const listener = vi.fn();
      const stop = subscribeApiEvents(listener);
      server.use(
        http.get('/api/v1/x', () =>
          HttpResponse.json(errorBody('not_authenticated'), { status: 401 }),
        ),
      );
      await expect(api.get('/x', undefined, { silent: true })).rejects.toBeInstanceOf(ApiError);
      stop();
      expect(listener).not.toHaveBeenCalled();
    });
  });
});
