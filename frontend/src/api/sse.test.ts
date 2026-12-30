import { http, HttpResponse } from 'msw';
import { describe, expect, it, vi } from 'vitest';
import { server } from '../test/server';
import { errorBody } from '../test/fixtures';
import { ApiError } from './errors';
import { createSseParser, streamMessage, type SseEvent } from './sse';
import type { DoneEvent, PhaseEvent, StreamError } from './types';

function parse(chunks: string[]): { events: SseEvent[]; comments: string[] } {
  const events: SseEvent[] = [];
  const comments: string[] = [];
  const parser = createSseParser(
    (e) => events.push(e),
    (c) => comments.push(c),
  );
  chunks.forEach((chunk) => parser.push(chunk));
  parser.end();
  return { events, comments };
}

describe('createSseParser', () => {
  it('parses a simple event', () => {
    expect(parse(['event: delta\ndata: {"text":"a"}\n\n']).events).toEqual([
      { event: 'delta', data: '{"text":"a"}' },
    ]);
  });

  it('defaults the event name to "message"', () => {
    expect(parse(['data: hi\n\n']).events).toEqual([{ event: 'message', data: 'hi' }]);
  });

  it('joins multi-line data with newlines', () => {
    expect(parse(['data: one\ndata: two\ndata:\ndata: four\n\n']).events[0]?.data).toBe(
      'one\ntwo\n\nfour',
    );
  });

  it('handles CRLF and bare CR line endings', () => {
    expect(parse(['event: a\r\ndata: 1\r\n\r\n']).events).toEqual([{ event: 'a', data: '1' }]);
    expect(parse(['event: a\rdata: 1\r\r']).events).toEqual([{ event: 'a', data: '1' }]);
  });

  it('handles a CRLF pair split between two chunks', () => {
    expect(parse(['event: a\r', '\ndata: 1\r', '\n\r', '\n']).events).toEqual([
      { event: 'a', data: '1' },
    ]);
  });

  it('does not treat an LF after an empty chunk as a second line break', () => {
    expect(parse(['data: 1\r', '', '\n\r\n']).events).toEqual([{ event: 'message', data: '1' }]);
  });

  it('reports comments (heartbeats) without dispatching events', () => {
    const { events, comments } = parse([': keep-alive\n\n', ':\n\n', 'data: x\n\n']);
    expect(comments).toEqual(['keep-alive', '']);
    expect(events).toEqual([{ event: 'message', data: 'x' }]);
  });

  it('does not dispatch a frame that has an event name but no data', () => {
    expect(parse(['event: ping\n\ndata: x\n\n']).events).toEqual([{ event: 'message', data: 'x' }]);
  });

  it('resets the event name between frames', () => {
    const { events } = parse(['event: a\ndata: 1\n\ndata: 2\n\n']);
    expect(events.map((e) => e.event)).toEqual(['a', 'message']);
  });

  it('strips exactly one leading space of a value', () => {
    expect(parse(['data:  two\n\n', 'data:none\n\n']).events.map((e) => e.data)).toEqual([
      ' two',
      'none',
    ]);
  });

  it('treats a field without a colon as an empty value', () => {
    expect(parse(['data\n\n']).events).toEqual([{ event: 'message', data: '' }]);
  });

  it('ignores unknown fields and retry', () => {
    expect(parse(['retry: 1000\nfoo: bar\ndata: x\n\n']).events).toEqual([
      { event: 'message', data: 'x' },
    ]);
  });

  it('keeps the last event id', () => {
    expect(parse(['id: 7\ndata: x\n\n']).events[0]?.id).toBe('7');
  });

  it('strips a leading BOM', () => {
    expect(parse(['\uFEFFdata: x\n\n']).events).toEqual([{ event: 'message', data: 'x' }]);
  });

  it('discards an unterminated trailing event', () => {
    expect(parse(['data: done\n\ndata: partial']).events).toHaveLength(1);
  });

  it('gives the same events for every possible split into two chunks', () => {
    const stream =
      ': hb\r\nevent: phase\r\ndata: {"phase":"melchior"}\r\n\r\nevent: delta\ndata: {"text":"é\\n"}\n\nevent: done\rdata: {}\r\r';
    const whole = parse([stream]).events;
    expect(whole).toHaveLength(3);
    for (let i = 1; i < stream.length; i++) {
      expect(parse([stream.slice(0, i), stream.slice(i)]).events).toEqual(whole);
    }
  });

  it('gives the same events when fed one character at a time', () => {
    const stream = 'event: a\r\ndata: 1\r\ndata: 2\r\n\r\n: c\n\nevent: b\ndata: x\n\n';
    const whole = parse([stream]).events;
    expect(parse(stream.split('')).events).toEqual(whole);
  });
});

function sseResponse(body: string | ReadableStream<Uint8Array>, init: ResponseInit = {}) {
  return new HttpResponse(body, {
    status: 200,
    headers: { 'Content-Type': 'text/event-stream' },
    ...init,
  });
}

function collect() {
  const calls = {
    phases: [] as PhaseEvent[],
    deltas: [] as string[],
    resets: 0,
    done: [] as DoneEvent[],
    errors: [] as StreamError[],
  };
  return {
    calls,
    callbacks: {
      onPhase: (e: PhaseEvent) => calls.phases.push(e),
      onDelta: (t: string) => calls.deltas.push(t),
      onReset: () => {
        calls.resets += 1;
        calls.deltas.length = 0;
      },
      onDone: (e: DoneEvent) => calls.done.push(e),
      onError: (e: StreamError) => calls.errors.push(e),
    },
  };
}

const DONE = {
  message_id: 'm1',
  stop_reason: 'end_turn',
  usage: { input_tokens: 10, output_tokens: 5 },
  citations: [],
  context: { total_tokens: 10, items: 0, cited: 0 },
};

describe('streamMessage', () => {
  it('posts the message with the CSRF header and dispatches phases, deltas and done', async () => {
    let seen: { csrf: string | null; body: unknown; credentials: RequestCredentials } | null = null;
    server.use(
      http.post('/api/v1/sessions/:id/messages', async ({ request, params }) => {
        seen = {
          csrf: request.headers.get('X-MAGI-CSRF'),
          body: await request.json(),
          credentials: request.credentials,
        };
        expect(params['id']).toBe('s1');
        return sseResponse(
          [
            ': keep-alive\n\n',
            'event: phase\ndata: {"phase":"melchior","warnings":[],"personal_sources_disabled":false}\n\n',
            'event: phase\ndata: {"phase":"at_field","excluded":[{"id":"c1","name":"HR"}]}\n\n',
            'event: phase\ndata: {"phase":"balthasar"}\n\n',
            'event: delta\ndata: {"text":"Ciao "}\n\n',
            'event: delta\ndata: {"text":"mondo"}\n\n',
            `event: done\ndata: ${JSON.stringify(DONE)}\n\n`,
          ].join(''),
        );
      }),
    );
    const { calls, callbacks } = collect();
    await streamMessage('s1', 'Question', callbacks);
    expect(seen).toMatchObject({
      csrf: '1',
      body: { content: 'Question' },
      credentials: 'same-origin',
    });
    expect(calls.phases.map((p) => p.phase)).toEqual(['melchior', 'at_field', 'balthasar']);
    expect(calls.deltas.join('')).toBe('Ciao mondo');
    expect(calls.done).toEqual([DONE]);
    expect(calls.errors).toEqual([]);
  });

  it('reassembles events split across arbitrary network chunks (and UTF-8 sequences)', async () => {
    const text = `event: delta\r\ndata: {"text":"città ✓"}\r\n\r\nevent: done\r\ndata: ${JSON.stringify(DONE)}\r\n\r\n`;
    const bytes = new TextEncoder().encode(text);
    server.use(
      http.post('/api/v1/sessions/:id/messages', () => {
        const stream = new ReadableStream<Uint8Array>({
          start(controller) {
            // 3-byte slices cut multi-byte characters and the CRLF pairs apart.
            for (let i = 0; i < bytes.length; i += 3) controller.enqueue(bytes.slice(i, i + 3));
            controller.close();
          },
        });
        return sseResponse(stream);
      }),
    );
    const { calls, callbacks } = collect();
    await streamMessage('s1', 'x', callbacks);
    expect(calls.deltas).toEqual(['città ✓']);
    expect(calls.done).toHaveLength(1);
  });

  it('discards the text streamed so far on a reset event, whatever the chunk boundaries', async () => {
    const stream =
      'event: delta\ndata: {"text":"thinking "}\n\nevent: delta\ndata: {"text":"hard"}\n\n' +
      'event: reset\ndata: {}\n\nevent: delta\ndata: {"text":"Answer"}\n\n' +
      `event: done\ndata: ${JSON.stringify(DONE)}\n\n`;
    for (const cut of [1, 30, 77, 100, stream.indexOf('reset') + 2, stream.length - 3]) {
      server.use(
        http.post('/api/v1/sessions/:id/messages', () => {
          const encoder = new TextEncoder();
          return sseResponse(
            new ReadableStream<Uint8Array>({
              start(controller) {
                controller.enqueue(encoder.encode(stream.slice(0, cut)));
                controller.enqueue(encoder.encode(stream.slice(cut)));
                controller.close();
              },
            }),
          );
        }),
      );
      const { calls, callbacks } = collect();
      await streamMessage('s1', 'x', callbacks);
      expect(calls.resets).toBe(1);
      expect(calls.deltas.join('')).toBe('Answer');
      expect(calls.done).toEqual([DONE]);
    }
  });

  it('delivers an error event once and nothing after it', async () => {
    server.use(
      http.post('/api/v1/sessions/:id/messages', () =>
        sseResponse(
          'event: error\ndata: {"kind":"unavailable","message":"The provider is unavailable"}\n\nevent: delta\ndata: {"text":"late"}\n\n',
        ),
      ),
    );
    const { calls, callbacks } = collect();
    await streamMessage('s1', 'x', callbacks);
    expect(calls.errors).toEqual([{ kind: 'unavailable', message: 'The provider is unavailable' }]);
    expect(calls.deltas).toEqual([]);
  });

  it('reports "interrupted" when the stream ends without a result', async () => {
    server.use(
      http.post('/api/v1/sessions/:id/messages', () =>
        sseResponse('event: delta\ndata: {"text":"a"}\n\n'),
      ),
    );
    const { calls, callbacks } = collect();
    await streamMessage('s1', 'x', callbacks);
    expect(calls.deltas).toEqual(['a']);
    expect(calls.errors).toEqual([{ kind: 'interrupted', message: '' }]);
  });

  it.each([
    [409, 'stream_in_progress'],
    [429, 'too_many_streams'],
    [409, 'session_archived'],
    [404, 'session_not_found'],
  ])('rejects with an ApiError for HTTP %i %s before any callback', async (status, code) => {
    server.use(
      http.post('/api/v1/sessions/:id/messages', () =>
        HttpResponse.json(errorBody(code), { status }),
      ),
    );
    const { calls, callbacks } = collect();
    const result = streamMessage('s1', 'x', callbacks);
    await expect(result).rejects.toMatchObject({ status, code });
    await expect(result).rejects.toBeInstanceOf(ApiError);
    expect(calls).toEqual({ phases: [], deltas: [], resets: 0, done: [], errors: [] });
  });

  it('rejects with a validation ApiError carrying the fields (422)', async () => {
    server.use(
      http.post('/api/v1/sessions/:id/messages', () =>
        HttpResponse.json(
          { detail: [{ type: 'string_too_short', loc: ['body', 'content'], msg: 'too short' }] },
          { status: 422 },
        ),
      ),
    );
    await expect(streamMessage('s1', '', {})).rejects.toMatchObject({
      status: 422,
      code: 'validation_error',
      fields: { content: 'too short' },
    });
  });

  it('rejects when the answer is not an event stream', async () => {
    server.use(http.post('/api/v1/sessions/:id/messages', () => HttpResponse.json({ ok: true })));
    await expect(streamMessage('s1', 'x', {})).rejects.toMatchObject({ code: 'bad_response' });
  });

  it('rejects with a network ApiError when the request fails', async () => {
    server.use(http.post('/api/v1/sessions/:id/messages', () => HttpResponse.error()));
    await expect(streamMessage('s1', 'x', {})).rejects.toMatchObject({
      code: 'network_error',
      status: 0,
    });
  });

  it('stops quietly on abort, without calling onError', async () => {
    server.use(
      http.post('/api/v1/sessions/:id/messages', () => {
        const encoder = new TextEncoder();
        const stream = new ReadableStream<Uint8Array>({
          start(controller) {
            controller.enqueue(encoder.encode('event: delta\ndata: {"text":"a"}\n\n'));
            // never closes: the client must abort
          },
        });
        return sseResponse(stream);
      }),
    );
    const controller = new AbortController();
    const onError = vi.fn();
    const deltas: string[] = [];
    const result = streamMessage('s1', 'x', {
      signal: controller.signal,
      onDelta: (t) => {
        deltas.push(t);
        controller.abort();
      },
      onError,
    });
    await expect(result).resolves.toBeUndefined();
    expect(deltas).toEqual(['a']);
    expect(onError).not.toHaveBeenCalled();
  });

  it('does not send anything when aborted before the request', async () => {
    const controller = new AbortController();
    controller.abort();
    await expect(streamMessage('s1', 'x', { signal: controller.signal })).resolves.toBeUndefined();
  });
});
