import { ErrorCode, isApiError } from '../../api/errors';
import { t } from '../../i18n';

/** Message for a failure that has no screen-specific meaning. */
export function genericErrorMessage(error: unknown): string {
  if (isApiError(error)) {
    if (error.code === ErrorCode.network || error.status === 0) return t('common.networkError');
    if (error.status === 403 && error.code === ErrorCode.permissionDenied)
      return t('common.forbidden');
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
