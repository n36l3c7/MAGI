import { useQuery } from '@tanstack/react-query';
import { queryKeys } from '../../../api/keys';
import { labelsApi } from '../../../api/resources';

/** The caller's own labels. */
export function useSessionLabels() {
  return useQuery({
    queryKey: queryKeys.sessionLabels,
    queryFn: ({ signal }) => labelsApi.list({ signal }),
  });
}

/** Longest label name the server takes. */
export const LABEL_MAX = 50;
