import { ErrorCode } from '../../api/errors';
import { type StringKey } from '../../i18n';
import { apiErrorMessage } from '../../lib/errorText';

const CODE_MESSAGES: Record<string, StringKey> = {
  [ErrorCode.insufficientPrivilege]: 'team.errors.insufficientPrivilege',
  [ErrorCode.lastUserManager]: 'team.errors.lastUserManager',
  [ErrorCode.lastRoleManager]: 'team.errors.lastRoleManager',
  [ErrorCode.permissionDenied]: 'team.errors.forbidden',
  [ErrorCode.passwordPolicy]: 'team.errors.passwordPolicy',
  [ErrorCode.network]: 'common.networkError',
  username_taken: 'team.errors.usernameTaken',
  unknown_role: 'team.errors.unknownRole',
  role_in_use: 'team.errors.roleInUse',
  role_name_taken: 'team.errors.roleNameTaken',
  system_role_protected: 'team.errors.systemRoleProtected',
  admin_permissions_locked: 'team.errors.adminLocked',
  user_not_found: 'team.errors.notFound',
  role_not_found: 'team.errors.notFound',
};

/** A message in Italian for any failure of this page; the backend's English is never shown. */
export function teamErrorMessage(error: unknown): string {
  return apiErrorMessage(error, {
    codes: CODE_MESSAGES,
    notFound: 'team.errors.notFound',
    forbidden: 'team.errors.forbidden',
    extra: (e) => (e.code === ErrorCode.validation ? 'team.errors.validation' : null),
  });
}
