import { useQuery } from '@tanstack/react-query';
import { queryKeys } from '../../../api/keys';
import { toolsApi, type NikCall } from '../../../api/tools';
import type { Uuid } from '../../../api/types';

/** The largest page of the route. */
const PAGE = 200;

/** Every call to Nik of the session, oldest first: the counts of the filters need them all. */
export function useNikActivity(sessionId: Uuid) {
  return useQuery({
    queryKey: queryKeys.nikActivity(sessionId),
    queryFn: async ({ signal }) => {
      const all: NikCall[] = [];
      for (;;) {
        const page = await toolsApi.nikActivity(
          sessionId,
          { limit: PAGE, offset: all.length },
          { signal },
        );
        all.push(...page.items);
        if (all.length >= page.total || page.items.length === 0) return all;
      }
    },
  });
}
