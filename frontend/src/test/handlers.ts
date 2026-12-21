import { http, HttpResponse } from 'msw';
import { errorBody } from './fixtures';

/** Baseline: nobody is signed in and the API is ready. Tests add their own handlers. */
export const handlers = [
  http.get('/health/ready', () => HttpResponse.json({ status: 'ready' })),
  http.get('/api/v1/auth/me', () =>
    HttpResponse.json(errorBody('not_authenticated', 'Not authenticated'), { status: 401 }),
  ),
  http.get('/api/v1/providers', () =>
    HttpResponse.json(errorBody('not_authenticated', 'Not authenticated'), { status: 401 }),
  ),
];
