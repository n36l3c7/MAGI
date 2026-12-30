import { useState } from 'react';
import { useMe } from '../../api/auth';
import { isApiError } from '../../api/errors';
import { PERMISSIONS, type IdentityConfirmation, type Role, type RoleBrief } from '../../api/types';
import { PasswordField, TextField } from '../../components';
import { t } from '../../i18n';
import { permissionsOf } from './hooks';

/** How the person doing this proves who they are: their code or their password. */
export function useIdentity(withCode: boolean) {
  const [secret, setSecret] = useState('');
  const value = withCode ? secret.replace(/\s+/g, '') : secret;
  const field = withCode ? (
    <TextField
      label={t('team.members.remove.code')}
      mono
      inputMode="numeric"
      autoComplete="one-time-code"
      value={secret}
      onChange={(e) => setSecret(e.target.value)}
    />
  ) : (
    <PasswordField
      label={t('team.members.remove.password')}
      name="current_password"
      autoComplete="current-password"
      value={secret}
      onChange={(e) => setSecret(e.target.value)}
    />
  );
  return {
    field,
    missing: value === '',
    body: withCode ? { mfa_code: value } : { current_password: value },
    clear: () => setSecret(''),
  };
}

const PROOF_CODES = ['invalid_password', 'mfa_code_required', 'invalid_mfa_code'];

/** Whether a role manages users, as far as this client may know. */
export const managesUsers = (role: Role | RoleBrief | undefined): boolean =>
  role !== undefined && permissionsOf(role)?.includes(PERMISSIONS.usersManage) === true;

/**
 * The proof the server asks for when a change can give somebody a second account that manages
 * users. `expected`: it surely will; otherwise the field appears once the server has asked
 * about this `subject`. `send` runs the request with what was entered, which is not kept.
 */
export function useProof(expected: boolean, subject: string) {
  const me = useMe();
  const [askedFor, setAskedFor] = useState<string | null>(null);
  const [codeAsked, setCodeAsked] = useState(false);
  const identity = useIdentity(
    codeAsked || me?.user.mfa_enabled === true || me?.mfa_required === true,
  );
  const needed = expected || askedFor === subject;
  return {
    field: needed ? identity.field : null,
    missing: needed && identity.missing,
    send: async <T,>(run: (proof: IdentityConfirmation) => Promise<T>): Promise<T> => {
      identity.clear();
      try {
        return await run(needed ? identity.body : {});
      } catch (error) {
        if (isApiError(error) && PROOF_CODES.includes(error.code)) {
          setAskedFor(subject);
          if (error.code === 'mfa_code_required') setCodeAsked(true);
        }
        throw error;
      }
    },
  };
}

/**
 * The same, over `role`: the one given to somebody, or held by who is acted on. `exempt`: this
 * change asks for nothing. A `RoleBrief` does not tell what it grants.
 */
export function useManagerProof(role: Role | RoleBrief | undefined, exempt = false) {
  return useProof(managesUsers(role) && !exempt, `${role?.id ?? ''}:${exempt}`);
}
