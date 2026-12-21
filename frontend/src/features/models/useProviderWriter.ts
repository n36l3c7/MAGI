import { useQueryClient } from '@tanstack/react-query';
import { useCallback } from 'react';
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
  return useCallback(
    async (patch: ProviderPatch): Promise<Provider> => {
      const updated = await providersApi.update(providerId, patch);
      client.setQueryData<Provider[]>(queryKeys.providers, (list) =>
        list?.map((p) => (p.id === updated.id ? updated : p)),
      );
      void client.invalidateQueries({ queryKey: queryKeys.status });
      void client.invalidateQueries({ queryKey: queryKeys.providerModels(providerId) });
      return updated;
    },
    [client, providerId],
  );
}
