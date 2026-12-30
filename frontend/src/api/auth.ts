import { useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query';
import { useCallback, useMemo } from 'react';
import { api } from './client';
import { ErrorCode, isApiError } from './errors';
import { queryKeys } from './keys';
import type {
  AnswerLanguage,
  BootstrapRequest,
  BootstrapResponse,
  BootstrapState,
  LoginRequest,
  LoginResponse,
  Me,
  MfaEnrollResponse,
  RecoveryCodesResponse,
  SecondFactor,
  SessionStateResponse,
  SessionStatus,
} from './types';

export const ANONYMOUS: SessionStatus = { kind: 'anonymous' };

let lastCheckMs: number | null = null;

/** How long the last successful session check took, for the start screen. */
export const sessionCheckDuration = (): number | null => lastCheckMs;

/**
 * Reads `/auth/me` and folds the outcomes into a SessionStatus: 401 means anonymous, a
 * 403 `mfa_verification_required` means the second factor is still due.
 */
export async function fetchSessionStatus(signal?: AbortSignal): Promise<SessionStatus> {
  const start = performance.now();
  try {
    const me = await api.get<Me>('/auth/me', undefined, {
      silent: true,
      ...(signal ? { signal } : {}),
    });
    lastCheckMs = Math.round(performance.now() - start);
    return { kind: 'authenticated', me };
  } catch (error) {
    if (isApiError(error)) {
      if (error.status === 401) return ANONYMOUS;
      if (error.status === 403 && error.code === ErrorCode.mfaVerificationRequired) {
        return { kind: 'mfa_pending' };
      }
    }
    throw error;
  }
}

export function useSessionStatus() {
  return useQuery({
    queryKey: queryKeys.session,
    queryFn: ({ signal }) => fetchSessionStatus(signal),
    staleTime: 60_000,
    retry: false,
    refetchOnWindowFocus: true,
  });
}

/**
 * Whether the first administrator is still to be made. Asked once per load, and only when
 * `enabled` (anonymous visitors). A failure reads as "not needed": it never blocks sign-in.
 */
export function useBootstrapState(enabled: boolean) {
  return useQuery({
    queryKey: queryKeys.bootstrap,
    queryFn: () => authApi.bootstrapState().catch((): BootstrapState => ({ needed: false })),
    enabled,
    staleTime: Infinity,
    gcTime: Infinity,
    retry: false,
    refetchOnReconnect: false,
  });
}

/** The authenticated user, or null. Use inside routes behind the auth guard. */
export function useMe(): Me | null {
  const { data } = useSessionStatus();
  return data?.kind === 'authenticated' ? data.me : null;
}

export function hasPermission(me: Me | null, permission: string): boolean {
  return me?.permissions.includes(permission) ?? false;
}

export function hasAnyPermission(me: Me | null, permissions: readonly string[]): boolean {
  return permissions.length === 0 || permissions.some((p) => hasPermission(me, p));
}

export function usePermissions() {
  const me = useMe();
  return useMemo(
    () => ({
      me,
      has: (permission: string) => hasPermission(me, permission),
      hasAny: (permissions: readonly string[]) => hasAnyPermission(me, permissions),
    }),
    [me],
  );
}

/** Drops everything cached for the user (private data) and marks the session as anonymous. */
export function resetToAnonymous(queryClient: QueryClient): void {
  // Not `clear()`: mounted observers of the session query must keep their query object.
  const isPrivate = (query: { queryKey: readonly unknown[] }) => query.queryKey[0] !== 'auth';
  // Stop in-flight requests first so none of them writes private data back after the reset.
  void queryClient.cancelQueries({ predicate: isPrivate });
  queryClient.removeQueries({ predicate: isPrivate });
  queryClient.getMutationCache().clear();
  queryClient.setQueryData<SessionStatus>(queryKeys.session, ANONYMOUS);
}

/**
 * Removes everything cached except the session itself. The route guard calls it once the
 * signed-in pages are off screen: until then they can create their queries again.
 */
export function dropPrivateQueries(queryClient: QueryClient): void {
  const isPrivate = (query: { queryKey: readonly unknown[] }) => query.queryKey[0] !== 'auth';
  void queryClient.cancelQueries({ predicate: isPrivate });
  queryClient.removeQueries({ predicate: isPrivate });
}

/**
 * Authentication calls. They are plain functions, not mutations: a mutation would keep
 * its variables (the passwords) in the cache. Secrets live only in the call.
 */
export const authApi = {
  bootstrapState: () => api.get<BootstrapState>('/auth/bootstrap', undefined, { silent: true }),
  /** Creates the first administrator. It opens no session. */
  createFirstAdmin: (body: BootstrapRequest) =>
    api.post<BootstrapResponse>('/auth/bootstrap', body, { silent: true }),
  login: (username: string, password: string) =>
    api.post<LoginResponse>('/auth/login', {
      username,
      password,
      transport: 'cookie',
    } satisfies LoginRequest),
  verifyMfa: (factor: SecondFactor) => api.post<LoginResponse>('/auth/mfa/verify', factor),
  logout: () => api.post<void>('/auth/logout', undefined, { silent: true }),
  changePassword: (currentPassword: string, newPassword: string) =>
    api.post<SessionStateResponse>('/auth/password', {
      current_password: currentPassword,
      new_password: newPassword,
    }),
  enrollMfa: (password: string) => api.post<MfaEnrollResponse>('/auth/mfa/enroll', { password }),
  confirmMfa: (code: string) => api.post<RecoveryCodesResponse>('/auth/mfa/confirm', { code }),
  disableMfa: (password: string, factor: SecondFactor) =>
    api.post<SessionStateResponse>('/auth/mfa/disable', { password, ...factor }),
  regenerateRecoveryCodes: (password: string, code: string) =>
    api.post<RecoveryCodesResponse>('/auth/mfa/recovery-codes', { password, code }),
  /** The answer is the same whether or not the account exists. */
  requestRecovery: (username: string) =>
    api.post<unknown>('/auth/recovery', { username }, { silent: true }),
  checkRecovery: (token: string) =>
    api.post<unknown>('/auth/recovery/check', { token }, { silent: true }),
  completeRecovery: (token: string, newPassword: string) =>
    api.post<void>(
      '/auth/recovery/complete',
      { token, new_password: newPassword },
      { silent: true },
    ),
  /** Null removes the address. */
  setEmail: (email: string | null, currentPassword: string) =>
    api.patch<unknown>('/auth/me', { email, current_password: currentPassword }),
  /** Null: follow the instance setting. */
  setPreferences: (answerLanguage: AnswerLanguage | null) =>
    api.put<void>('/auth/me/preferences', { answer_language: answerLanguage }),
  /** An empty string clears them. */
  setInstructions: (instructions: string) =>
    api.put<void>('/auth/me/instructions', { instructions }),
};

/** Auth actions bound to the query cache: each one refreshes the session status. */
export function useAuthActions() {
  const queryClient = useQueryClient();
  const refresh = useCallback(
    () => queryClient.invalidateQueries({ queryKey: queryKeys.session }),
    [queryClient],
  );

  return useMemo(
    () => ({
      async login(username: string, password: string) {
        const result = await authApi.login(username, password);
        // A new login must not see data cached for a previous user.
        queryClient.removeQueries({ predicate: (q) => q.queryKey[0] !== 'auth' });
        await refresh();
        return result;
      },
      async verifyMfa(factor: SecondFactor) {
        const result = await authApi.verifyMfa(factor);
        await refresh();
        return result;
      },
      async logout() {
        try {
          await authApi.logout();
        } finally {
          resetToAnonymous(queryClient);
        }
      },
      async changePassword(currentPassword: string, newPassword: string) {
        const result = await authApi.changePassword(currentPassword, newPassword);
        await refresh();
        return result;
      },
      async changeEmail(email: string | null, currentPassword: string) {
        await authApi.setEmail(email, currentPassword);
        await refresh();
      },
      enrollMfa: authApi.enrollMfa,
      // No refresh here: the recovery codes are shown once, and a refreshed session could
      // move the user away from the page before they are saved. Call `refresh()` afterwards.
      confirmMfa: authApi.confirmMfa,
      async disableMfa(password: string, factor: SecondFactor) {
        const result = await authApi.disableMfa(password, factor);
        await refresh();
        return result;
      },
      regenerateRecoveryCodes: authApi.regenerateRecoveryCodes,
      refresh,
    }),
    [queryClient, refresh],
  );
}
