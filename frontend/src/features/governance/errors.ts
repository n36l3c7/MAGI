import { ErrorCode, isApiError } from '../../api/errors';
import { type StringKey } from '../../i18n';
import { apiErrorMessage } from '../../lib/errorText';

const CODES: Record<string, StringKey> = {
  [ErrorCode.invalidSettings]: 'governance.errors.invalidSettings',
  [ErrorCode.network]: 'common.networkError',
  invalid_date: 'governance.errors.invalidDate',
  unknown_provider: 'governance.errors.unknownProvider',
  locality_not_local: 'governance.errors.localityNotLocal',
  duplicate_entry: 'governance.errors.duplicate',
  unknown_setting: 'governance.errors.unknownSetting',
};

/** Italian text for a failure of the usage, settings, prices and TLP routes. */
export function governanceErrorText(error: unknown): string {
  return apiErrorMessage(error, {
    codes: CODES,
    notFound: 'governance.errors.notFound',
    forbidden: 'governance.errors.forbidden',
    extra: (e) => (e.code === ErrorCode.validation ? 'governance.errors.validation' : null),
  });
}

export const isValidation = (error: unknown) =>
  isApiError(error) &&
  (error.code === ErrorCode.validation || error.code === ErrorCode.invalidSettings);

/** Puts text on the clipboard; false when the browser refuses. */
export async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}
