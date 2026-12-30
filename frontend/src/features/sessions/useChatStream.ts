import { useQueryClient } from '@tanstack/react-query';
import { useCallback, useEffect, useRef, useState } from 'react';
import { queryKeys } from '../../api/keys';
import { streamTurn, type StreamCallbacks } from '../../api/sse';
import type { DoneEvent, Uuid } from '../../api/types';

/** What is asked: a new question, or a variant of the last turn. */
export type TurnRequest =
  | { kind: 'ask'; content: string; attachmentIds: readonly Uuid[] }
  | { kind: 'regenerate'; answerId: Uuid }
  /** `attachmentIds` left out: the same files as before. */
  | { kind: 'edit'; questionId: Uuid; content: string; attachmentIds?: readonly Uuid[] }
  | { kind: 'compare'; answerId: Uuid; provider: string; model: string }
  /** Goes on from an answer that a limit ended, or a restart of the server interrupted. */
  | { kind: 'continue'; answerId: Uuid };

export interface TurnHooks {
  onAccepted?: () => void;
  onRefused?: (error: unknown) => void;
}

interface Options {
  sessionId: Uuid;
  /** The request was refused before a stream started (409, 429, 403, 4xx). */
  onRejected: (request: TurnRequest, error: unknown) => void;
  onDone?: (event: DoneEvent) => void;
}

function endpoint(sessionId: Uuid, request: TurnRequest): [string, unknown] {
  const messages = `/sessions/${encodeURIComponent(sessionId)}/messages`;
  switch (request.kind) {
    case 'ask':
      return [
        messages,
        {
          content: request.content,
          ...(request.attachmentIds.length > 0 ? { attachment_ids: request.attachmentIds } : {}),
        },
      ];
    case 'regenerate':
      return [`${messages}/${request.answerId}/regenerate`, undefined];
    case 'edit':
      return [
        `${messages}/${request.questionId}/edit`,
        {
          content: request.content,
          ...(request.attachmentIds ? { attachment_ids: request.attachmentIds } : {}),
        },
      ];
    case 'continue':
      return [`${messages}/${request.answerId}/continue`, undefined];
    case 'compare':
      return [
        `${messages}/${request.answerId}/compare`,
        { provider: request.provider, model: request.model },
      ];
  }
}

/**
 * Sends a question. The answer itself arrives on the session's live channel
 * (`useSessionEvents`), for the asker like for everybody else; the stream of this request is
 * only read to its end, so that HTTP refusals surface (and for what only the asker is told in
 * `done`). Leaving the page does not stop the answer: it runs on the server.
 */
export function useChatStream({ sessionId, onRejected, onDone }: Options) {
  const queryClient = useQueryClient();
  const [sending, setSending] = useState(false);
  const busy = useRef(false);
  const mounted = useRef(true);
  const onRejectedRef = useRef(onRejected);
  const onDoneRef = useRef(onDone);
  useEffect(() => {
    onRejectedRef.current = onRejected;
    onDoneRef.current = onDone;
  });
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  /** False when another request of this window is still running: nothing was sent. */
  const start = useCallback(
    (request: TurnRequest, hooks: TurnHooks = {}): boolean => {
      if (busy.current) return false;
      busy.current = true;
      setSending(true);
      const run = async () => {
        let rejected = false;
        const callbacks: StreamCallbacks = {
          onDone: (event) => {
            if (mounted.current) onDoneRef.current?.(event);
          },
          onAccepted: () => {
            if (mounted.current) hooks.onAccepted?.();
          },
        };
        try {
          const [path, body] = endpoint(sessionId, request);
          await streamTurn(path, body, callbacks);
        } catch (error) {
          rejected = true;
          if (mounted.current) {
            onRejectedRef.current(request, error);
            hooks.onRefused?.(error);
          }
        }
        busy.current = false;
        if (mounted.current) setSending(false);
        // Safety net when the live channel is down: the saved copy replaces the live answer.
        if (!rejected) {
          await queryClient
            .invalidateQueries({ queryKey: queryKeys.sessions })
            .catch(() => undefined);
        }
      };
      void run();
      return true;
    },
    [queryClient, sessionId],
  );

  return { sending, start };
}
