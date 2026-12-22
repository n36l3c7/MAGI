import { ErrorCode, isApiError, type ApiError } from '../../api/errors';
import { t, type StringKey } from '../../i18n';
import { apiErrorMessage } from '../../lib/errorText';

/** Backend error codes of the sessions, sources and collections routes, with their text. */
const CODE_MESSAGES: Record<string, StringKey> = {
  [ErrorCode.streamInProgress]: 'sessions.errors.streamInProgress',
  [ErrorCode.tooManyStreams]: 'sessions.errors.tooManyStreams',
  [ErrorCode.permissionDenied]: 'sessions.errors.permissionDenied',
  budget_exceeded: 'sessions.errors.budgetExceeded',
  floor_taken: 'sessions.errors.floorTaken',
  session_read_only: 'sessions.errors.readOnly',
  not_streaming: 'sessions.errors.notStreaming',
  draft_rate_limited: 'sessions.errors.draftRateLimited',
  user_not_found: 'sessions.errors.userNotFound',
  member_not_found: 'sessions.errors.memberNotFound',
  member_is_owner: 'sessions.errors.memberIsOwner',
  provider_unavailable: 'sessions.errors.providerUnavailable',
  provider_disabled: 'sessions.errors.providerUnavailable',
  provider_not_configured: 'sessions.errors.providerUnavailable',
  unknown_provider: 'sessions.errors.unknownProvider',
  invalid_model: 'sessions.errors.invalidModel',
  unknown_model: 'sessions.errors.unknownModel',
  session_archived: 'sessions.errors.sessionArchived',
  not_session_owner: 'sessions.errors.notOwner',
  personal_sources_require_acknowledgement: 'sessions.errors.acknowledgementRequired',
  personal_document_in_shared_session: 'sessions.errors.personalInShared',
  provider_not_allowed: 'sessions.errors.providerNotAllowed',
  pinned_limit_reached: 'sessions.errors.pinnedLimit',
  collection_archived: 'sessions.errors.collectionArchived',
  collection_not_found: 'sessions.errors.collectionNotFound',
  document_not_found: 'sessions.errors.documentNotFound',
  version_not_found: 'sessions.errors.versionNotFound',
  context_not_found: 'sessions.errors.contextNotFound',
  session_empty: 'sessions.errors.sessionEmpty',
  template_not_found: 'sessions.errors.templateNotFound',
  model_required: 'sessions.errors.modelRequired',
  pinned_document_not_shared: 'sessions.errors.pinNotShared',
  pinned_document_not_found: 'sessions.errors.documentNotFound',
  sharing_review_required: 'resources.errors.sharingReviewRequired',
  sources_no_longer_available: 'sessions.errors.sourcesGone',
  collection_too_open: 'sessions.errors.collectionTooOpen',
  transcript_too_large: 'sessions.errors.transcriptTooLarge',
  [ErrorCode.network]: 'sessions.errors.network',
};

/** Clear Italian text for any failure of a sessions request. */
export function apiErrorText(error: unknown): string {
  return apiErrorMessage(error, {
    codes: CODE_MESSAGES,
    notFound: 'sessions.errors.notFound',
    forbidden: 'sessions.errors.permissionDenied',
    extra: (e) => (e.status === 0 ? 'sessions.errors.network' : null),
  });
}

/** Text of an `error` event of the answer stream (or of a failed message saved by the server). */
export function streamErrorText(kind: string | null | undefined): string {
  switch (kind) {
    case 'auth':
      return t('sessions.streamErrors.auth');
    case 'rate_limit':
      return t('sessions.streamErrors.rate_limit');
    case 'unavailable':
      return t('sessions.streamErrors.unavailable');
    case 'bad_request':
      return t('sessions.streamErrors.bad_request');
    case 'at_field':
      return t('sessions.streamErrors.at_field');
    case 'interrupted':
      return t('sessions.streamErrors.interrupted');
    case 'unknown':
      return t('sessions.streamErrors.unknown');
    default:
      return t('sessions.streamErrors.internal');
  }
}

export function isCode(error: unknown, code: string): error is ApiError {
  return isApiError(error) && error.code === code;
}
