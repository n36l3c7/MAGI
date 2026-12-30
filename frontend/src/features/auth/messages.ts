import { ErrorCode, isApiError } from '../../api/errors';
import { t, type StringKey } from '../../i18n';
import { COMMON_ERROR_CODES } from '../../lib/errorText';

export const AUTH_ERROR_CODES: Record<string, StringKey> = {
  mfa_already_enabled: 'auth.enroll.alreadyEnabled',
  mfa_not_enabled: 'auth.errors.mfaNotEnabled',
  mfa_not_enrolling: 'auth.errors.mfaNotEnrolling',
  mfa_not_pending: 'auth.errors.mfaNotPending',
};

/** "Wait" for a 429, with the time when the server gave one. */
export function rateLimitMessage(error: unknown): string {
  const seconds = isApiError(error) ? Number(error.details?.['retry_after']) : Number.NaN;
  if (!(seconds > 0)) return t('common.tooManyRequests');
  return seconds < 90
    ? t('common.tooManyRequestsSeconds', { seconds: Math.ceil(seconds) })
    : t('common.tooManyRequestsMinutes', { minutes: Math.ceil(seconds / 60) });
}

/** Message for a failure that has no screen-specific meaning. */
export function genericErrorMessage(error: unknown): string {
  if (isApiError(error)) {
    if (error.code === ErrorCode.network || error.status === 0) return t('common.networkError');
    if (error.status === 403 && error.code === ErrorCode.permissionDenied)
      return t('common.forbidden');
    const key = AUTH_ERROR_CODES[error.code] ?? COMMON_ERROR_CODES[error.code];
    if (key) return t(key);
  }
  return t('common.unexpectedError');
}

/**
 * Sign-in failure. A wrong password, an unknown user and a locked account all read the
 * same, so the screen reveals nothing about which accounts exist.
 */
export function loginErrorMessage(error: unknown): string {
  if (isApiError(error)) {
    if (error.code === ErrorCode.network || error.status === 0 || error.status >= 500) {
      return t('auth.login.unavailable');
    }
    if ([400, 401, 403, 423, 429].includes(error.status)) return t('auth.login.invalid');
  }
  return t('auth.login.unavailable');
}
