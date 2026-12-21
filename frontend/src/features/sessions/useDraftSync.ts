import { useCallback, useEffect, useRef } from 'react';
import { isApiError } from '../../api/errors';
import { sessionsApi } from '../../api/resources';
import type { Uuid } from '../../api/types';
import { isCode } from './errors';
import { DRAFT_MAX_LENGTH } from './limits';

/** Typing is sent after this pause; the server also rate limits, so never faster than 200 ms. */
export const DRAFT_DEBOUNCE_MS = 300;

export interface FloorHolder {
  id: Uuid | null;
  name: string | null;
}

interface Options {
  sessionId: Uuid;
  text: string;
  /** Typing is shared: write level, floor not held by someone else, no answer streaming. */
  active: boolean;
  /** The server says someone else holds the floor (409 `floor_taken`). */
  onFloorTaken: (holder: FloorHolder) => void;
}

/** The holder named in the details of a 409 `floor_taken`. */
export function holderFromError(error: unknown): FloorHolder | null {
  if (!isCode(error, 'floor_taken') || !isApiError(error)) return null;
  const id = error.details?.['holder_id'];
  const name = error.details?.['holder_display_name'];
  return {
    id: typeof id === 'string' ? id : null,
    name: typeof name === 'string' ? name : null,
  };
}

/**
 * Mirrors the local text to the other participants: `PUT draft` after a pause in typing
 * (which also takes or renews the floor), `DELETE draft` when the field is emptied. A text
 * longer than `DRAFT_MAX_LENGTH` is not sent (never truncated). Failures
 * other than a taken floor are ignored: the next keystroke tries again.
 */
export function useDraftSync({ sessionId, text, active, onFloorTaken }: Options) {
  /** What the server holds for us: the last text sent, '' when nothing. */
  const synced = useRef('');
  const onFloorTakenRef = useRef(onFloorTaken);
  useEffect(() => {
    onFloorTakenRef.current = onFloorTaken;
  });

  useEffect(() => {
    // A draft over the server's cap is not shared (the server would refuse it); the
    // question itself may still be sent.
    if (!active || text === synced.current || text.length > DRAFT_MAX_LENGTH) return;
    const timer = setTimeout(() => {
      synced.current = text;
      const request =
        text === '' ? sessionsApi.deleteDraft(sessionId) : sessionsApi.putDraft(sessionId, text);
      request.catch((error: unknown) => {
        const holder = holderFromError(error);
        if (holder) {
          synced.current = '';
          onFloorTakenRef.current(holder);
        }
      });
    }, DRAFT_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [sessionId, text, active]);

  // Leaving the page gives the floor back instead of holding it until it expires.
  useEffect(
    () => () => {
      if (synced.current !== '') {
        synced.current = '';
        sessionsApi.deleteDraft(sessionId).catch(() => undefined);
      }
    },
    [sessionId],
  );

  /** The question was sent: the server released the floor, nothing to clear. */
  const markSent = useCallback(() => {
    synced.current = '';
  }, []);
  return { markSent };
}
