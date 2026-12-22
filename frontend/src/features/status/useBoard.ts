import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useCallback, useMemo, useState } from 'react';
import { usePermissions } from '../../api/auth';
import { queryKeys } from '../../api/keys';
import { providersApi } from '../../api/resources';
import { PERMISSIONS } from '../../api/types';
import { useToast, type MenuItem } from '../../components';
import { t } from '../../i18n';
import { STATUS_REFRESH_MS, useStatusQuery } from '../shell/useSystemStatus';
import { buildBoard, levelWord, type ProviderCell } from './board';

/** The status query turned into the model the drawings and the cards read. */
export function useBoard({
  providerFallback = false,
  poll = true,
}: { providerFallback?: boolean; poll?: boolean } = {}) {
  const query = useStatusQuery({ poll });
  const { has } = usePermissions();
  const data = query.data;
  // Members without details still see their providers when the page may list them.
  const needList = providerFallback && has(PERMISSIONS.sessionsUse) && !!data && !data.detailed;
  const providerQuery = useQuery({
    queryKey: queryKeys.providers,
    queryFn: ({ signal }) => providersApi.list({ signal }),
    enabled: needList,
    refetchInterval: poll ? STATUS_REFRESH_MS : false,
    retry: false,
  });
  const model = useMemo(
    () =>
      buildBoard({
        data,
        query: query.isError ? 'error' : data ? 'success' : 'pending',
        ...(needList && providerQuery.data ? { providerList: providerQuery.data } : {}),
      }),
    [data, query.isError, needList, providerQuery.data],
  );
  return { query, model };
}

/** Refresh now: the same invalidation the button and the `r` shortcut use. */
export function useRefresh() {
  const queryClient = useQueryClient();
  const [refreshing, setRefreshing] = useState(false);
  const refresh = useCallback(async () => {
    setRefreshing(true);
    try {
      await queryClient.invalidateQueries({ queryKey: queryKeys.status });
    } finally {
      setRefreshing(false);
    }
  }, [queryClient]);
  return { refresh, refreshing };
}

/** Context-menu rows for a provider: details (the Modelli page) and, when allowed, a test. */
export function useProviderMenu(goToModels: (() => void) | null) {
  const { has } = usePermissions();
  const client = useQueryClient();
  const toast = useToast();
  const canTest = has(PERMISSIONS.providersManage);
  const test = useMutation({
    mutationFn: (cell: ProviderCell) => providersApi.test(cell.id),
    onSuccess: (result, cell) => {
      const state = levelWord(
        result.status === 'ok'
          ? 'operational'
          : result.status === 'degraded'
            ? 'degraded'
            : result.status === 'down'
              ? 'down'
              : 'unknown',
      );
      toast.show(t('status.provider.testDone', { name: cell.name, state }));
      void client.invalidateQueries({ queryKey: queryKeys.providers });
      void client.invalidateQueries({ queryKey: queryKeys.status });
    },
    onError: (_error, cell) => toast.show(t('status.provider.testFailed', { name: cell.name })),
  });
  return useCallback(
    (cell: ProviderCell): MenuItem[] => {
      const items: MenuItem[] = goToModels
        ? [{ id: 'details', label: t('status.provider.openDetails'), onSelect: goToModels }]
        : [];
      if (canTest && cell.configured) {
        items.push({
          id: 'test',
          label: test.isPending ? t('status.provider.testing') : t('status.provider.test'),
          disabled: test.isPending,
          onSelect: () => test.mutate(cell),
        });
      }
      return items;
    },
    [canTest, goToModels, test],
  );
}
