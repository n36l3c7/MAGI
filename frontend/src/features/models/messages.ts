import { ErrorCode } from '../../api/errors';
import { type StringKey } from '../../i18n';
import { apiErrorMessage } from '../../lib/errorText';

export const MODEL_ERROR_CODES: Record<string, StringKey> = {
  [ErrorCode.invalidSettings]: 'models.errors.invalidSettings',
  [ErrorCode.invalidProviderCredentials]: 'models.errors.invalidCredentials',
  [ErrorCode.permissionDenied]: 'models.errors.destination',
  [ErrorCode.network]: 'common.networkError',
  provider_not_found: 'models.errors.notFound',
  invalid_model: 'models.errors.invalidModel',
  model_check_failed: 'models.errors.checkFailed',
  model_exists: 'models.errors.modelExists',
  budget_exceeded: 'models.errors.budgetExceeded',
  model_not_found: 'models.errors.modelNotFound',
  provider_unavailable: 'models.errors.providerUnavailable',
  base_url_not_allowed: 'models.errors.baseUrlNotAllowed',
};

/** A localised message for any failure of this page. Never echoes what was submitted. */
export function modelsErrorMessage(error: unknown): string {
  return apiErrorMessage(error, {
    codes: MODEL_ERROR_CODES,
    notFound: 'models.errors.notFound',
    forbidden: 'models.errors.forbidden',
    extra: (e) => (e.code === ErrorCode.validation ? 'models.errors.validation' : null),
  });
}
