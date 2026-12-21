import { useQuery } from '@tanstack/react-query';
import { queryKeys } from '../../api/keys';
import { collectionsApi, providersApi, sessionsApi } from '../../api/resources';
import type { Message, Provider, Uuid } from '../../api/types';

export const MESSAGE_PAGE = 200;

/** Every message of a session (the API pages at 200). */
export function useMessages(sessionId: Uuid) {
  return useQuery({
    queryKey: queryKeys.messages(sessionId, { limit: MESSAGE_PAGE }),
    queryFn: async ({ signal }) => {
      const all: Message[] = [];
      for (let offset = 0; ; offset += MESSAGE_PAGE) {
        const page = await sessionsApi.messages(
          sessionId,
          { limit: MESSAGE_PAGE, offset },
          { signal },
        );
        all.push(...page.items);
        if (all.length >= page.total || page.items.length === 0) return all;
      }
    },
  });
}

export function useChatSession(sessionId: Uuid) {
  return useQuery({
    queryKey: queryKeys.chatSession(sessionId),
    queryFn: ({ signal }) => sessionsApi.get(sessionId, { signal }),
  });
}

export function useSources(sessionId: Uuid, enabled = true) {
  return useQuery({
    queryKey: queryKeys.sources(sessionId),
    queryFn: ({ signal }) => sessionsApi.sources(sessionId, { signal }),
    enabled,
  });
}

export function useCollections() {
  return useQuery({
    queryKey: queryKeys.collections,
    queryFn: ({ signal }) => collectionsApi.list({ signal }),
  });
}

/** Providers a session can use: enabled and configured. */
export function useUsableProviders() {
  return useQuery({
    queryKey: queryKeys.providers,
    queryFn: ({ signal }) => providersApi.list({ signal }),
    select: (providers: Provider[]) => providers.filter((p) => p.enabled && p.configured),
  });
}

export function useProviderModels(providerId: string | null) {
  return useQuery({
    queryKey: queryKeys.providerModels(providerId ?? ''),
    queryFn: ({ signal }) => providersApi.models(providerId ?? '', { signal }),
    enabled: Boolean(providerId),
    retry: false,
  });
}
