import { useMutation, useQueryClient } from '@tanstack/react-query';
import { queryKeys } from '../../api/keys';
import { feedbackApi } from '../../api/resources';
import type { FeedbackBody, Message, MyFeedback, Uuid } from '../../api/types';
import { useToast } from '../../components';
import { t } from '../../i18n';
import { MESSAGE_PAGE } from './queries';

interface Vars {
  messageId: Uuid;
  /** null removes the caller's feedback. */
  body: FeedbackBody | null;
}

/**
 * Leaves or removes the caller's feedback on an answer. The cached message changes at once and
 * goes back to what it was if the server refuses; the counts are reloaded afterwards.
 */
export function useAnswerFeedback(sessionId: Uuid) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const key = queryKeys.messages(sessionId, { limit: MESSAGE_PAGE });

  const patch = (messageId: Uuid, mine: MyFeedback | null) =>
    queryClient.setQueryData<Message[]>(key, (current) =>
      current?.map((m) => (m.id === messageId ? { ...m, my_feedback: mine } : m)),
    );

  const mutation = useMutation({
    mutationFn: ({ messageId, body }: Vars) =>
      body
        ? feedbackApi.put(sessionId, messageId, body)
        : feedbackApi.remove(sessionId, messageId).then(() => null),
    onMutate: async ({ messageId, body }) => {
      await queryClient.cancelQueries({ queryKey: key });
      const previous = queryClient.getQueryData<Message[]>(key);
      patch(
        messageId,
        body ? { rating: body.rating, reasons: body.reasons ?? [], note: body.note ?? null } : null,
      );
      return { previous };
    },
    onError: (_error, { body }, context) => {
      if (context?.previous) queryClient.setQueryData(key, context.previous);
      toast.show(t(body ? 'sessions.feedback.failed' : 'sessions.feedback.removeFailed'));
    },
    onSuccess: (saved, { messageId }) => {
      if (saved) patch(messageId, saved);
    },
    onSettled: () => void queryClient.invalidateQueries({ queryKey: key }),
  });

  return {
    save: (messageId: Uuid, body: FeedbackBody) => mutation.mutate({ messageId, body }),
    remove: (messageId: Uuid) => mutation.mutate({ messageId, body: null }),
    pending: mutation.isPending,
  };
}

/** An answer that can take feedback: complete, readable by the caller, with text. */
export function canGiveFeedback(message: Message): boolean {
  return (
    message.role === 'assistant' &&
    message.status === 'complete' &&
    !message.redacted &&
    message.content !== ''
  );
}
