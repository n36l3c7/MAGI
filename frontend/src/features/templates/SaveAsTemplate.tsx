import { useQuery } from '@tanstack/react-query';
import { queryKeys } from '../../api/keys';
import { sessionsApi } from '../../api/resources';
import type { ChatSession } from '../../api/types';
import { TemplateDialog } from './TemplateDialog';

/** "Salva come modello": a new template that starts from what the session has now. */
export function SaveAsTemplate({
  session,
  onClose,
}: {
  session: ChatSession;
  onClose: () => void;
}) {
  const selection = useQuery({
    queryKey: queryKeys.sessionCollections(session.id),
    queryFn: ({ signal }) => sessionsApi.collections(session.id, { signal }),
    retry: false,
  });
  const sources = useQuery({
    queryKey: queryKeys.sources(session.id),
    queryFn: ({ signal }) => sessionsApi.sources(session.id, { signal }),
    retry: false,
  });
  // The form takes its values once: wait for both.
  if (selection.isPending || sources.isPending) return null;
  return (
    <TemplateDialog
      initial={{
        name: session.title.slice(0, 100),
        instructions: session.instructions ?? '',
        collection_ids: selection.data?.collection_ids ?? [],
        pinned_documents: (sources.data ?? [])
          .filter((s) => s.state === 'pinned' && !s.deleted)
          .map((s) => ({ document_id: s.document_id, title: s.title })),
        provider_id: session.provider,
        model: session.model,
        model_knowledge: session.model_knowledge ?? null,
        suggestions_enabled: session.suggestions_enabled ?? null,
      }}
      onClose={onClose}
    />
  );
}
