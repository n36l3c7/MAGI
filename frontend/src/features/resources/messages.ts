import { ApiError, ErrorCode, isApiError } from '../../api/errors';
import { type StringKey } from '../../i18n';
import { apiErrorMessage } from '../../lib/errorText';

/** Backend error codes of this section and the interface message that explains each one. */
export const RESOURCE_ERROR_CODES: Record<string, StringKey> = {
  document_not_found: 'resources.errors.notFound',
  folder_not_found: 'resources.errors.folderNotFound',
  folder_name_taken: 'resources.errors.folderNameTaken',
  folder_cycle: 'resources.errors.folderCycle',
  folder_too_deep: 'resources.errors.folderTooDeep',
  too_many_folders: 'resources.errors.tooManyFolders',
  collection_held: 'resources.errors.collectionHeld',
  collection_not_found: 'resources.errors.collectionNotFound',
  collection_archived: 'resources.errors.collectionArchived',
  collection_name_taken: 'resources.errors.collectionNameTaken',
  last_active_collection: 'resources.errors.lastActiveCollection',
  collection_not_empty: 'resources.errors.collectionNotEmpty',
  collection_in_use: 'resources.errors.collectionInUse',
  provider_widening_not_allowed: 'resources.errors.providerWidening',
  allowed_providers_not_subset: 'resources.errors.providersNotSubset',
  unknown_provider: 'resources.errors.unknownProvider',
  invalid_tags: 'resources.errors.invalidTags',
  invalid_entity_value: 'resources.errors.invalidEntityValue',
  override_not_found: 'resources.errors.overrideNotFound',
  file_too_large: 'resources.errors.fileTooLarge',
  empty_file: 'resources.errors.emptyFile',
  unsupported_file_type: 'resources.errors.unsupportedFileType',
  file_type_mismatch: 'resources.errors.fileTypeMismatch',
  invalid_encoding: 'resources.errors.invalidEncoding',
  pdf_encrypted: 'resources.errors.pdfEncrypted',
  pdf_too_large: 'resources.errors.pdfTooLarge',
  pdf_invalid: 'resources.errors.pdfInvalid',
  text_too_large: 'resources.errors.textTooLarge',
  extraction_timeout: 'resources.errors.extractionTimeout',
  no_original: 'resources.errors.noOriginal',
  original_missing: 'resources.errors.originalMissing',
  version_not_found: 'resources.errors.versionNotFound',
  comment_not_found: 'resources.errors.commentNotFound',
  nested_reply: 'resources.errors.nestedReply',
  not_a_thread: 'resources.errors.nestedReply',
  sharing_review_required: 'resources.errors.sharingReviewRequired',
  sharing_review_not_required: 'resources.errors.sharingReviewNotRequired',
  already_shared: 'resources.errors.alreadyShared',
  share_request_pending: 'resources.errors.shareRequestPending',
  share_request_closed: 'resources.errors.shareRequestClosed',
  share_request_not_found: 'resources.errors.shareRequestNotFound',
  own_share_request: 'resources.errors.ownShareRequest',
  version_changed: 'resources.errors.versionChanged',
  requester_cannot_share: 'resources.errors.requesterCannotShare',
  metadata_changed: 'resources.errors.metadataChanged',
  review_owner_not_allowed: 'resources.errors.reviewOwnerNotAllowed',
  already_current: 'resources.errors.alreadyCurrent',
  entity_not_found: 'resources.errors.entityNotFound',
  structured_too_deep: 'resources.errors.structuredTooDeep',
  structured_too_large: 'resources.errors.structuredTooLarge',
  export_too_large: 'resources.errors.exportTooLarge',
  unsupported_format: 'sessions.errors.unsupportedFormat',
  embedding_model_mismatch: 'resources.errors.searchUnavailable',
  [ErrorCode.permissionDenied]: 'resources.errors.forbidden',
  [ErrorCode.network]: 'common.networkError',
};

/** A localised message for any failure; never shows the backend's English text. */
export function resourceErrorMessage(error: unknown): string {
  return apiErrorMessage(error, {
    codes: RESOURCE_ERROR_CODES,
    notFound: 'resources.errors.notFound',
    forbidden: 'resources.errors.forbidden',
    extra: (e) => {
      if (e.status === 413) return 'resources.errors.fileTooLarge';
      if (e.code === ErrorCode.validation) return 'resources.errors.validation';
      return null;
    },
  });
}

/** Missing or not allowed: both are shown the same way, so nothing hints that a hidden document exists. */
export function isUnavailable(error: unknown): boolean {
  return error instanceof ApiError && (error.status === 404 || error.status === 403);
}

export function errorCode(error: unknown): string | null {
  return isApiError(error) ? error.code : null;
}
