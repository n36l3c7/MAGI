import { QueryClient, QueryClientProvider, useQueryClient } from '@tanstack/react-query';
import { useEffect, useState, type ReactNode } from 'react';
import { resetToAnonymous } from '../api/auth';
import { subscribeApiEvents } from '../api/events';
import { ErrorCode, isApiError } from '../api/errors';
import { queryKeys } from '../api/keys';
import type { SessionStatus } from '../api/types';
import { ToastProvider } from '../components';
import { BootEnabledContext } from './bootContext';

export function createQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 30_000,
        refetchOnWindowFocus: false,
        retry: (failureCount, error) => {
          // 4xx answers are final; only transient failures are retried.
          if (isApiError(error) && error.status >= 400 && error.status < 500) return false;
          return failureCount < 2;
        },
      },
    },
  });
}

/**
 * The one place that reacts to session events raised by the API client: an expired
 * session clears every cached private value; a restriction refreshes the session so the
 * route guards move the user to the matching step.
 */
function ApiEventBridge() {
  const queryClient = useQueryClient();
  useEffect(
    () =>
      subscribeApiEvents((event) => {
        if (event.type === 'unauthenticated') {
          resetToAnonymous(queryClient);
        } else if (event.code === ErrorCode.mfaVerificationRequired) {
          queryClient.setQueryData<SessionStatus>(queryKeys.session, { kind: 'mfa_pending' });
        } else {
          void queryClient.invalidateQueries({ queryKey: queryKeys.session });
        }
      }),
    [queryClient],
  );
  return null;
}

export function AppProviders({
  children,
  client,
  boot = true,
}: {
  children: ReactNode;
  client?: QueryClient;
  /** Show the start sequence after sign-in. */
  boot?: boolean;
}) {
  const [queryClient] = useState(() => client ?? createQueryClient());
  return (
    <QueryClientProvider client={queryClient}>
      <ApiEventBridge />
      <BootEnabledContext.Provider value={boot}>
        <ToastProvider>{children}</ToastProvider>
      </BootEnabledContext.Provider>
    </QueryClientProvider>
  );
}
