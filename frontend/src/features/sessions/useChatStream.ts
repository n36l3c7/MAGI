import { useQueryClient } from '@tanstack/react-query';
import { useCallback, useEffect, useRef, useState } from 'react';
import { queryKeys } from '../../api/keys';
import { streamMessage } from '../../api/sse';
import type { Uuid } from '../../api/types';

interface Options {
  sessionId: Uuid;
  /** The request was refused before a stream started (409, 429, 403, 4xx). */
  onRejected: (content: string, error: unknown) => void;
}

/**
 * Sends a question. The answer itself arrives on the session's live channel
 * (`useSessionEvents`), for the asker like for everybody else; the stream of this request is
 * only read to its end, so that HTTP refusals surface. Leaving the page does not stop the
 * answer: it runs on the server.
 */
export function useChatStream({ sessionId, onRejected }: Options) {
  const queryClient = useQueryClient();
  const [sending, setSending] = useState(false);
  const busy = useRef(false);
  const mounted = useRef(true);
  const onRejectedRef = useRef(onRejected);
  useEffect(() => {
    onRejectedRef.current = onRejected;
  });
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const send = useCallback(
    async (content: string) => {
      if (busy.current) return;
      busy.current = true;
      setSending(true);
      let rejected = false;
      try {
        await streamMessage(sessionId, content);
      } catch (error) {
        rejected = true;
        if (mounted.current) onRejectedRef.current(content, error);
      }
      busy.current = false;
      if (mounted.current) setSending(false);
      // Safety net when the live channel is down: the saved copy replaces the live answer.
      if (!rejected) {
        await queryClient
          .invalidateQueries({ queryKey: queryKeys.sessions })
          .catch(() => undefined);
      }
    },
    [queryClient, sessionId],
  );

  return { sending, send };
}
