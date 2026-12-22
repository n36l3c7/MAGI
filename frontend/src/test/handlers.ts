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
  // No live stream unless a test serves one: the bell falls back to polling.
  http.get('/api/v1/notifications/stream', () =>
    HttpResponse.json(errorBody('not_found'), { status: 404 }),
  ),
  // Read by finished answers that cite documents, and by the Stato page with details.
  http.get('/api/v1/messages/:id/entities', ({ params }) =>
    HttpResponse.json({ message_id: params['id'], items: [] }),
  ),
  http.get('/api/v1/status/history', () => HttpResponse.json({ items: [], total: 0 })),
  // The sidebar hexagons read this on every signed-in screen.
  http.get('/api/v1/status', () => HttpResponse.json(makeStatus())),
  http.get('/api/v1/providers', () =>
    HttpResponse.json(errorBody('not_authenticated', 'Not authenticated'), { status: 401 }),
  ),
];
