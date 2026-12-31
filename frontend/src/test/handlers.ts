import { listing } from './listing';
import { http, HttpResponse } from 'msw';
import { errorBody, makeStatus } from './fixtures';

/** Baseline: nobody is signed in and the API is ready. Tests add their own handlers. */
export const mailSettings = {
  enabled: false,
  host: '',
  port: 587,
  security: 'starttls',
  allow_insecure: false,
  username: null,
  has_password: false,
  from_address: '',
  from_name: 'MAGI',
  timeout_seconds: 15,
  public_url_set: true,
  recovery_available: false,
};

export const handlers = [
  http.get('/health/ready', () => HttpResponse.json({ status: 'ready' })),
  http.get('/api/v1/settings/mail', () => HttpResponse.json(mailSettings)),
  http.get('/api/v1/notifications/preferences/email', () =>
    HttpResponse.json({ mail_enabled: true, kinds: {} }),
  ),
  // Read by the sign-in page.
  http.get('/health', () => HttpResponse.json({ status: 'ok', version: '0.18.0' })),
  http.get('/api/v1/auth/me', () =>
    HttpResponse.json(errorBody('not_authenticated', 'Not authenticated'), { status: 401 }),
  ),
  // Read for anonymous visitors: MAGI already has its first account.
  http.get('/api/v1/auth/bootstrap', () => HttpResponse.json({ needed: false })),
  // The bell polls this on every signed-in screen.
  http.get('/api/v1/notifications', () => HttpResponse.json({ items: [], total: 0, unread: 0 })),
  // No live stream unless a test serves one: the bell falls back to polling.
  http.get('/api/v1/notifications/stream', () =>
    HttpResponse.json(errorBody('not_found'), { status: 404 }),
  ),
  // Read by finished answers that cite documents, and by the Stato page with details.
  http.get('/api/v1/sessions/:sessionId/messages/:id/entities', ({ params }) =>
    HttpResponse.json({ message_id: params['id'], items: [] }),
  ),
  http.get('/api/v1/status/history', () => HttpResponse.json({ items: [], total: 0 })),
  // The sidebar hexagons read this on every signed-in screen.
  http.get('/api/v1/status', () => HttpResponse.json(makeStatus())),
  http.get('/api/v1/providers', () =>
    HttpResponse.json(errorBody('not_authenticated', 'Not authenticated'), { status: 401 }),
  ),
  // The sidebar and the new-session page read these.
  http.get('/api/v1/documents/review-counts', () =>
    HttpResponse.json({ due: 0, overdue: 0, none: 0 }),
  ),
  http.get('/api/v1/session-labels', () => HttpResponse.json(listing([]))),
  // Wave 21: the badges of the sidebar, the verdict stamp and the approvals of a session.
  http.get('/api/v1/tool-calls/pending', () => HttpResponse.json({ items: [] })),
  http.get('/api/v1/sessions/:id/verdict', () =>
    HttpResponse.json({ current: null, history: [], withheld: false }),
  ),
  http.get('/api/v1/sessions/:id/tool-approvals', () => HttpResponse.json(listing([]))),
  http.get('/api/v1/session-templates', () =>
    HttpResponse.json({ items: [], total: 0, limit: 50, offset: 0 }),
  ),
  http.get('/api/v1/share-requests', () =>
    HttpResponse.json({ items: [], total: 0, limit: 25, offset: 0 }),
  ),
];
