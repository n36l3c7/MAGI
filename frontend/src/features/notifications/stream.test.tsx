import { screen, waitFor } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../../api/errors';
import { makeSession } from '../../test/sessions/fakeBackend';
import { renderSessions } from '../../test/sessions/render';
import { server } from '../../test/server';
import { makeNotification, mockNotifications } from '../../test/wave12';
import { notificationText } from './labels';
import { BUSY_DELAY_MS, startNotificationFeed, type FeedChannel, type FeedLocks } from './stream';

/** A browser's Web Locks: one holder per name, the others wait their turn. */
function fakeLocks(): FeedLocks {
  const tails = new Map<string, Promise<unknown>>();
  return {
    request(name, { signal }, callback) {
      const previous = tails.get(name) ?? Promise.resolve();
      const run = previous.then(() => {
        if (signal.aborted) throw new DOMException('aborted', 'AbortError');
        return callback();
      });
      tails.set(
        name,
        run.catch(() => undefined),
      );
      return run;
    },
  };
}

function fakeChannels() {
  const open = new Set<FeedChannel>();
  return (): FeedChannel => {
    const channel: FeedChannel = {
      onmessage: null,
      postMessage: (data) => {
        for (const other of open) {
          if (other !== channel) queueMicrotask(() => other.onmessage?.({ data }));
        }
      },
      close: () => void open.delete(channel),
    };
    open.add(channel);
    return channel;
  };
}

interface Connection {
  emit: (name: string, data?: Record<string, unknown>) => void;
  fail: (error: unknown) => void;
  signal: AbortSignal;
}

function fakeStream() {
  const connections: Connection[] = [];
  const connect = ({
    signal,
    onEvent,
  }: {
    signal: AbortSignal;
    onEvent: (name: string, data: Record<string, unknown>) => void;
  }) =>
    new Promise<void>((resolve, reject) => {
      connections.push({
        signal,
        emit: (name, data = {}) => onEvent(name, data),
        fail: reject,
      });
      signal.addEventListener('abort', () => resolve());
    });
  return { connections, connect };
}

function tab(shared: {
  locks: FeedLocks | null;
  createChannel: ReturnType<typeof fakeChannels> | null;
  connect: ReturnType<typeof fakeStream>['connect'];
}) {
  const abort = new AbortController();
  const events: string[] = [];
  const state = { live: false };
  startNotificationFeed({
    userId: 'u1',
    signal: abort.signal,
    onEvent: (name) => events.push(name),
    onLive: (live) => (state.live = live),
    ...shared,
  });
  return { abort, events, state };
}

const flush = () => new Promise((resolve) => setTimeout(resolve, 0));

afterEach(() => vi.useRealTimers());

describe('one stream per browser', () => {
  it('opens one stream for all tabs, shares its events and hands over when the leader goes', async () => {
    const stream = fakeStream();
    const shared = { locks: fakeLocks(), createChannel: fakeChannels(), connect: stream.connect };
    const first = tab(shared);
    const second = tab(shared);
    await flush();
    expect(stream.connections).toHaveLength(1);
    expect(second.state.live).toBe(false);

    stream.connections[0]!.emit('notifications.sync', { unread: 2 });
    await flush();
    expect([first.state.live, second.state.live]).toEqual([true, true]);
    expect(second.events).toEqual(['notifications.sync']);

    // A tab opened later learns at once that the feed is live.
    const third = tab(shared);
    await flush();
    expect(third.state.live).toBe(true);

    first.abort.abort();
    await flush();
    expect(stream.connections).toHaveLength(2);
    expect(second.state.live).toBe(false);
    stream.connections[1]!.emit('notifications.sync', { unread: 2 });
    await flush();
    expect(third.state.live).toBe(true);
    second.abort.abort();
    third.abort.abort();
  });

  it('gives every tab its own stream without Web Locks', async () => {
    const stream = fakeStream();
    const shared = { locks: null, createChannel: fakeChannels(), connect: stream.connect };
    const tabs = [tab(shared), tab(shared)];
    await flush();
    expect(stream.connections).toHaveLength(2);
    tabs.forEach((t) => t.abort.abort());
  });

  it('falls back to polling on 429 and tries again later; a revoked stream stays closed', async () => {
    vi.useFakeTimers();
    const stream = fakeStream();
    const only = tab({ locks: null, createChannel: null, connect: stream.connect });
    stream.connections[0]!.emit('notifications.sync', { unread: 0 });
    expect(only.state.live).toBe(true);
    stream.connections[0]!.fail(new ApiError(429, 'too_many_live_streams', 'busy'));
    await vi.advanceTimersByTimeAsync(BUSY_DELAY_MS - 1);
    expect(only.state.live).toBe(false);
    expect(stream.connections).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(2);
    expect(stream.connections).toHaveLength(2);

    stream.connections[1]!.emit('revoked');
    stream.connections[1]!.fail(new Error('closed'));
    await vi.advanceTimersByTimeAsync(10 * BUSY_DELAY_MS);
    expect(stream.connections).toHaveLength(2);
    expect(only.events).toEqual(['notifications.sync']);
    only.abort.abort();
  });
});

const renderList = () =>
  renderSessions('/sessioni', { backend: { sessions: [makeSession({ id: 's1' })] } });

describe('bell with a live stream', () => {
  it('takes the count from the stream', async () => {
    mockNotifications([makeNotification()]);
    server.use(
      http.get('/api/v1/notifications/stream', ({ request }) => {
        const body = new ReadableStream({
          start(controller) {
            const send = (event: string, data: unknown) =>
              controller.enqueue(
                new TextEncoder().encode(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`),
              );
            send('notifications.sync', { unread: 1 });
            setTimeout(() => send('notifications.created', { ids: ['n2'], unread: 5 }), 100);
            request.signal.addEventListener('abort', () => controller.error(new Error('gone')));
          },
        });
        return new HttpResponse(body, { headers: { 'Content-Type': 'text/event-stream' } });
      }),
    );
    renderList();
    expect(
      await screen.findByRole('button', { name: '5 notifiche non lette' }),
    ).toBeInTheDocument();
  });

  it('keeps polling every 60 seconds when the stream fails', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const state = mockNotifications([makeNotification()]);
    server.use(
      http.get('/api/v1/notifications/stream', () => new HttpResponse(null, { status: 500 })),
    );
    renderList();
    await screen.findByRole('button', { name: '1 notifica non letta' });
    state.items.push(makeNotification({ id: 'n2' }));
    await vi.advanceTimersByTimeAsync(61_000);
    await waitFor(() =>
      expect(screen.getByRole('button', { name: '2 notifiche non lette' })).toBeInTheDocument(),
    );
  });
});

describe('wave 15 sentences', () => {
  const text = (kind: string, params: object) =>
    notificationText({ ...makeNotification(), kind, params, link: null });

  it('tells the outcome of an evaluation run', () => {
    const done = text('evaluation.run_finished', {
      status: 'done',
      run_label: 'X',
      cases: '10',
      failed_cases: '2',
      recall_at_5: '0.8',
      mrr: '0.55',
    });
    expect(done).toContain('L’esecuzione «X» è terminata.');
    expect(done).toMatch(/casi 10 · non superati 2 · recall@5 80\s?% · MRR 0,55\./);
    expect(text('evaluation.run_finished', { status: 'failed', run_label: 'X' })).toBe(
      'L’esecuzione «X» non è riuscita.',
    );
  });

  it('says when a session was opened to the whole team', () => {
    expect(text('session.invited', { scope: 'team', session_title: 'S', actor_name: 'B' })).toBe(
      'B ha condiviso la sessione «S» con tutto il team.',
    );
  });
});
