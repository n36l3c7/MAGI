import { http, HttpResponse } from 'msw';
import { vi } from 'vitest';
import type { NotificationItem, NotificationPreferences } from '../api/notifications';
import { NOTIFICATION_KINDS } from '../api/notifications';
import type { SessionSearchItem } from '../api/types';
import { errorBody } from './fixtures';
import { server } from './server';

const BASE = '/api/v1';

/** Stands in for the browser's download: records the name and the blob of each saved file. */
export function stubDownloads() {
  const saved: Array<{ name: string; href: string; text: Promise<string> }> = [];
  const blobs = new Map<string, Blob>();
  let counter = 0;
  URL.createObjectURL = vi.fn((blob: Blob) => {
    const url = `blob:test/${++counter}`;
    blobs.set(url, blob);
    return url;
  });
  URL.revokeObjectURL = vi.fn();
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
    this: HTMLAnchorElement,
  ) {
    saved.push({
      name: this.download,
      href: this.href,
      text: blobs.get(this.href)?.text() ?? Promise.resolve(''),
    });
  });
  return saved;
}

export interface ExportCall {
  path: string;
  query: Record<string, string>;
}

interface ExportOptions {
  disposition?: string | null;
  status?: number;
  body?: string;
}

/** `GET /sessions/{id}/export` and `GET /documents/{id}/export`: records the calls. */
export function mockExportEndpoints(options: ExportOptions = {}) {
  const calls: ExportCall[] = [];
  const answer = (request: Request) => {
    const url = new URL(request.url);
    calls.push({
      path: url.pathname.replace(BASE, ''),
      query: Object.fromEntries(url.searchParams),
    });
    if (options.status && options.status >= 400) {
      return HttpResponse.json(errorBody('session_not_found'), { status: options.status });
    }
    const headers: Record<string, string> = { 'Content-Type': 'text/markdown; charset=utf-8' };
    if (options.disposition !== null) {
      headers['Content-Disposition'] =
        options.disposition ?? 'attachment; filename="esportazione-server.md"';
    }
    return new HttpResponse(options.body ?? '# Esportazione\n', { headers });
  };
  server.use(
    http.get(`${BASE}/sessions/:id/export`, ({ request }) => answer(request)),
    http.get(`${BASE}/documents/:id/export`, ({ request }) => answer(request)),
  );
  return calls;
}

export function makeNotification(overrides: Partial<NotificationItem> = {}): NotificationItem {
  return {
    id: 'n1',
    kind: 'document.changed',
    created_at: new Date(Date.now() - 5 * 60_000).toISOString(),
    read_at: null,
    params: { document_title: 'Runbook ransomware' },
    link: { type: 'document', id: 'd1' },
    ...overrides,
  };
}

export interface NotificationsState {
  items: NotificationItem[];
  preferences: Partial<NotificationPreferences>;
  calls: Array<{ method: string; path: string; query: Record<string, string>; body: unknown }>;
}

/** An in-memory `/notifications`: list with `unread`, read, read-all, delete, preferences. */
export function mockNotifications(items: NotificationItem[] = []): NotificationsState {
  const state: NotificationsState = { items, preferences: {}, calls: [] };
  const record = async (request: Request) => {
    const url = new URL(request.url);
    let body: unknown = null;
    try {
      body = await request.clone().json();
    } catch {
      /* no body */
    }
    state.calls.push({
      method: request.method,
      path: url.pathname.replace(BASE, ''),
      query: Object.fromEntries(url.searchParams),
      body,
    });
    return { url, body };
  };
  const unread = () => state.items.filter((n) => n.read_at === null).length;
  server.use(
    http.get(`${BASE}/notifications/preferences`, async ({ request }) => {
      await record(request);
      return HttpResponse.json(state.preferences);
    }),
    http.patch(`${BASE}/notifications/preferences`, async ({ request }) => {
      const { body } = await record(request);
      state.preferences = body as Partial<NotificationPreferences>;
      return HttpResponse.json(state.preferences);
    }),
    http.get(`${BASE}/notifications`, async ({ request }) => {
      const { url } = await record(request);
      const onlyUnread = url.searchParams.get('unread') === 'true';
      const limit = Number(url.searchParams.get('limit') ?? 20);
      const offset = Number(url.searchParams.get('offset') ?? 0);
      const rows = state.items.filter((n) => !onlyUnread || n.read_at === null);
      return HttpResponse.json({
        items: rows.slice(offset, offset + limit),
        total: rows.length,
        unread: unread(),
      });
    }),
    http.post(`${BASE}/notifications/read-all`, async ({ request }) => {
      await record(request);
      for (const n of state.items) n.read_at ??= new Date().toISOString();
      return new HttpResponse(null, { status: 204 });
    }),
    http.post(`${BASE}/notifications/:id/read`, async ({ request, params }) => {
      await record(request);
      const item = state.items.find((n) => n.id === params['id']);
      if (item) item.read_at ??= new Date().toISOString();
      return new HttpResponse(null, { status: 204 });
    }),
    http.delete(`${BASE}/notifications/:id`, async ({ request, params }) => {
      await record(request);
      state.items = state.items.filter((n) => n.id !== params['id']);
      return new HttpResponse(null, { status: 204 });
    }),
  );
  return state;
}

export const allKindsOn = (): NotificationPreferences =>
  Object.fromEntries(NOTIFICATION_KINDS.map((kind) => [kind, true])) as NotificationPreferences;

export function makeHit(overrides: Partial<SessionSearchItem> = {}): SessionSearchItem {
  return {
    session_id: 's1',
    title: 'Analisi del phishing',
    message_id: 'm2',
    role: 'assistant',
    created_at: '2026-12-20T11:00:00Z',
    snippet: 'Il \u0001phishing\u0002 usa un dominio simile.',
    rank: 0.9,
    ...overrides,
  };
}

export interface SearchCall {
  query: Record<string, string>;
}

/** `GET /sessions/search`: answers from `hits`, pages by `limit` and `offset`. */
export function mockSessionSearch(
  hits: SessionSearchItem[],
  options: { total?: number; fail?: boolean } = {},
) {
  const calls: SearchCall[] = [];
  server.use(
    http.get(`${BASE}/sessions/search`, ({ request }) => {
      const url = new URL(request.url);
      calls.push({ query: Object.fromEntries(url.searchParams) });
      if (options.fail) return HttpResponse.json(errorBody('internal'), { status: 500 });
      const limit = Number(url.searchParams.get('limit') ?? 20);
      const offset = Number(url.searchParams.get('offset') ?? 0);
      return HttpResponse.json({
        items: hits.slice(offset, offset + limit),
        total: options.total ?? hits.length,
      });
    }),
  );
  return calls;
}
