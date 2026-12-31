import { useQuery } from '@tanstack/react-query';
import { useEffect, useRef, useState, type ComponentProps } from 'react';
import { queryKeys } from '../../api/keys';
import { answerEntitiesApi } from '../../api/live';
import type { Uuid } from '../../api/types';
import { useEntityMenu } from '../entities/useEntityMenu';
import { AnswerMarkdown } from './AnswerMarkdown';

type Props = Omit<ComponentProps<typeof AnswerMarkdown>, 'entities' | 'bindEntity'> & {
  sessionId: Uuid;
  messageId: Uuid;
};

/** True once the element has been on screen (at once where that cannot be told). */
function useSeen() {
  const ref = useRef<HTMLDivElement>(null);
  const [seen, setSeen] = useState(() => typeof IntersectionObserver === 'undefined');
  useEffect(() => {
    const node = ref.current;
    if (seen || !node) return;
    const observer = new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting)) setSeen(true);
    });
    observer.observe(node);
    return () => observer.disconnect();
  }, [seen]);
  return [ref, seen] as const;
}

/**
 * A finished, readable answer: its text, with the indicators of the documents it cites
 * linked to their pages. They are asked for once, when the answer comes on screen; without
 * them (none, or the request failed) the text is shown as it is.
 */
export function AnswerBody({ sessionId, messageId, ...markdown }: Props) {
  const [ref, seen] = useSeen();
  const cites = (markdown.citations?.length ?? 0) > 0;
  const found = useQuery({
    queryKey: queryKeys.messageEntities(messageId),
    queryFn: ({ signal }) => answerEntitiesApi.get(sessionId, messageId, { signal }),
    enabled: seen && cites,
    staleTime: Infinity,
    retry: false,
  });
  const menu = useEntityMenu();
  return (
    <div ref={ref}>
      <AnswerMarkdown {...markdown} entities={found.data?.items} bindEntity={menu.bind} />
      {menu.node}
    </div>
  );
}
