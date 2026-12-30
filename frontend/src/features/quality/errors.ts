import { ErrorCode, isApiError } from '../../api/errors';
import { type StringKey } from '../../i18n';
import { apiErrorMessage } from '../../lib/errorText';
import { apiErrorText } from '../sessions/errors';

export const QUALITY_ERROR_CODES: Record<string, StringKey> = {
  expected_document_not_shared: 'quality.errors.expected_document_not_shared',
  collection_not_found: 'quality.errors.collection_not_found',
  invalid_case: 'quality.errors.invalid_case',
  invalid_yaml: 'quality.errors.invalid_yaml',
  no_cases: 'quality.errors.no_cases',
  invalid_date: 'quality.errors.invalid_date',
  run_in_progress: 'quality.errors.run_in_progress',
  judge_not_configured: 'quality.errors.judge_not_configured',
  answer_model_required: 'quality.errors.answer_model_required',
  model_not_used: 'quality.errors.model_not_used',
  eval_case_not_found: 'quality.errors.eval_case_not_found',
  eval_run_not_found: 'quality.errors.eval_run_not_found',
  feedback_not_found: 'quality.errors.feedback_not_found',
  incident_session: 'integrations.codes.incident_session',
  unknown_provider: 'quality.errors.unknown_provider',
  payload_too_large: 'quality.errors.payload_too_large',
  unsupported_media_type: 'quality.errors.unsupported_media_type',
  [ErrorCode.network]: 'sessions.errors.network',
};

/** Interface text for a failure of the feedback and evaluation routes. */
export function qualityErrorText(error: unknown): string {
  if (
    isApiError(error) &&
    !(error.code in QUALITY_ERROR_CODES) &&
    error.status !== 404 &&
    error.status !== 403
  ) {
    return apiErrorText(error);
  }
  return apiErrorMessage(error, {
    codes: QUALITY_ERROR_CODES,
    notFound: 'quality.errors.notFound',
    forbidden: 'quality.errors.forbidden',
  });
}
