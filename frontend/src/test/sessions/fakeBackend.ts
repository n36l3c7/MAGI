import { http, HttpResponse } from 'msw';
import type {
  ChatSession,
  Collection,
  Message,
  MessageContext,
  ProviderModel,
  SessionSource,
  UsedVersion,
} from '../../api/types';
import { errorBody, makeMe, makeProvider } from '../fixtures';
import { server } from '../server';

export const ME = makeMe().user;
export const OTHER_USER = '99999999-9999-4999-8999-999999999999';
const BASE = '/api/v1';

export function makeSession(overrides: Partial<ChatSession> = {}): ChatSession {
  return {
    id: 's1',
    owner_id: ME.id,
    owner_display_name: ME.display_name,
    owned: true,
    title: 'Analisi del phishing',
    provider: 'claude',
    model: 'claude-test',
    visibility: 'private',
    created_at: '2026-12-20T10:00:00Z',
    updated_at: '2026-12-20T11:00:00Z',
    archived_at: null,
    ...overrides,
  };
}

export function makeMessage(overrides: Partial<Message> = {}): Message {
  return {
    id: 'm1',
    seq: 1,
    role: 'user',
    content: 'Domanda',
    status: 'complete',
    provider: null,
    model: null,
    input_tokens: null,
    output_tokens: null,
    stop_reason: null,
    error_kind: null,
    created_at: '2026-12-20T10:00:00Z',
    completed_at: '2026-12-20T10:00:01Z',
    citations: [],
    ...overrides,
  };
}

export function makeSource(overrides: Partial<SessionSource> = {}): SessionSource {
  return {
    document_id: 'd1',
    title: 'Runbook ransomware',
    deleted: false,
    times_retrieved: 3,
    times_cited: 1,
    state: null,
    last_used_at: '2026-12-20T11:00:00Z',
    ...overrides,
  };
}

export function makeCollection(overrides: Partial<Collection> = {}): Collection {
  return {
    id: 'c1',
    name: 'Procedure',
    description: '',
    allowed_providers: ['claude', 'local'],
    document_count: 4,
    archived_at: null,
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
    ...overrides,
  };
}

export function makeContext(overrides: Partial<MessageContext> = {}): MessageContext {
  return {
    message_id: 'm2',
    question_message_id: 'm1',
    provider: 'claude',
    model: 'claude-test',
    prompt_version: '1',
    budget_tokens: 8000,
    composition: {
      instructions: 120,
      pinned: 300,
      retrieved: 900,
      history: 200,
      question: 30,
      total: 1550,
    },
    at_field_excluded: [],
    search_query: 'phishing',
    created_at: '2026-12-20T11:00:00Z',
    items: [
      {
        ordinal: 1,
        label: 'S1',
        origin: 'retrieved',
        document_id: 'd1',
        version: 2,
        title: 'Runbook ransomware',
        heading_path: 'Contenimento > Isolamento',
        content: 'Isolare l’host dalla rete.',
        token_count: 450,
        reasons: ['exact', 'semantic'],
        scores: { exact: 0.91, semantic: 0.5 },
        cited: true,
      },
      {
        ordinal: 2,
        label: 'S2',
        origin: 'retrieved',
        document_id: 'd2',
        version: 1,
        title: 'Guida VPN',
        heading_path: '',
        content: 'Configurare la VPN.',
        token_count: 450,
        reasons: ['semantic'],
        scores: { semantic: 0.42 },
        cited: false,
      },
    ],
    system_prompt: null,
    user_turn: null,
    ...overrides,
  };
}

export interface StreamScript {
  /** Raw SSE frames, in order. */
  frames: string[];
  /** Size of the pieces the body is cut into (awkward on purpose). Default 7. */
  chunk?: number;
  /** Keep the stream open after the frames (for abort tests). */
  hang?: boolean;
  /** What the server saves as the assistant message. */
  saved?: Partial<Message>;
}

export const frame = (event: string, data: unknown) =>
  `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;

function sseBody(script: StreamScript, signal: AbortSignal): ReadableStream<Uint8Array> {
  const bytes = new TextEncoder().encode(script.frames.join(''));
  const size = script.chunk ?? 7;
  let position = 0;
  return new ReadableStream<Uint8Array>({
    pull(controller) {
      if (position < bytes.length) {
        controller.enqueue(bytes.slice(position, position + size));
        position += size;
        return;
      }
      if (script.hang) {
        return new Promise<void>((resolve) => {
          signal.addEventListener('abort', () => {
            try {
              controller.close();
            } catch {
              /* already closed */
            }
            resolve();
          });
        });
      }
      controller.close();
    },
  });
}

export interface Call {
  method: string;
  path: string;
  body: unknown;
  search: string;
}

/** An in-memory stand-in for the sessions API. State is plain data the test can edit. */
export function mockSessionsBackend(initial: Partial<Backend> = {}) {
  const backend: Backend = {
    sessions: [makeSession()],
    messages: {},
    sources: {},
    collections: [makeCollection()],
    sessionCollections: {},
    providers: [makeProvider({ id: 'claude', display_name: 'Claude' })],
    models: {
      claude: [{ id: 'claude-test', display_name: 'Claude Test', context_window: 200000 }],
    },
    contexts: {},
    versions: {},
    stream: null,
    calls: [],
    ...initial,
  };

  const record = async (request: Request) => {
    let body: unknown = null;
    try {
      body = await request.clone().json();
    } catch {
      /* no body */
    }
    const url = new URL(request.url);
    backend.calls.push({
      method: request.method,
      path: url.pathname.replace(BASE, ''),
      body,
      search: url.search,
    });
    return body as Record<string, unknown> | null;
  };
  const find = (id: unknown) => backend.sessions.find((s) => s.id === id);
  const notFound = () => HttpResponse.json(errorBody('session_not_found'), { status: 404 });

  server.use(
    http.get(`${BASE}/sessions`, async ({ request }) => {
      await record(request);
      const url = new URL(request.url);
      const scope = url.searchParams.get('scope') ?? 'all';
      const archived = url.searchParams.get('include_archived') === 'true';
      const items = backend.sessions.filter(
        (s) =>
          (scope === 'all' || (scope === 'mine' ? s.owned : s.visibility === 'shared')) &&
          (archived || !s.archived_at),
      );
      return HttpResponse.json({ items, total: items.length, limit: 20, offset: 0 });
    }),
    http.post(`${BASE}/sessions`, async ({ request }) => {
      const body = (await record(request)) as { title: string; provider: string; model: string };
      const created = makeSession({ id: `s${backend.sessions.length + 1}`, ...body });
      backend.sessions.push(created);
      return HttpResponse.json(created, { status: 201 });
    }),
    http.get(`${BASE}/sessions/:id`, ({ params }) => {
      const session = find(params['id']);
      return session ? HttpResponse.json(session) : notFound();
    }),
    http.patch(`${BASE}/sessions/:id`, async ({ params, request }) => {
      const body = (await record(request)) as Partial<ChatSession> & { archived?: boolean };
      const session = find(params['id']);
      if (!session) return notFound();
      const { archived, ...rest } = body;
      Object.assign(session, rest);
      if (archived !== undefined) session.archived_at = archived ? '2026-12-21T00:00:00Z' : null;
      return HttpResponse.json(session);
    }),
    http.delete(`${BASE}/sessions/:id`, async ({ params, request }) => {
      await record(request);
      backend.sessions = backend.sessions.filter((s) => s.id !== params['id']);
      return new HttpResponse(null, { status: 204 });
    }),
    http.get(`${BASE}/sessions/:id/messages`, ({ params }) => {
      const items = backend.messages[String(params['id'])] ?? [];
      return HttpResponse.json({ items, total: items.length, limit: 200, offset: 0 });
    }),
    http.post(`${BASE}/sessions/:id/messages`, async ({ params, request }) => {
      const body = (await record(request)) as { content: string };
      const script = backend.stream;
      if (!script) return HttpResponse.json(errorBody('internal'), { status: 500 });
      const id = String(params['id']);
      const list = (backend.messages[id] ??= []);
      list.push(
        makeMessage({ id: `u${list.length + 1}`, seq: list.length + 1, content: body.content }),
      );
      list.push(
        makeMessage({
          id: `m${list.length + 1}`,
          seq: list.length + 1,
          role: 'assistant',
          content: '',
          ...script.saved,
        }),
      );
      return new HttpResponse(sseBody(script, request.signal), {
        headers: { 'Content-Type': 'text/event-stream' },
      });
    }),
    http.get(`${BASE}/sessions/:id/sources`, ({ params }) =>
      HttpResponse.json(backend.sources[String(params['id'])] ?? []),
    ),
    http.put(`${BASE}/sessions/:id/sources/:doc`, async ({ params, request }) => {
      const body = (await record(request)) as { state: 'pinned' | 'excluded' | 'none' };
      const source = (backend.sources[String(params['id'])] ?? []).find(
        (s) => s.document_id === params['doc'],
      );
      if (source) source.state = body.state === 'none' ? null : body.state;
      return HttpResponse.json({ document_id: params['doc'], state: source?.state ?? null });
    }),
    http.get(`${BASE}/sessions/:id/collections`, ({ params }) =>
      HttpResponse.json({ collection_ids: backend.sessionCollections[String(params['id'])] ?? [] }),
    ),
    http.put(`${BASE}/sessions/:id/collections`, async ({ params, request }) => {
      const body = (await record(request)) as { collection_ids: string[] };
      backend.sessionCollections[String(params['id'])] = body.collection_ids;
      return HttpResponse.json(body);
    }),
    http.get(`${BASE}/messages/:id/context`, ({ params }) => {
      const context = backend.contexts[String(params['id'])];
      return context
        ? HttpResponse.json(context)
        : HttpResponse.json(errorBody('context_not_found'), { status: 404 });
    }),
    http.get(`${BASE}/sessions/:id/sources/:doc/versions/:n`, ({ params }) => {
      const found = backend.versions[`${String(params['doc'])}@${String(params['n'])}`];
      return found
        ? HttpResponse.json(found)
        : HttpResponse.json(errorBody('version_not_found'), { status: 404 });
    }),
    http.post(`${BASE}/sessions/:id/save-as-document`, async ({ request }) => {
      const body = (await record(request)) as { title: string; collection_id: string };
      return HttpResponse.json(
        { id: 'new-doc', title: body.title, collection_id: body.collection_id },
        { status: 201 },
      );
    }),
    http.get(`${BASE}/providers`, () => HttpResponse.json(backend.providers)),
    http.get(`${BASE}/providers/:id/models`, ({ params }) =>
      HttpResponse.json(backend.models[String(params['id'])] ?? []),
    ),
    http.get(`${BASE}/collections`, () => HttpResponse.json(backend.collections)),
  );
  return backend;
}

export interface Backend {
  sessions: ChatSession[];
  messages: Record<string, Message[]>;
  sources: Record<string, SessionSource[]>;
  collections: Collection[];
  sessionCollections: Record<string, string[]>;
  providers: ReturnType<typeof makeProvider>[];
  models: Record<string, ProviderModel[]>;
  contexts: Record<string, MessageContext>;
  versions: Record<string, UsedVersion>;
  stream: StreamScript | null;
  calls: Call[];
}
