import { listing } from '../listing';
import { http, HttpResponse } from 'msw';
import type {
  Attachment,
  ChatSession,
  Collection,
  MemberCandidate,
  Message,
  MessageContext,
  ProviderModel,
  SessionMember,
  SessionSource,
  SessionSummary,
  UsedVersion,
} from '../../api/types';
import { errorBody, makeMe, makeProvider } from '../fixtures';
import { server } from '../server';

export const ME = makeMe().user;
export const OTHER_USER = '99999999-9999-4999-8999-999999999999';
const BASE = '/api/v1';

export function makeSession(overrides: Partial<ChatSession> = {}): ChatSession {
  const owned = overrides.owned ?? true;
  return {
    id: 's1',
    owner_id: ME.id,
    owner_display_name: ME.display_name,
    owner_deleted: false,
    owner_transferred_at: null,
    owned,
    title: 'Analisi del phishing',
    provider: 'claude',
    model: 'claude-test',
    visibility: 'private',
    team_access: overrides.visibility === 'shared' ? 'read' : 'none',
    my_level: owned ? 'owner' : 'read',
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
    author_deleted: false,
    content: 'Question',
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

/** One recorded SSE frame back into its event name and payload. */
function parseFrame(raw: string): [string, Record<string, unknown>] {
  const name = /^event: (.*)$/m.exec(raw)?.[1] ?? 'message';
  const data = /^data: (.*)$/m.exec(raw)?.[1] ?? '{}';
  return [name, JSON.parse(data) as Record<string, unknown>];
}

/** The live-channel events that correspond to a script of the answer stream. */
function answerEvents(
  script: StreamScript,
  messageId: string,
  status: string,
): Array<[string, Record<string, unknown>]> {
  const events: Array<[string, Record<string, unknown>]> = [];
  for (const raw of script.frames) {
    const [name, data] = parseFrame(raw);
    if (name === 'phase') events.push(['answer.phase', { message_id: messageId, ...data }]);
    else if (name === 'delta') events.push(['answer.delta', { message_id: messageId, ...data }]);
    else if (name === 'reset') events.push(['answer.reset', { message_id: messageId }]);
    else if (name === 'done') events.push(['answer.done', { message_id: messageId, status }]);
    else if (name === 'error')
      events.push(['answer.error', { message_id: messageId, code: data['code'] }]);
  }
  return events;
}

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
    attachments: [],
    summaries: {},
    versions: {},
    stream: null,
    calls: [],
    members: {},
    candidates: [],
    eventsInitial: {},
    eventsDenied: {},
    pending: {},
    emit: (sessionId, event, data) => {
      const bytes = encoder.encode(frame(event, data));
      for (const controller of connections.get(sessionId) ?? []) controller.enqueue(bytes);
    },
    endEvents: (sessionId) => {
      for (const controller of connections.get(sessionId) ?? []) {
        try {
          controller.close();
        } catch {
          /* already closed */
        }
      }
      connections.delete(sessionId);
    },
    eventConnections: (sessionId) => connections.get(sessionId)?.size ?? 0,
    ...initial,
  };
  const encoder = new TextEncoder();
  const connections = new Map<string, Set<ReadableStreamDefaultController<Uint8Array>>>();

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
      const q = (url.searchParams.get('q') ?? '').toLowerCase();
      const pinned = url.searchParams.get('pinned');
      const label = url.searchParams.get('label');
      const items = backend.sessions.filter(
        (s) =>
          (pinned === null || Boolean(s.pinned) === (pinned === 'true')) &&
          (label === null || (s.labels ?? []).some((l) => l.id === label)) &&
          (scope === 'all' || (scope === 'mine' ? s.owned : !s.owned)) &&
          (archived || !s.archived_at) &&
          s.title.toLowerCase().includes(q),
      );
      return HttpResponse.json({ items, total: items.length, limit: 20, offset: 0 });
    }),
    http.post(`${BASE}/sessions`, async ({ request }) => {
      const body = (await record(request)) as { title: string; provider: string; model: string };
      const created = makeSession({ id: `s${backend.sessions.length + 1}`, ...body });
      backend.sessions.push(created);
      return HttpResponse.json(created, { status: 201 });
    }),
    http.get(`${BASE}/session-labels`, () => HttpResponse.json(listing([]))),
    http.get(`${BASE}/sessions/:id/nik-activity`, () =>
      HttpResponse.json({ items: [], total: 0, limit: 200, offset: 0 }),
    ),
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
      if (body.team_access !== undefined) {
        session.visibility = body.team_access === 'none' ? 'private' : 'shared';
      }
      if (archived !== undefined) session.archived_at = archived ? '2026-12-21T00:00:00Z' : null;
      return HttpResponse.json(session);
    }),
    http.delete(`${BASE}/sessions/:id`, async ({ params, request }) => {
      await record(request);
      backend.sessions = backend.sessions.filter((s) => s.id !== params['id']);
      return new HttpResponse(null, { status: 204 });
    }),
    http.get(`${BASE}/sessions/:id/attachments`, () =>
      HttpResponse.json(listing(backend.attachments)),
    ),
    http.get(`${BASE}/sessions/:id/export/meta`, () =>
      HttpResponse.json({ tlp: null, withheld: false }),
    ),
    http.get(`${BASE}/sessions/:id/summary`, ({ params }) =>
      HttpResponse.json({ summary: backend.summaries[String(params['id'])] ?? null }),
    ),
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
      const question = makeMessage({
        id: `u${list.length + 1}`,
        seq: list.length + 1,
        content: body.content,
        author_id: ME.id,
        author_display_name: ME.display_name,
      });
      list.push(question);
      const answer = makeMessage({
        id: `m${list.length + 1}`,
        seq: list.length + 1,
        role: 'assistant',
        content: '',
        ...script.saved,
      });
      list.push(answer);
      // The same turn on the live channel, as the server fans it out to every participant.
      const ender = new AbortController();
      backend.pending[id] = { messageId: answer.id, end: () => ender.abort() };
      const status = script.saved?.status ?? 'complete';
      queueMicrotask(() => {
        backend.emit(id, 'message', { message: question });
        backend.emit(id, 'answer.started', { message_id: answer.id, asker_id: ME.id });
        for (const [name, data] of answerEvents(script, answer.id, status)) {
          backend.emit(id, name, data);
        }
      });
      return new HttpResponse(sseBody(script, AbortSignal.any([request.signal, ender.signal])), {
        headers: { 'Content-Type': 'text/event-stream' },
      });
    }),
    http.post(`${BASE}/sessions/:id/messages/:message/stop`, async ({ params, request }) => {
      await record(request);
      const id = String(params['id']);
      const pending = backend.pending[id];
      if (!pending || pending.messageId !== params['message']) {
        return HttpResponse.json(errorBody('not_streaming'), { status: 409 });
      }
      delete backend.pending[id];
      backend.emit(id, 'answer.done', { message_id: pending.messageId, status: 'cancelled' });
      pending.end();
      return new HttpResponse(null, { status: 204 });
    }),
    http.get(`${BASE}/sessions/:id/events`, ({ params, request }) => {
      const id = String(params['id']);
      const denied = backend.eventsDenied[id];
      if (denied) return HttpResponse.json(errorBody('session_not_found'), { status: denied });
      const session = find(id);
      const initial = backend.eventsInitial[id] ?? [
        frame('presence', {
          participants: session
            ? [{ user_id: ME.id, display_name: ME.display_name, level: session.my_level }]
            : [],
        }),
        frame('floor', { holder_id: null, holder_display_name: null, expires_at: null }),
      ];
      let self: ReadableStreamDefaultController<Uint8Array> | null = null;
      const leave = () => {
        if (self) connections.get(id)?.delete(self);
      };
      const stream = new ReadableStream<Uint8Array>({
        start(controller) {
          self = controller;
          if (!connections.has(id)) connections.set(id, new Set());
          connections.get(id)?.add(controller);
          for (const piece of initial) controller.enqueue(encoder.encode(piece));
        },
        cancel: leave,
      });
      request.signal.addEventListener('abort', leave);
      return new HttpResponse(stream, { headers: { 'Content-Type': 'text/event-stream' } });
    }),
    http.put(`${BASE}/sessions/:id/draft`, async ({ request }) => {
      await record(request);
      return new HttpResponse(null, { status: 204 });
    }),
    http.delete(`${BASE}/sessions/:id/draft`, async ({ request }) => {
      await record(request);
      return new HttpResponse(null, { status: 204 });
    }),
    http.post(`${BASE}/sessions/:id/floor/take`, async ({ request }) => {
      await record(request);
      return new HttpResponse(null, { status: 204 });
    }),
    http.get(`${BASE}/sessions/:id/members`, ({ params }) =>
      HttpResponse.json(listing(backend.members[String(params['id'])] ?? [])),
    ),
    http.put(`${BASE}/sessions/:id/members/:user`, async ({ params, request }) => {
      const body = (await record(request)) as { level: SessionMember['level'] };
      const id = String(params['id']);
      const list = (backend.members[id] ??= []);
      const existing = list.find((m) => m.user_id === params['user']);
      const name =
        existing?.display_name ??
        backend.candidates.find((c) => c.id === params['user'])?.display_name ??
        'Unknown';
      const member: SessionMember = {
        user_id: String(params['user']),
        display_name: name,
        deleted: false,
        level: body.level,
        added_at: '2026-12-21T09:00:00Z',
      };
      backend.members[id] = [...list.filter((m) => m.user_id !== member.user_id), member];
      const session = find(id);
      if (session) session.visibility = 'shared';
      return HttpResponse.json(member);
    }),
    http.delete(`${BASE}/sessions/:id/members/:user`, async ({ params, request }) => {
      await record(request);
      const id = String(params['id']);
      backend.members[id] = (backend.members[id] ?? []).filter((m) => m.user_id !== params['user']);
      return new HttpResponse(null, { status: 204 });
    }),
    http.get(`${BASE}/sessions/:id/member-candidates`, ({ request }) => {
      const q = (new URL(request.url).searchParams.get('q') ?? '').toLowerCase();
      const items = backend.candidates.filter((c) => c.display_name.toLowerCase().includes(q));
      return HttpResponse.json({ items, total: items.length, limit: 10, offset: 0 });
    }),
    http.get(`${BASE}/sessions/:id/sources`, ({ params }) =>
      HttpResponse.json(listing(backend.sources[String(params['id'])] ?? [])),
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
    http.get(`${BASE}/sessions/:sessionId/messages/:id/context`, ({ params }) => {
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
    http.get(`${BASE}/providers`, () => HttpResponse.json(listing(backend.providers))),
    http.get(`${BASE}/providers/:id/models`, ({ params }) =>
      HttpResponse.json(listing(backend.models[String(params['id'])] ?? [])),
    ),
    http.get(`${BASE}/collections`, () => HttpResponse.json(listing(backend.collections))),
    http.get(`${BASE}/collections/:id/folders`, ({ params }) =>
      HttpResponse.json({
        collection_id: params['id'],
        max_depth: 8,
        root_document_count: 0,
        items: [],
      }),
    ),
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
  summaries: Record<string, SessionSummary>;
  /** The caller's files not sent yet. */
  attachments: Attachment[];
  contexts: Record<string, MessageContext>;
  versions: Record<string, UsedVersion>;
  stream: StreamScript | null;
  calls: Call[];
  /** Named participants of each session. */
  members: Record<string, SessionMember[]>;
  /** People the owner may invite. */
  candidates: MemberCandidate[];
  /** SSE frames sent first on each connection to `/events` (default: presence and a free floor). */
  eventsInitial: Record<string, string[]>;
  /** Makes `/events` answer with this status (403 or 404) for a session. */
  eventsDenied: Record<string, number>;
  /** The answer that a POST started and that is still running, by session. */
  pending: Record<string, { messageId: string; end: () => void }>;
  /** Sends an event to everyone connected to the session's `/events`. */
  emit: (sessionId: string, event: string, data: unknown) => void;
  /** Closes the connections of a session, as a dropped network would. */
  endEvents: (sessionId: string) => void;
  eventConnections: (sessionId: string) => number;
}
