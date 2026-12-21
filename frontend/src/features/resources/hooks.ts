import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useCallback } from 'react';
import { queryKeys } from '../../api/keys';
import { documentsApi, providersApi } from '../../api/resources';
import type { Uuid } from '../../api/types';
import { collectionsApi } from '../../api/resources';

export function useCollections() {
  return useQuery({
    queryKey: queryKeys.collections,
    queryFn: ({ signal }) => collectionsApi.list({ signal }),
  });
}

/**
 * Provider names. The provider list needs `sessions.use`: when it is refused the ids are
 * shown as they are, which is enough for the tags and the matrices.
 */
export function useProviderNames() {
  const query = useQuery({
    queryKey: queryKeys.providers,
    queryFn: ({ signal }) => providersApi.list({ signal }),
    retry: false,
  });
  const providers = query.data;
  const name = useCallback(
    (id: string) => providers?.find((p) => p.id === id)?.display_name ?? id,
    [providers],
  );
  return { providers, name, isLoading: query.isLoading, isError: query.isError };
}

export function useDocument(id: Uuid) {
  return useQuery({
    queryKey: queryKeys.document(id),
    queryFn: ({ signal }) => documentsApi.get(id, { signal }),
    retry: false,
  });
}

/** Marks every cached document list, detail and collection count as outdated. */
export function useInvalidateDocuments() {
  const client = useQueryClient();
  return useCallback(async () => {
    await Promise.all([
      client.invalidateQueries({ queryKey: queryKeys.documents }),
      client.invalidateQueries({ queryKey: queryKeys.collections }),
    ]);
  }, [client]);
}
