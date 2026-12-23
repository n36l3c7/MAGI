import { API_BASE, baseHeaders, failureFromResponse } from './client';
import { ApiError, ErrorCode, SESSION_RESTRICTION_CODES, networkError } from './errors';
import type { DoneEvent, PhaseEvent, StreamError } from './types';

export interface SseEvent {
  /** Event name; `message` when the frame has none. */
  event: string;
  data: string;
  id?: string;
}

export interface SseParser {
  /** Feeds a decoded chunk of the stream. Chunks may end anywhere. */
  push(chunk: string): void;
  /** Ends the stream. An unterminated trailing event is discarded, as the spec requires. */
  end(): void;
}

/**
 * Incremental parser for `text/event-stream`. Handles LF, CRLF and CR line endings (also
 * when a CRLF pair is split between two chunks), multi-line `data`, comment lines
 * (heartbeats), a leading BOM, and fields without a colon.
 */
export function createSseParser(
  onEvent: (event: SseEvent) => void,
  onComment?: (comment: string) => void,
): SseParser {
  let buffer = '';
  let started = false;
  let skipLf = false;
  let eventName = '';
  let data: string[] = [];
  let hasData = false;
  let lastId: string | undefined;

  const dispatch = () => {
    if (hasData) {
      const event: SseEvent = { event: eventName || 'message', data: data.join('\n') };
      if (lastId !== undefined) event.id = lastId;
      onEvent(event);
    }
    eventName = '';
    data = [];
    hasData = false;
  };

  const handleLine = (line: string) => {
    if (line === '') {
      dispatch();
      return;
    }
    if (line.startsWith(':')) {
      onComment?.(line.slice(1).replace(/^ /, ''));
      return;
    }
    const colon = line.indexOf(':');
    const field = colon === -1 ? line : line.slice(0, colon);
    let value = colon === -1 ? '' : line.slice(colon + 1);
    if (value.startsWith(' ')) value = value.slice(1);
    switch (field) {
      case 'event':
        eventName = value;
        break;
      case 'data':
        data.push(value);
        hasData = true;
        break;
      case 'id':
        if (!value.includes('\0')) lastId = value;
        break;
      default:
        break; // `retry` and unknown fields are ignored.
    }
  };

  return {
    push(chunk: string) {
      if (!started) {
        started = true;
        if (chunk.startsWith('\uFEFF')) chunk = chunk.slice(1);
      }
      if (skipLf && chunk.startsWith('\n')) chunk = chunk.slice(1);
      if (chunk) skipLf = false;
      buffer += chunk;
      let start = 0;
      for (let i = 0; i < buffer.length; i++) {
        const char = buffer[i];
        if (char !== '\n' && char !== '\r') continue;
        handleLine(buffer.slice(start, i));
        if (char === '\r') {
          if (buffer[i + 1] === '\n') i++;
          else if (i + 1 === buffer.length) skipLf = true; // the LF may open the next chunk
        }
        start = i + 1;
      }
      buffer = buffer.slice(start);
    },
    end() {
      buffer = '';
      data = [];
      hasData = false;
      eventName = '';
    },
  };
}

export interface StreamCallbacks {
  signal?: AbortSignal;
  onPhase?: (event: PhaseEvent) => void;
  onDelta?: (text: string) => void;
  /** The text streamed so far was not part of the answer: discard it (`reset` event). */
  onReset?: () => void;
  onDone?: (event: DoneEvent) => void;
  /** An `error` event from the server, or `interrupted` when the stream ended without a result. */
  onError?: (error: StreamError) => void;
  /** The server accepted the request: the stream is open. */
  onAccepted?: () => void;
}

function parseJson(text: string): unknown {
  try {
    return JSON.parse(text) as unknown;
  } catch {
    return undefined;
  }
}

/**
 * Sends a message and streams the answer (`POST /sessions/{id}/messages`).
 * `attachmentIds` are the sender's uploaded files that go with it.
 */
export async function streamMessage(
  sessionId: string,
  content: string,
  callbacks: StreamCallbacks = {},
  attachmentIds: readonly string[] = [],
): Promise<void> {
  await streamTurn(
    `/sessions/${encodeURIComponent(sessionId)}/messages`,
    { content, ...(attachmentIds.length > 0 ? { attachment_ids: attachmentIds } : {}) },
    callbacks,
  );
}

/**
 * Streams an answer: a new question, or a variant of the last turn (`.../regenerate`,
 * `.../edit`, `.../compare`).
 *
 * Resolves when the stream ends. HTTP errors (409 `stream_in_progress`, 429
 * `too_many_streams`, ...) reject with an ApiError before any callback runs. An abort
 * resolves quietly without calling `onError`.
 */
export async function streamTurn(
  path: string,
  body: unknown,
  callbacks: StreamCallbacks = {},
): Promise<void> {
  const { signal, onPhase, onDelta, onReset, onDone, onError, onAccepted } = callbacks;
  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      method: 'POST',
      headers: {
        Accept: 'text/event-stream',
        'Content-Type': 'application/json',
        ...baseHeaders('POST'),
      },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
      credentials: 'same-origin',
      cache: 'no-store',
      signal: signal ?? null,
    });
  } catch (cause) {
    if (signal?.aborted) return;
    throw networkError(cause);
  }

  if (!response.ok) throw await failureFromResponse(response);
  if (
    !response.body ||
    !(response.headers.get('Content-Type') ?? '').includes('text/event-stream')
  ) {
    throw new ApiError(
      response.status,
      ErrorCode.badResponse,
      'The response is not an event stream',
    );
  }
  onAccepted?.();

  let finished = false;
  const finish = (action: () => void) => {
    finished = true;
    action();
  };
  const parser = createSseParser((event) => {
    if (finished) return;
    const payload = parseJson(event.data);
    if (payload === undefined || payload === null || typeof payload !== 'object') return;
    switch (event.event) {
      case 'phase':
        onPhase?.(payload as PhaseEvent);
        break;
      case 'delta': {
        const text = (payload as { text?: unknown }).text;
        if (typeof text === 'string') onDelta?.(text);
        break;
      }
      case 'reset':
        onReset?.();
        break;
      case 'done':
        finish(() => onDone?.(payload as DoneEvent));
        break;
      case 'error': {
        const { kind, message } = payload as Partial<StreamError>;
        finish(() =>
          onError?.({
            kind: typeof kind === 'string' ? kind : 'internal',
            message: typeof message === 'string' ? message : '',
          }),
        );
        break;
      }
      default:
        break;
    }
  });

  const reader = response.body.getReader();
  const decoder = new TextDecoder('utf-8');
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      parser.push(decoder.decode(value, { stream: true }));
    }
    parser.push(decoder.decode());
    parser.end();
  } catch (cause) {
    if (signal?.aborted) return;
    if (!finished) {
      finished = true;
      onError?.({ kind: 'interrupted', message: cause instanceof Error ? cause.message : '' });
    }
    return;
  } finally {
    reader.releaseLock();
  }
  if (!finished && !signal?.aborted) {
    onError?.({ kind: 'interrupted', message: '' });
  }
}

export interface SessionEventsCallbacks {
  signal: AbortSignal;
  /** The connection is established (the server answered 200 with an event stream). */
  onOpen?: () => void;
  /** A named event with its parsed JSON payload (`{}` when the payload is not an object). */
  onEvent: (name: string, data: Record<string, unknown>) => void;
}

/** How a connection to `/events` ended without an error: the stream closed, or access is gone. */
export type SessionEventsEnd = 'ended' | 'denied';

/** Opens an event stream with GET and the session cookie; null when aborted first. */
async function openEventStream(url: string, signal: AbortSignal): Promise<Response | null> {
  try {
    return await fetch(url, {
      method: 'GET',
      headers: { Accept: 'text/event-stream' },
      credentials: 'same-origin',
      cache: 'no-store',
      signal,
    });
  } catch (cause) {
    if (signal.aborted) return null;
    throw networkError(cause);
  }
}

/** Reads an open event stream to its end. */
async function followEvents(
  response: Response,
  { signal, onOpen, onEvent }: SessionEventsCallbacks,
): Promise<'ended'> {
  if (
    !response.body ||
    !(response.headers.get('Content-Type') ?? '').includes('text/event-stream')
  ) {
    throw new ApiError(
      response.status,
      ErrorCode.badResponse,
      'The response is not an event stream',
    );
  }
  onOpen?.();
  const parser = createSseParser((event) => {
    const payload = parseJson(event.data);
    const data =
      payload !== null && typeof payload === 'object' ? (payload as Record<string, unknown>) : {};
    onEvent(event.event, data);
  });
  const reader = response.body.getReader();
  const decoder = new TextDecoder('utf-8');
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      parser.push(decoder.decode(value, { stream: true }));
    }
    parser.push(decoder.decode());
    parser.end();
  } catch (cause) {
    if (signal.aborted) return 'ended';
    throw networkError(cause);
  } finally {
    reader.releaseLock();
  }
  return 'ended';
}

/**
 * Follows the live channel of a session (`GET /sessions/{id}/events`). Resolves when the
 * stream ends (`ended`), when the server refuses it because access is gone (`denied`: 403 or
 * 404), or quietly on abort. Other failures (network, 5xx, 401) reject with an ApiError.
 */
export async function streamSessionEvents(
  sessionId: string,
  callbacks: SessionEventsCallbacks,
): Promise<SessionEventsEnd> {
  const response = await openEventStream(
    `${API_BASE}/sessions/${encodeURIComponent(sessionId)}/events`,
    callbacks.signal,
  );
  if (!response) return 'ended';
  if (!response.ok) {
    const error = await failureFromResponse(response);
    if (
      (error.status === 403 || error.status === 404) &&
      !SESSION_RESTRICTION_CODES.includes(error.code)
    ) {
      return 'denied';
    }
    throw error;
  }
  return followEvents(response, callbacks);
}

/**
 * Follows the caller's own notifications (`GET /notifications/stream`). Resolves when the
 * stream ends or on abort; every refusal (401, 404, 429, 5xx) rejects with an ApiError.
 */
export async function streamNotificationEvents(callbacks: SessionEventsCallbacks): Promise<void> {
  const response = await openEventStream(`${API_BASE}/notifications/stream`, callbacks.signal);
  if (!response) return;
  if (!response.ok) throw await failureFromResponse(response);
  await followEvents(response, callbacks);
}
