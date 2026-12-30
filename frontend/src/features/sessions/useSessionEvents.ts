import { useQueryClient } from '@tanstack/react-query';
import { useCallback, useEffect, useReducer } from 'react';
import { queryKeys } from '../../api/keys';
import { streamSessionEvents } from '../../api/sse';
import type { Message, Uuid } from '../../api/types';
import { MESSAGE_PAGE } from './queries';
import { INITIAL_LIVE_STATE, liveReducer } from './liveState';

/** Waits between reconnection attempts, in milliseconds; the last one repeats. */
export const RECONNECT_DELAYS_MS: readonly number[] = [1000, 2000, 4000, 8000, 15000];

function wait(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    if (signal.aborted) {
      resolve();
      return;
    }
    const timer = setTimeout(done, ms);
    function done() {
      clearTimeout(timer);
      signal.removeEventListener('abort', done);
      resolve();
    }
    signal.addEventListener('abort', done);
  });
}

/**
 * The live channel of one open session: presence, floor, the other person's draft and the
 * answer as it is written, for everybody (the asker included). It also keeps the cached
 * messages and session fresh, reconnects with backoff when the connection drops, and ends
 * with status `revoked` when access to the session is gone.
 */
export function useSessionEvents(sessionId: Uuid) {
  const queryClient = useQueryClient();
  const [state, dispatch] = useReducer(liveReducer, INITIAL_LIVE_STATE);

  useEffect(() => {
    const abort = new AbortController();
    const { signal } = abort;

    let revoked = false;
    const revoke = () => {
      revoked = true;
      dispatch({ type: 'revoked' });
      void queryClient.invalidateQueries({ queryKey: queryKeys.sessions, refetchType: 'none' });
    };

    const settle = async (messageId: Uuid) => {
      // The saved message (with citations and status) replaces the live one.
      await queryClient.invalidateQueries({ queryKey: queryKeys.sessions }).catch(() => undefined);
      if (!signal.aborted) dispatch({ type: 'clearLive', messageId });
    };

    const onEvent = (name: string, data: Record<string, unknown>) => {
      if (revoked) return;
      dispatch({ type: 'event', name, data });
      const messageId = typeof data['message_id'] === 'string' ? data['message_id'] : null;
      switch (name) {
        case 'message': {
          const message = data['message'] as Message | undefined;
          // A variant takes the place of a turn (or stands beside it): appending it would
          // show the turn twice, so the list is only read again.
          const variant = Boolean(message?.replaces_id) || message?.active === false;
          if (message && typeof message.id === 'string' && !variant) {
            queryClient.setQueryData<Message[]>(
              queryKeys.messages(sessionId, { limit: MESSAGE_PAGE }),
              (current) =>
                current && !current.some((m) => m.id === message.id)
                  ? [...current, message]
                  : current,
            );
          }
          void queryClient.invalidateQueries({
            queryKey: queryKeys.messages(sessionId, { limit: MESSAGE_PAGE }),
          });
          break;
        }
        case 'answer.done':
        case 'answer.error':
          if (messageId) void settle(messageId);
          void queryClient.invalidateQueries({ queryKey: queryKeys.pendingCalls });
          break;
        case 'answer.confirmation_wanted':
        case 'answer.confirmation_decided':
        case 'answer.question':
        case 'answer.question_answered':
          void queryClient.invalidateQueries({ queryKey: queryKeys.pendingCalls });
          break;
        case 'answer.tool_result':
          void queryClient.invalidateQueries({ queryKey: queryKeys.nikActivity(sessionId) });
          break;
        case 'answer.verdict':
          void queryClient.invalidateQueries({ queryKey: queryKeys.verdict(sessionId) });
          break;
        case 'revoked':
          revoke();
          break;
        case 'session':
          // The key of the session is the prefix of its messages: both are read again (a
          // variant activated by someone else arrives here).
          void queryClient.invalidateQueries({ queryKey: queryKeys.chatSession(sessionId) });
          break;
        default:
          break;
      }
    };

    const run = async () => {
      let attempt = 0;
      let connectedBefore = false;
      while (!signal.aborted) {
        try {
          const end = await streamSessionEvents(sessionId, {
            signal,
            onOpen: () => {
              dispatch({ type: 'open' });
              attempt = 0;
              // Whatever happened while we were away: reload.
              if (connectedBefore) {
                void queryClient.invalidateQueries({ queryKey: queryKeys.sessions });
              }
              connectedBefore = true;
            },
            onEvent,
          });
          if (signal.aborted) return;
          if (end === 'denied') revoke();
          if (revoked) return;
        } catch {
          if (signal.aborted) return;
        }
        dispatch({ type: 'lost' });
        const delay =
          RECONNECT_DELAYS_MS[Math.min(attempt, RECONNECT_DELAYS_MS.length - 1)] ?? 15000;
        attempt += 1;
        await wait(delay, signal);
      }
    };

    void run();
    return () => abort.abort();
  }, [queryClient, sessionId]);

  const dismissOutcome = useCallback(() => dispatch({ type: 'dismissOutcome' }), []);
  return { ...state, dismissOutcome };
}

export type SessionEvents = ReturnType<typeof useSessionEvents>;
