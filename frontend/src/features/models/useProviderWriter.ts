import { useQueryClient } from '@tanstack/react-query';
import { useCallback } from 'react';
import { useToast } from '../../components';
import { t } from '../../i18n';
import { queryKeys } from '../../api/keys';
import { providersApi } from '../../api/resources';
import type { Provider, ProviderPatch } from '../../api/types';

/**
 * Writes a provider change and refreshes what depends on it. The patch (which may carry a
 * key or a service account) goes straight to the API and is never stored: only the
 * answer, which has no secret in it, reaches the query cache.
 */
export function useProviderWriter(providerId: string) {
  const client = useQueryClient();
  const toast = useToast();
  return useCallback(
    async (patch: ProviderPatch): Promise<Provider> => {
      const before = client
        .getQueryData<Provider[]>(queryKeys.providers)
        ?.find((p) => p.id === providerId)?.locality;
      const updated = await providersApi.update(providerId, patch);
      // The server may move the locality by itself (a new address): say so.
      if (
        patch.locality === undefined &&
        before &&
        updated.locality &&
        updated.locality !== before
      ) {
        toast.show(t('governance.locality.resetNotice'));
      }
      client.setQueryData<Provider[]>(queryKeys.providers, (list) =>
        list?.map((p) => (p.id === updated.id ? updated : p)),
      );
      void client.invalidateQueries({ queryKey: queryKeys.status });
      void client.invalidateQueries({ queryKey: queryKeys.providerModels(providerId) });
      return updated;
    },
    [client, providerId, toast],
  );
}
