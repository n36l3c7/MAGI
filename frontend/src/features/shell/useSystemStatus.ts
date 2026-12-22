import { useQuery } from '@tanstack/react-query';
import { queryKeys } from '../../api/keys';
import { statusApi } from '../../api/resources';
import type { SystemStatusResponse } from '../../api/types';
import { worstStatus, type StatusLevel } from '../../components';

export type ModuleId = 'casper' | 'melchior' | 'balthasar';

export const MODULE_IDS: readonly ModuleId[] = ['casper', 'melchior', 'balthasar'];

export interface ModuleStatus {
  id: ModuleId;
  status: StatusLevel;
}

export interface SystemStatus {
  modules: ModuleStatus[];
  /** Single verdict: the worst of the modules (unknown when the call failed). */
  verdict: StatusLevel;
  isLoading: boolean;
}

/** Same interval for the sidebar and the Stato page: they share one query. */
export const STATUS_REFRESH_MS = 30_000;

/**
 * The one status query (`GET /status`). The sidebar and the Stato page both read it;
 * polling pauses while the tab is hidden. The console view turns `poll` off and counts
 * down on its own.
 */
export function useStatusQuery({ poll = true }: { poll?: boolean } = {}) {
  return useQuery({
    queryKey: queryKeys.status,
    queryFn: ({ signal }) => statusApi.get({ signal }),
    refetchInterval: poll ? STATUS_REFRESH_MS : false,
    refetchIntervalInBackground: false,
    retry: false,
    staleTime: STATUS_REFRESH_MS / 2,
  });
}

/** The state shown for a module: unknown whenever no answer is available. */
export function moduleLevel(data: SystemStatusResponse | undefined, id: ModuleId): StatusLevel {
  return data ? data[id].status : 'unknown';
}

/** The status of the three modules for the sidebar hexagons. */
export function useSystemStatus(): SystemStatus {
  const query = useStatusQuery();
  const modules: ModuleStatus[] = MODULE_IDS.map((id) => ({
    id,
    status: moduleLevel(query.data, id),
  }));
  return {
    modules,
    verdict: query.data ? query.data.verdict : worstStatus(modules.map((m) => m.status)),
    isLoading: query.isPending,
  };
}
