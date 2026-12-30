import { isApiError } from '../../api/errors';
import { dictionary, t } from '../../i18n';
import { apiErrorMessage } from '../../lib/errorText';

const CODES: Readonly<Record<string, string>> = dictionary.integrations.codes;

/** The interface text of a code of the integration; null when there is none. */
export function nikCodeLabel(code: string): string | null {
  const http = /^http_(\d{3})$/.exec(code);
  if (http) return t('integrations.codes.http', { status: http[1]! });
  return code !== 'http' && code !== 'other' && Object.hasOwn(CODES, code) ? CODES[code]! : null;
}

export const nikCodeText = (code: string): string =>
  nikCodeLabel(code) ?? t('integrations.codes.other', { code });

export function nikErrorText(error: unknown): string {
  if (isApiError(error)) {
    const label = nikCodeLabel(error.code);
    if (label) return label;
  }
  return apiErrorMessage(error, {
    codes: {},
    notFound: 'integrations.codes.integration_not_found',
    forbidden: 'integrations.codes.permission_denied',
  });
}
