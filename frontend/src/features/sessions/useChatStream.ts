import { useQueryClient } from '@tanstack/react-query';
import { useCallback, useEffect, useRef, useState } from 'react';
import { queryKeys } from '../../api/keys';
import { streamMessage } from '../../api/sse';
import type { AtFieldExcluded, DoneEvent, StreamPhase, Uuid } from '../../api/types';

export interface LiveTurn {
  /** The question being answered. */
  question: string;
  text: string;
  phase: StreamPhase | null;
  warnings: string[];
  personalSourcesDisabled: boolean;
  excluded: AtFieldExcluded[];
  /** An `error` event of the stream, or `interrupted`. */
  errorKind: string | null;
  cancelled: boolean;
  /** True once the stream ended (done, error, abort); the saved message replaces the turn. */
  finished: boolean;
}

/** How the last turn ended, when it did not complete. */
export interface Outcome {
  errorKind: string | null;
  cancelled: boolean;
}

const INITIAL: LiveTurn = {
  question: '',
  text: '',
  phase: null,
  warnings: [],
  personalSourcesDisabled: false,
  excluded: [],
  errorKind: null,
  cancelled: false,
  finished: false,
};

interface Options {
  sessionId: Uuid;
  /** The request was refused before a stream started (409, 429, 4xx). */
  onRejected: (content: string, error: unknown) => void;
}

/**
 * Sends a question and follows the answer stream. The turn is kept only while it is live:
 * once the stream ends the saved messages are reloaded and replace it, so a failed or
 * cancelled answer keeps its partial text from the server copy.
 */
export function useChatStream({ sessionId, onRejected }: Options) {
  const queryClient = useQueryClient();
  const [turn, setTurn] = useState<LiveTurn | null>(null);
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const controller = useRef<AbortController | null>(null);
  const onRejectedRef = useRef(onRejected);
  useEffect(() => {
    onRejectedRef.current = onRejected;
  });

  // Leaving the page aborts the stream (the server saves what it had).
  useEffect(
    () => () => {
      controller.current?.abort();
    },
    [],
  );

  const update = useCallback((patch: Partial<LiveTurn>) => {
    setTurn((current) => (current ? { ...current, ...patch } : current));
  }, []);

  const send = useCallback(
    async (content: string) => {
      if (controller.current) return;
      const abort = new AbortController();
      controller.current = abort;
      setTurn({ ...INITIAL, question: content });
      setOutcome(null);
      const result: { done: DoneEvent | null; errorKind: string | null } = {
        done: null,
        errorKind: null,
      };
      let rejected = false;
      try {
        await streamMessage(sessionId, content, {
          signal: abort.signal,
          onPhase: (event) => {
            if (event.phase === 'melchior') {
              update({
                phase: 'melchior',
                warnings: event.warnings ?? [],
                personalSourcesDisabled: Boolean(event.personal_sources_disabled),
              });
            } else if (event.phase === 'at_field') {
              update({ phase: 'at_field', excluded: event.excluded ?? [] });
            } else {
              update({ phase: 'balthasar' });
            }
          },
          onDelta: (text) => setTurn((c) => (c ? { ...c, text: c.text + text } : c)),
          onReset: () => update({ text: '' }),
          onDone: (event) => {
            result.done = event;
          },
          onError: (error) => {
            result.errorKind = error.kind;
            update({ errorKind: error.kind });
          },
        });
      } catch (error) {
        rejected = true;
        setTurn(null);
        onRejectedRef.current(content, error);
      }
      if (!rejected) {
        update({ finished: true, cancelled: abort.signal.aborted });
        if (result.errorKind || abort.signal.aborted) {
          setOutcome({
            errorKind: result.errorKind,
            cancelled: abort.signal.aborted && !result.errorKind,
          });
        }
      }
      // The saved copy (with its status, partial text and citations) replaces the live turn.
      await queryClient.invalidateQueries({ queryKey: queryKeys.sessions }).catch(() => undefined);
      controller.current = null;
      setTurn(null);
    },
    [queryClient, sessionId, update],
  );

  const stop = useCallback(() => {
    controller.current?.abort();
  }, []);

  const dismiss = useCallback(() => setOutcome(null), []);

  return {
    turn,
    streaming: turn !== null,
    outcome,
    send,
    stop,
    dismiss,
  };
}
