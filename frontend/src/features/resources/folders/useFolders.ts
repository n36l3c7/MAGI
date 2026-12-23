import { useQuery } from '@tanstack/react-query';
import { queryKeys } from '../../../api/keys';
import { foldersApi } from '../../../api/resources';
import type { Uuid } from '../../../api/types';

/** Every folder of one collection. Nothing is asked while no collection is chosen. */
export function useFolders(collectionId: Uuid | null) {
  return useQuery({
    queryKey: queryKeys.folders(collectionId ?? ''),
    queryFn: ({ signal }) => foldersApi.list(collectionId!, { signal }),
    enabled: collectionId !== null,
    retry: false,
  });
}
