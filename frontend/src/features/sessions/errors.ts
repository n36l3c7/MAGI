import { ErrorCode, isApiError, type ApiError } from '../../api/errors';
import { t, type StringKey } from '../../i18n';
import { apiErrorMessage } from '../../lib/errorText';

/** Backend error codes of the sessions, sources and collections routes, with their text. */
export const SESSION_ERROR_CODES: Record<string, StringKey> = {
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
  session_not_found: 'sessions.errors.notFound',
  message_not_found: 'sessions.errors.messageNotFound',
  draft_too_long: 'sessions.errors.draftTooLong',
  invalid_query: 'sessions.errors.invalidQuery',
  stop_not_allowed: 'sessions.errors.stopNotAllowed',
  too_many_live_streams: 'sessions.errors.tooManyLiveStreams',
  export_too_large: 'sessions.errors.exportTooLarge',
  unsupported_format: 'sessions.errors.unsupportedFormat',
  semantic_unavailable: 'sessions.errors.semanticUnavailable',
  not_last_turn: 'sessions.errors.notLastTurn',
  model_without_reasoning: 'sessions.errors.withoutReasoning',
  step_limit_above_default: 'sessions.errors.stepLimitAboveDefault',
  label_exists: 'sessions.errors.labelExists',
  too_many_labels: 'sessions.errors.tooManyLabels',
  label_not_found: 'sessions.errors.labelNotFound',
  attachment_tlp_blocked: 'sessions.errors.attachmentTlp',
  model_without_vision: 'sessions.errors.withoutVision',
  image_type_unsupported: 'sessions.errors.imageType',
  image_too_large: 'sessions.errors.imageTooLarge',
  too_many_images: 'sessions.errors.tooManyImages',
  attachment_not_found: 'sessions.errors.attachmentNotFound',
  attachment_sent: 'sessions.errors.attachmentSent',
  attachment_file_missing: 'sessions.errors.attachmentMissing',
  attachment_removal_not_allowed: 'sessions.errors.attachmentRemovalNotAllowed',
  attachment_removed: 'sessions.errors.attachmentRemoved',
  attachment_quota_exceeded: 'sessions.errors.attachmentQuota',
  too_many_uploads: 'sessions.errors.tooManyUploads',
  upload_timeout: 'sessions.errors.uploadTimeout',
  file_too_large: 'sessions.errors.fileTooLarge',
  invalid_upload: 'sessions.errors.invalidUpload',
  empty_file: 'sessions.errors.emptyFile',
  unsupported_file_type: 'sessions.errors.unsupportedFile',
  invalid_encoding: 'sessions.errors.invalidEncoding',
  image_invalid: 'sessions.errors.imageInvalid',
  invalid_tlp: 'sessions.errors.invalidTlp',
  tlp_too_low: 'sessions.errors.tlpTooLow',
  already_decided: 'tools.errors.alreadyDecided',
  arguments_changed: 'tools.errors.argumentsChanged',
  tool_call_not_found: 'tools.errors.callNotFound',
  unknown_option: 'tools.errors.unknownOption',
  approval_not_found: 'tools.errors.approvalNotFound',
  nothing_to_continue: 'tools.errors.nothingToContinue',
  step_not_found: 'tools.errors.stepNotFound',
  answer_withheld: 'tools.errors.answerWithheld',
  destructive_tool: 'tools.errors.destructiveTool',
  tool_call_withheld: 'tools.errors.toolCallWithheld',
  [ErrorCode.network]: 'sessions.errors.network',
};

/** Clear interface text for any failure of a sessions request. */
export function apiErrorText(error: unknown): string {
  return apiErrorMessage(error, {
    codes: SESSION_ERROR_CODES,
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
    case 'access_revoked':
      return t('sessions.streamErrors.access_revoked');
    case 'interrupted':
      return t('sessions.streamErrors.interrupted');
    case 'budget_exceeded':
      return t('tools.streamErrors.budgetExceeded');
    case 'no_answer':
      return t('tools.streamErrors.noAnswer');
    case 'unknown':
      return t('sessions.streamErrors.unknown');
    default:
      return t('sessions.streamErrors.internal');
  }
}

/** A warning of the search phase: a known code localised, anything else as received. */
export function searchWarningText(warning: string): string {
  const key = warning === 'semantic_unavailable' ? SESSION_ERROR_CODES[warning] : undefined;
  return key ? t(key) : warning;
}

export function isCode(error: unknown, code: string): error is ApiError {
  return isApiError(error) && error.code === code;
}
