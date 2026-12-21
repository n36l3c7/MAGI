import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import { queryKeys } from '../../api/keys';
import { sessionsApi } from '../../api/resources';
import type { ChatSession, SourceState } from '../../api/types';
import { useToast, type MenuItem } from '../../components';
import { t } from '../../i18n';
import { apiErrorText } from './errors';
import { resourceDocumentPath } from './links';

export interface SourceRef {
  documentId: string;
  title: string;
  state: SourceState | null;
  deleted?: boolean;
  /** Latest version cited in this session, if any. */
  version?: number | undefined;
}

/** Pin and exclude, with the same refresh and error toast wherever they are offered. */
export function useSourceChange(session: ChatSession) {
  const queryClient = useQueryClient();
  const toast = useToast();
  return useMutation({
    mutationFn: ({ documentId, state }: { documentId: string; state: SourceState | 'none' }) =>
      sessionsApi.setSource(session.id, documentId, state),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: queryKeys.sources(session.id) }),
    onError: (error) => toast.show(apiErrorText(error)),
  });
}

/**
 * Menu of one source (card, row or citation): read the cited version, open the document in
 * Risorse, and, for the author of the session, pin and exclude.
 */
export function useSourceItems(
  session: ChatSession,
  onReader: (target: { documentId: string; version: number }) => void,
) {
  const navigate = useNavigate();
  const change = useSourceChange(session);
  return (source: SourceRef): MenuItem[] => {
    const items: MenuItem[] = [];
    if (source.version !== undefined) {
      const version = source.version;
      items.push({
        id: 'read',
        label: t('sessions.sources.open', { number: version }),
        onSelect: () => onReader({ documentId: source.documentId, version }),
      });
    }
    items.push({
      id: 'document',
      label: t('sessions.menu.openDocument'),
      disabled: source.deleted,
      onSelect: () => void navigate(resourceDocumentPath(source.documentId)),
    });
    if (session.owned) {
      items.push(
        {
          id: 'pin',
          label: t(source.state === 'pinned' ? 'sessions.sources.unpin' : 'sessions.sources.pin'),
          separated: true,
          onSelect: () =>
            change.mutate({
              documentId: source.documentId,
              state: source.state === 'pinned' ? 'none' : 'pinned',
            }),
        },
        {
          id: 'exclude',
          label: t(
            source.state === 'excluded' ? 'sessions.sources.include' : 'sessions.sources.exclude',
          ),
          onSelect: () =>
            change.mutate({
              documentId: source.documentId,
              state: source.state === 'excluded' ? 'none' : 'excluded',
            }),
        },
      );
    }
    return items;
  };
}
