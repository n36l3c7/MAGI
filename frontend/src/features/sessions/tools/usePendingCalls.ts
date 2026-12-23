import { useQuery } from '@tanstack/react-query';
import { useMemo } from 'react';
import { usePermissions } from '../../../api/auth';
import { queryKeys } from '../../../api/keys';
import { toolsApi } from '../../../api/tools';
import { PERMISSIONS, type Uuid } from '../../../api/types';
import { t } from '../../../i18n';

const POLL_MS = 15_000;

/** The label of the badge of each session where something waits for the caller. */
export function usePendingBadges(): ReadonlyMap<Uuid, string> {
  const { has } = usePermissions();
  const query = useQuery({
    queryKey: queryKeys.pendingCalls,
    queryFn: ({ signal }) => toolsApi.pending({ signal }),
    enabled: has(PERMISSIONS.sessionsUse),
    refetchInterval: POLL_MS,
    retry: false,
  });
  return useMemo(() => {
    const badges = new Map<Uuid, string>();
    for (const item of query.data?.items ?? []) {
      const confirmation = item.call.kind === 'write';
      // A confirmation says more than a question: it wins.
      if (confirmation || !badges.has(item.session_id)) {
        badges.set(
          item.session_id,
          t(confirmation ? 'tools.confirm.badge' : 'tools.question.badge'),
        );
      }
    }
    return badges;
  }, [query.data]);
}
