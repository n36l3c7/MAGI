import { ErrorCode, isApiError } from '../../api/errors';
import { type StringKey } from '../../i18n';
import { apiErrorMessage } from '../../lib/errorText';

export const GOVERNANCE_ERROR_CODES: Record<string, StringKey> = {
  [ErrorCode.invalidSettings]: 'governance.errors.invalidSettings',
  [ErrorCode.network]: 'common.networkError',
  invalid_date: 'governance.errors.invalidDate',
  unknown_provider: 'governance.errors.unknownProvider',
  locality_not_local: 'governance.errors.localityNotLocal',
  duplicate_entry: 'governance.errors.duplicate',
  unknown_setting: 'governance.errors.unknownSetting',
  judge_incomplete: 'governance.errors.judgeIncomplete',
  not_a_write_tool: 'tools.errors.notWriteTool',
  tool_not_found: 'tools.errors.toolNotFound',
  not_a_read_tool: 'tools.errors.notReadTool',
  destructive_tool: 'tools.errors.destructiveTool',
  declared_destructive: 'tools.errors.declaredDestructive',
  operation_changed: 'integrations.codes.operation_changed',
  source_not_found: 'tools.errors.sourceNotFound',
  invalid_model: 'sessions.errors.invalidModel',
  unknown_model: 'sessions.errors.unknownModel',
  provider_unavailable: 'sessions.errors.providerUnavailable',
  provider_disabled: 'sessions.errors.providerUnavailable',
  provider_not_configured: 'sessions.errors.providerUnavailable',
};

/** Interface text for a failure of the usage, settings, prices and TLP routes. */
export function governanceErrorText(error: unknown): string {
  return apiErrorMessage(error, {
    codes: GOVERNANCE_ERROR_CODES,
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
