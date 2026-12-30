import { isApiError, type ApiError } from '../api/errors';
import { t, type StringKey } from '../i18n';

/** Codes any route may answer with; a section's own table wins over these. */
export const COMMON_ERROR_CODES: Record<string, StringKey> = {
  csrf_header_required: 'common.csrfError',
};

interface ErrorTextRules {
  /** Backend error code to the interface message that explains it. */
  codes: Record<string, StringKey>;
  /** Messages for a 404 and a 403 that carry no known code. */
  notFound: StringKey;
  forbidden: StringKey;
  /** Section-specific fallbacks (status codes, validation) tried after the code table. */
  extra?: (error: ApiError) => StringKey | null;
}

/**
 * A localised message for any failure of a request: the code table first, then the
 * status fallbacks. The backend's English text is never shown.
 */
export function apiErrorMessage(error: unknown, rules: ErrorTextRules): string {
  if (isApiError(error)) {
    const key = rules.codes[error.code] ?? COMMON_ERROR_CODES[error.code];
    if (key) return t(key);
    if (error.status === 404) return t(rules.notFound);
    if (error.status === 403) return t(rules.forbidden);
    const extra = rules.extra?.(error);
    if (extra) return t(extra);
  }
  return t('common.unexpectedError');
}
