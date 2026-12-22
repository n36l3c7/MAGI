import { ErrorCode } from '../../api/errors';
import { type StringKey } from '../../i18n';
import { apiErrorMessage } from '../../lib/errorText';

export const MODEL_ERROR_CODES: Record<string, StringKey> = {
  [ErrorCode.invalidSettings]: 'models.errors.invalidSettings',
  [ErrorCode.invalidCredentials]: 'models.errors.invalidCredentials',
  [ErrorCode.permissionDenied]: 'models.errors.destination',
  [ErrorCode.network]: 'common.networkError',
  provider_not_found: 'models.errors.notFound',
  base_url_not_allowed: 'models.errors.baseUrlNotAllowed',
};

/** A message in Italian for any failure of this page. Never echoes what was submitted. */
export function modelsErrorMessage(error: unknown): string {
  return apiErrorMessage(error, {
    codes: MODEL_ERROR_CODES,
    notFound: 'models.errors.notFound',
    forbidden: 'models.errors.forbidden',
    extra: (e) => (e.code === ErrorCode.validation ? 'models.errors.validation' : null),
  });
}
