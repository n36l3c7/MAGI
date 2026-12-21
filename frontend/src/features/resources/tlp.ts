import { useQuery } from '@tanstack/react-query';
import { tlpApi, type TlpPolicy, type TlpReach } from '../../api/governance';
import { queryKeys } from '../../api/keys';
import type { ProviderLocality, Tlp } from '../../api/types';

/** The instance-wide TLP policy. Any signed-in user may read it (it explains exclusions). */
export function useTlpPolicy() {
  return useQuery({
    queryKey: queryKeys.tlpPolicy,
    queryFn: ({ signal }) => tlpApi.get({ signal }),
    retry: false,
    staleTime: 30_000,
  });
}

const REACH: Record<TlpReach, readonly ProviderLocality[]> = {
  local: ['local'],
  trusted: ['local', 'trusted'],
  any: ['local', 'trusted', 'external'],
};

/** The same rule as the server: may a provider of this locality read a document of this TLP? */
export function tlpAllows(
  policy: TlpPolicy | undefined,
  tlp: Tlp | string,
  locality: ProviderLocality | undefined,
): boolean {
  if (!policy || !locality) return true;
  const reach = (policy as Record<string, TlpReach | undefined>)[tlp];
  if (!reach) return true;
  return REACH[reach].includes(locality);
}
