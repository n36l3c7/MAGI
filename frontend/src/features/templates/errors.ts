import { apiErrorMessage } from '../../lib/errorText';
import type { StringKey } from '../../i18n';

export const TEMPLATE_ERROR_CODES: Record<string, StringKey> = {
  template_not_found: 'sessions.errors.templateNotFound',
  pinned_document_not_shared: 'sessions.errors.pinNotShared',
  pinned_document_not_found: 'sessions.errors.documentNotFound',
  pinned_limit_reached: 'sessions.errors.pinnedLimit',
  collection_not_found: 'sessions.errors.collectionNotFound',
  unknown_provider: 'sessions.errors.unknownProvider',
  unknown_model: 'sessions.errors.unknownModel',
  invalid_model: 'sessions.errors.invalidModel',
  provider_unavailable: 'sessions.errors.providerUnavailable',
  provider_disabled: 'sessions.errors.providerUnavailable',
  provider_not_configured: 'sessions.errors.providerUnavailable',
};

export function templateErrorText(error: unknown): string {
  return apiErrorMessage(error, {
    codes: TEMPLATE_ERROR_CODES,
    notFound: 'sessions.errors.templateNotFound',
    forbidden: 'sessions.errors.permissionDenied',
    extra: (e) => (e.status === 0 ? 'sessions.errors.network' : null),
  });
}
