import type { ApiKey } from '../../api/apiKeys';
import { ErrorCode } from '../../api/errors';
import { t, type StringKey } from '../../i18n';
import { apiErrorMessage } from '../../lib/errorText';

export type KeyStatus = 'active' | 'revoked' | 'expired';

const DAY = 86_400_000;

export function keyStatus(key: ApiKey, now: number = Date.now()): KeyStatus {
  if (key.revoked_at) return 'revoked';
  if (new Date(key.expires_at).getTime() <= now) return 'expired';
  return 'active';
}

/** Whole days left, rounded up; 0 or less once expired. */
export function daysLeft(key: ApiKey, now: number = Date.now()): number {
  return Math.ceil((new Date(key.expires_at).getTime() - now) / DAY);
}

export const keyPrefix = (key: ApiKey): string => `magi_${key.public_id}…`;

/** "scade tra N giorni" / "scaduta"; nothing for a revoked key. */
export function expiryText(key: ApiKey, now: number = Date.now()): string {
  const status = keyStatus(key, now);
  if (status === 'revoked') return '';
  if (status === 'expired') return t('apiKeys.expires.expired');
  const days = Math.max(1, daysLeft(key, now));
  return days === 1 ? t('apiKeys.expires.one') : t('apiKeys.expires.days', { count: days });
}

/** Permissions a key may carry, out of the ones the owner holds. */
export function allowedScopes(
  permissions: readonly string[],
  forbidden: readonly string[],
): string[] {
  return permissions.filter((p) => !forbidden.includes(p)).sort();
}

export const KEY_ERROR_CODES: Record<string, StringKey> = {
  invalid_password: 'apiKeys.errors.invalid_password',
  mfa_code_required: 'apiKeys.errors.mfa_code_required',
  invalid_mfa_code: 'apiKeys.errors.invalid_mfa_code',
  too_many_keys: 'apiKeys.errors.too_many_keys',
  invalid_expiry: 'apiKeys.errors.invalid_expiry',
  invalid_scope: 'apiKeys.errors.invalid_scope',
  api_key_not_found: 'apiKeys.errors.notFound',
  user_not_found: 'apiKeys.errors.userNotFound',
  too_many_requests: 'apiKeys.errors.too_many_requests',
  not_allowed_with_api_key: 'apiKeys.errors.not_allowed_with_api_key',
  [ErrorCode.notAuthenticated]: 'apiKeys.errors.not_authenticated',
  [ErrorCode.permissionDenied]: 'apiKeys.errors.forbidden',
  [ErrorCode.insufficientPrivilege]: 'apiKeys.errors.insufficient_privilege',
  [ErrorCode.network]: 'common.networkError',
};

/** Interface text for a failure of the key routes. */
export function keysErrorText(error: unknown): string {
  return apiErrorMessage(error, {
    codes: KEY_ERROR_CODES,
    notFound: 'apiKeys.errors.notFound',
    forbidden: 'apiKeys.errors.forbidden',
    extra: (e) =>
      e.status === 422 || e.code === ErrorCode.validation ? 'apiKeys.errors.validation' : null,
  });
}
