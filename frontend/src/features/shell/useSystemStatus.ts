import { useQuery } from '@tanstack/react-query';
import { isApiReady } from '../../api/health';
import { isApiError } from '../../api/errors';
import { queryKeys } from '../../api/keys';
import { providersApi } from '../../api/resources';
import type { Provider } from '../../api/types';
import { worstStatus, type StatusLevel } from '../../components';

export type ModuleId = 'casper' | 'melchior' | 'balthasar';

export interface ModuleStatus {
  id: ModuleId;
  status: StatusLevel;
}

export interface SystemStatus {
  modules: ModuleStatus[];
  /** Single verdict: the worst of the modules. */
  verdict: StatusLevel;
  isLoading: boolean;
}

const REFRESH_MS = 30_000;

/** Balthasar: operational with at least one enabled, configured, healthy provider. */
export function balthasarStatus(providers: readonly Provider[]): StatusLevel {
  const usable = providers.filter((p) => p.enabled && p.configured);
  if (usable.length === 0) return 'down';
  if (usable.some((p) => p.health.status === 'ok')) return 'operational';
  return usable.some((p) => p.health.status === 'degraded') ? 'degraded' : 'down';
}

/**
 * The status of the three modules.
 *
 * TODO(status endpoint): until the backend exposes a single `/api/v1/status`, Casper comes
 * from `/health/ready`, Balthasar from the provider list, and Melchior is `unknown`.
 * Replace the body of this hook with one query; the return type stays the same.
 */
export function useSystemStatus(): SystemStatus {
  const casper = useQuery({
    queryKey: queryKeys.health,
    queryFn: ({ signal }) => isApiReady(signal),
    refetchInterval: REFRESH_MS,
    retry: false,
    staleTime: REFRESH_MS / 2,
  });
  const providers = useQuery({
    queryKey: queryKeys.providers,
    queryFn: ({ signal }) => providersApi.list({ signal }),
    refetchInterval: REFRESH_MS,
    retry: false,
    staleTime: REFRESH_MS / 2,
  });

  const casperStatus: StatusLevel = casper.isPending
    ? 'unknown'
    : casper.data
      ? 'operational'
      : 'down';

  let balthasar: StatusLevel = 'unknown';
  if (providers.data) balthasar = balthasarStatus(providers.data);
  else if (providers.isError) {
    // Without the permission to list providers the state is unknown, not "down".
    balthasar = isApiError(providers.error) && providers.error.status === 403 ? 'unknown' : 'down';
  }

  const modules: ModuleStatus[] = [
    { id: 'casper', status: casperStatus },
    { id: 'melchior', status: 'unknown' },
    { id: 'balthasar', status: balthasar },
  ];
  return {
    modules,
    verdict: worstStatus(modules.map((m) => m.status)),
    isLoading: casper.isPending || providers.isPending,
  };
}
