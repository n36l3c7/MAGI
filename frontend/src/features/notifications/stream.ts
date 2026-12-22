/**
 * The live feed of the caller's notifications. One stream per browser: the tab that holds a
 * Web Lock reads `GET /notifications/stream` and repeats what it hears to the other tabs over
 * a BroadcastChannel (HTTP/1.1 allows few connections per origin). Where either is missing,
 * every tab reads its own stream. `onLive(false)` means: poll instead.
 */
import { ApiError } from '../../api/errors';
import { streamNotificationEvents } from '../../api/sse';

/** Waits between reconnection attempts, in milliseconds; the last one repeats. */
export const FEED_DELAYS_MS: readonly number[] = [1000, 2000, 4000, 8000, 15000];
/** The wait after "too many live streams". */
export const BUSY_DELAY_MS = 60_000;

type Data = Record<string, unknown>;

type Frame =
  { kind: 'hello' } | { kind: 'live'; live: boolean } | { kind: 'event'; name: string; data: Data };

export interface FeedChannel {
  onmessage: ((event: { data: unknown }) => void) | null;
  postMessage(message: unknown): void;
  close(): void;
}

export interface FeedLocks {
  request(
    name: string,
    options: { signal: AbortSignal },
    callback: () => Promise<void>,
  ): Promise<unknown>;
}

export interface FeedOptions {
  /** Scopes the lock and the channel: tabs of different accounts never share a feed. */
  userId: string;
  signal: AbortSignal;
  onEvent: (name: string, data: Data) => void;
  onLive: (live: boolean) => void;
  /** Injected by tests; `null` stands for a browser without the API. */
  locks?: FeedLocks | null;
  createChannel?: ((name: string) => FeedChannel) | null;
  connect?: typeof streamNotificationEvents;
}

function browserLocks(): FeedLocks | null {
  const locks = typeof navigator === 'undefined' ? undefined : navigator.locks;
  return locks ? (locks as unknown as FeedLocks) : null;
}

function browserChannel(): ((name: string) => FeedChannel) | null {
  return typeof BroadcastChannel === 'undefined'
    ? null
    : (name) => new BroadcastChannel(name) as unknown as FeedChannel;
}

function wait(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    if (signal.aborted) return resolve();
    const done = () => {
      clearTimeout(timer);
      signal.removeEventListener('abort', done);
      resolve();
    };
    const timer = setTimeout(done, ms);
    signal.addEventListener('abort', done);
  });
}

/** Reads the stream, reconnecting, until the signal aborts or the server says no for good. */
async function follow(
  signal: AbortSignal,
  connect: typeof streamNotificationEvents,
  onEvent: (name: string, data: Data) => void,
  onLive: (live: boolean) => void,
): Promise<void> {
  let attempt = 0;
  while (!signal.aborted) {
    let revoked = false;
    let delay: number | null = null;
    try {
      await connect({
        signal,
        onEvent: (name, data) => {
          if (revoked) return;
          if (name === 'revoked') {
            revoked = true;
            return;
          }
          if (name === 'notifications.sync') {
            attempt = 0;
            onLive(true);
          }
          onEvent(name, data);
        },
      });
    } catch (error) {
      const status = error instanceof ApiError ? error.status : 0;
      // No login, no right or no such route: asking again changes nothing.
      if (status === 401 || status === 403 || status === 404) revoked = true;
      else if (status === 429) delay = BUSY_DELAY_MS;
    }
    if (signal.aborted) return;
    onLive(false);
    if (revoked) return;
    delay ??= FEED_DELAYS_MS[Math.min(attempt, FEED_DELAYS_MS.length - 1)] ?? 15000;
    attempt += 1;
    await wait(delay, signal);
  }
}

export function startNotificationFeed({
  userId,
  signal,
  onEvent,
  onLive,
  locks = browserLocks(),
  createChannel = browserChannel(),
  connect = streamNotificationEvents,
}: FeedOptions): void {
  if (signal.aborted) return;
  if (!locks || !createChannel) {
    void follow(signal, connect, onEvent, onLive);
    return;
  }

  const name = `magi.notifications.${userId}`;
  const channel = createChannel(name);
  let leading = false;
  let live = false;
  const post = (frame: Frame) => channel.postMessage(frame);

  channel.onmessage = ({ data }) => {
    const frame = data as Frame;
    if (leading) {
      if (frame.kind === 'hello') post({ kind: 'live', live });
    } else if (frame.kind === 'event') onEvent(frame.name, frame.data);
    else if (frame.kind === 'live') onLive(frame.live);
  };

  const setLive = (next: boolean) => {
    live = next;
    onLive(next);
    post({ kind: 'live', live: next });
  };

  signal.addEventListener('abort', () => {
    // The next leader takes a moment: the other tabs poll until it speaks.
    if (leading) post({ kind: 'live', live: false });
    channel.onmessage = null;
    channel.close();
  });

  post({ kind: 'hello' });
  locks
    .request(name, { signal }, async () => {
      if (signal.aborted) return;
      leading = true;
      setLive(false);
      await follow(
        signal,
        connect,
        (event, data) => {
          onEvent(event, data);
          post({ kind: 'event', name: event, data });
        },
        (next) => {
          if (!signal.aborted) setLive(next);
        },
      );
      leading = false;
    })
    .catch(() => {
      // Aborted while waiting for the lock.
    });
}
