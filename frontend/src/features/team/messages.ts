import { ErrorCode } from '../../api/errors';
import { type StringKey } from '../../i18n';
import { apiErrorMessage } from '../../lib/errorText';

export const TEAM_ERROR_CODES: Record<string, StringKey> = {
  [ErrorCode.insufficientPrivilege]: 'team.errors.insufficientPrivilege',
  [ErrorCode.lastUserManager]: 'team.errors.lastUserManager',
  [ErrorCode.lastRoleManager]: 'team.errors.lastRoleManager',
  [ErrorCode.permissionDenied]: 'team.errors.forbidden',
  [ErrorCode.passwordPolicy]: 'team.errors.passwordPolicy',
  [ErrorCode.network]: 'common.networkError',
  username_taken: 'team.errors.usernameTaken',
  retention_over: 'team.errors.retentionOver',
  second_person_needed: 'team.errors.secondPersonNeeded',
  restore_request_pending: 'team.errors.restoreRequestPending',
  restore_request_expired: 'team.errors.restoreRequestExpired',
  restore_request_not_found: 'team.errors.restoreRequestGone',
  restore_request_changed: 'team.errors.restoreRequestChanged',
  restore_request_void: 'team.errors.restoreRequestVoid',
  not_your_request: 'team.errors.notYourRequest',
  user_deletion_not_found: 'team.errors.deletionNotFound',
  unknown_role: 'team.errors.unknownRole',
  role_in_use: 'team.errors.roleInUse',
  role_name_taken: 'team.errors.roleNameTaken',
  system_role_protected: 'team.errors.systemRoleProtected',
  admin_permissions_locked: 'team.errors.adminLocked',
  user_not_found: 'team.errors.notFound',
  answer_in_progress: 'team.errors.answerInProgress',
  invalid_password: 'team.errors.invalidPassword',
  use_your_profile: 'team.errors.useYourProfile',
  mfa_code_required: 'team.errors.mfaCodeRequired',
  invalid_mfa_code: 'team.errors.invalidMfaCode',
  too_many_requests: 'team.errors.tooManyRequests',
  role_not_found: 'team.errors.notFound',
  delete_requires_manage: 'team.errors.deleteNeedsManage',
  account_reactivated: 'team.errors.accountReactivated',
};

/** A localised message for any failure of this page; the backend's English is never shown. */
export function teamErrorMessage(error: unknown): string {
  return apiErrorMessage(error, {
    codes: TEAM_ERROR_CODES,
    notFound: 'team.errors.notFound',
    forbidden: 'team.errors.forbidden',
    extra: (e) => (e.code === ErrorCode.validation ? 'team.errors.validation' : null),
  });
}
