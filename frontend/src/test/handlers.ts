import { http, HttpResponse } from 'msw';
import { errorBody, makeStatus } from './fixtures';

/** Baseline: nobody is signed in and the API is ready. Tests add their own handlers. */
export const handlers = [
  http.get('/health/ready', () => HttpResponse.json({ status: 'ready' })),
  http.get('/api/v1/auth/me', () =>
    HttpResponse.json(errorBody('not_authenticated', 'Not authenticated'), { status: 401 }),
  ),
  // The bell polls this on every signed-in screen.
  http.get('/api/v1/notifications', () => HttpResponse.json({ items: [], total: 0, unread: 0 })),
  // The sidebar hexagons read this on every signed-in screen.
  http.get('/api/v1/status', () => HttpResponse.json(makeStatus())),
  http.get('/api/v1/providers', () =>
    HttpResponse.json(errorBody('not_authenticated', 'Not authenticated'), { status: 401 }),
  ),
];
