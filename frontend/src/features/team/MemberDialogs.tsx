import { useQueryClient } from '@tanstack/react-query';
import { useState, type FormEvent } from 'react';
import { usePermissions } from '../../api/auth';
import { isApiError } from '../../api/errors';
import { usersApi } from '../../api/resources';
import type { Role, RoleBrief, User } from '../../api/types';
import {
  Button,
  ConfirmDialog,
  Dialog,
  FormError,
  Select,
  TextField,
  useToast,
  type SelectOption,
} from '../../components';
import { t } from '../../i18n';
import { useSubmit } from '../auth/useSubmit';
import { holdsAll, permissionsOf } from './hooks';
import { managesUsers, useManagerProof } from './identity';
import { teamErrorMessage } from './messages';
import { generateTemporaryPassword } from './temporaryPassword';

const USERNAME = /^[A-Za-z0-9][A-Za-z0-9._@+-]{0,149}$/;
const EMAIL = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;

/**
 * The roles a member can be given. With the full list a role carrying permissions the actor
 * lacks is disabled; with the brief list the backend decides and explains a refusal.
 */
export function useRoleOptions(roles: readonly (Role | RoleBrief)[] | undefined): SelectOption[] {
  const { me } = usePermissions();
  const held = me?.permissions ?? [];
  if (roles) {
    return roles.map((role) => {
      const needed = permissionsOf(role);
      const allowed = needed === null || holdsAll(held, needed);
      return {
        value: role.id,
        label: allowed ? role.name : `${role.name} (${t('team.members.create.roleNeedsMore')})`,
        disabled: !allowed,
      };
    });
  }
  return me ? [{ value: me.role.id, label: me.role.name }] : [];
}

export interface PasswordReveal {
  mode: 'created' | 'reset';
  displayName: string;
  password: string;
}

// --- create -----------------------------------------------------------------------------

interface CreateMemberDialogProps {
  roles: readonly (Role | RoleBrief)[] | undefined;
  onClose: () => void;
  onCreated: (reveal: PasswordReveal) => void;
}

export function CreateMemberDialog({ roles, onClose, onCreated }: CreateMemberDialogProps) {
  const client = useQueryClient();
  const options = useRoleOptions(roles);
  const [username, setUsername] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [email, setEmail] = useState('');
  const [roleId, setRoleId] = useState('');
  const [errors, setErrors] = useState<Record<string, string>>({});

  const proof = useManagerProof(roles?.find((r) => r.id === roleId));

  const create = useSubmit(async () => {
    const password = generateTemporaryPassword();
    const created = await proof.send((given) =>
      usersApi.create({
        username: username.trim(),
        display_name: displayName.trim(),
        role_id: roleId,
        ...(email.trim() ? { email: email.trim() } : {}),
        password,
        ...given,
      }),
    );
    await client.invalidateQueries({ queryKey: ['users'] });
    if (roles) await client.invalidateQueries({ queryKey: ['roles'] });
    onCreated({ mode: 'created', displayName: created.display_name, password });
  });

  const onSubmit = (event: FormEvent) => {
    event.preventDefault();
    const next: Record<string, string> = {};
    if (!username.trim()) next['username'] = t('team.members.create.usernameRequired');
    else if (!USERNAME.test(username.trim()))
      next['username'] = t('team.members.create.usernameInvalid');
    if (!displayName.trim()) next['displayName'] = t('team.members.create.displayNameRequired');
    if (email.trim() && !EMAIL.test(email.trim()))
      next['email'] = t('team.members.create.emailInvalid');
    if (!roleId) next['role'] = t('team.members.create.roleRequired');
    setErrors(next);
    if (Object.keys(next).length === 0) void create.run();
  };

  return (
    <Dialog
      open
      onClose={onClose}
      title={t('team.members.create.title')}
      footer={
        <>
          <Button onClick={onClose}>{t('common.cancel')}</Button>
          <Button
            variant="primary"
            type="submit"
            form="create-member"
            loading={create.pending}
            disabled={proof.missing}
          >
            {t('team.members.create.submit')}
          </Button>
        </>
      }
    >
      <form id="create-member" className="stack" onSubmit={onSubmit} noValidate>
        <p>{t('team.members.create.passwordInfo')}</p>
        <TextField
          label={t('team.members.create.username')}
          mono
          value={username}
          error={errors['username']}
          autoComplete="off"
          autoCapitalize="none"
          onChange={(e) => setUsername(e.target.value)}
        />
        <TextField
          label={t('team.members.create.displayName')}
          value={displayName}
          error={errors['displayName']}
          autoComplete="off"
          onChange={(e) => setDisplayName(e.target.value)}
        />
        <TextField
          label={t('team.members.create.email')}
          type="email"
          optional
          value={email}
          error={errors['email']}
          autoComplete="off"
          onChange={(e) => setEmail(e.target.value)}
        />
        <Select
          label={t('team.members.create.role')}
          placeholder={t('team.members.create.rolePlaceholder')}
          options={options}
          value={roleId}
          error={errors['role']}
          onChange={(e) => setRoleId(e.target.value)}
        />
        {proof.field}
        <FormError>{create.error ? teamErrorMessage(create.error) : null}</FormError>
      </form>
    </Dialog>
  );
}

// --- change e-mail ----------------------------------------------------------------------

interface ChangeEmailDialogProps {
  user: User;
  roles: readonly (Role | RoleBrief)[] | undefined;
  onClose: () => void;
}

export function ChangeEmailDialog({ user, roles, onClose }: ChangeEmailDialogProps) {
  const client = useQueryClient();
  const toast = useToast();
  const [email, setEmail] = useState(user.email ?? '');
  const [invalid, setInvalid] = useState(false);
  const value = email.trim();
  // Taking the address away asks for nothing.
  const unchanged = value === (user.email ?? '');
  const proof = useManagerProof(
    roles?.find((r) => r.id === user.role_id),
    value === '' || unchanged,
  );

  const save = useSubmit(async () => {
    await proof.send((given) => usersApi.update(user.id, { email: value || null, ...given }));
    await client.invalidateQueries({ queryKey: ['users'] });
    toast.show(t('team.members.email.toast'));
    onClose();
  });

  const onSubmit = (event: FormEvent) => {
    event.preventDefault();
    const bad = value !== '' && !EMAIL.test(value);
    setInvalid(bad);
    if (!bad) void save.run();
  };

  const refused = isApiError(save.error) && save.error.fields?.['email'] !== undefined;

  return (
    <Dialog
      open
      onClose={onClose}
      title={t('team.members.email.title', { name: user.display_name })}
      footer={
        <>
          <Button onClick={onClose}>{t('common.cancel')}</Button>
          <Button
            variant="primary"
            type="submit"
            form="member-email"
            loading={save.pending}
            disabled={unchanged || proof.missing}
          >
            {t('team.members.email.submit')}
          </Button>
        </>
      }
    >
      <form id="member-email" className="stack" onSubmit={onSubmit} noValidate>
        <TextField
          label={t('team.members.email.label')}
          hint={t('team.members.email.hint')}
          type="email"
          value={email}
          error={invalid || refused ? t('team.members.create.emailInvalid') : undefined}
          autoComplete="off"
          onChange={(e) => setEmail(e.target.value)}
        />
        {proof.field}
        <FormError>{save.error && !refused ? teamErrorMessage(save.error) : null}</FormError>
      </form>
    </Dialog>
  );
}

// --- change role ------------------------------------------------------------------------

interface ChangeRoleDialogProps {
  user: User;
  roles: readonly (Role | RoleBrief)[] | undefined;
  onClose: () => void;
}

export function ChangeRoleDialog({ user, roles, onClose }: ChangeRoleDialogProps) {
  const client = useQueryClient();
  const toast = useToast();
  const options = useRoleOptions(roles);
  const [roleId, setRoleId] = useState(user.role_id);

  const proof = useManagerProof(
    roles?.find((r) => r.id === roleId),
    managesUsers(roles?.find((r) => r.id === user.role_id)),
  );

  const save = useSubmit(async () => {
    await proof.send((given) => usersApi.update(user.id, { role_id: roleId, ...given }));
    await client.invalidateQueries({ queryKey: ['users'] });
    await client.invalidateQueries({ queryKey: ['roles'] });
    toast.show(t('team.members.role.toast'));
    onClose();
  });

  return (
    <Dialog
      open
      onClose={onClose}
      title={t('team.members.role.title', { name: user.display_name })}
      footer={
        <>
          <Button onClick={onClose}>{t('common.cancel')}</Button>
          <Button
            variant="primary"
            loading={save.pending}
            disabled={roleId === user.role_id || proof.missing}
            onClick={() => void save.run()}
          >
            {t('team.members.role.submit')}
          </Button>
        </>
      }
    >
      <div className="stack">
        <Select
          label={t('team.members.role.label')}
          options={options}
          value={roleId}
          onChange={(e) => setRoleId(e.target.value)}
        />
        {proof.field}
        <FormError>{save.error ? teamErrorMessage(save.error) : null}</FormError>
      </div>
    </Dialog>
  );
}

// --- resets -----------------------------------------------------------------------------

interface ResetDialogProps {
  what: 'password' | 'mfa';
  user: User;
  roles: readonly (Role | RoleBrief)[] | undefined;
  onClose: () => void;
  onReveal: (reveal: PasswordReveal) => void;
}

export function ResetDialog({ what, user, roles, onClose, onReveal }: ResetDialogProps) {
  const client = useQueryClient();
  const toast = useToast();
  const proof = useManagerProof(roles?.find((r) => r.id === user.role_id));
  const password = what === 'password';
  return (
    <ConfirmDialog
      title={t(password ? 'team.members.resetPasswordTitle' : 'team.members.resetMfaTitle', {
        name: user.display_name,
      })}
      confirmLabel={t(password ? 'team.members.resetPassword' : 'team.members.resetMfa')}
      danger={!password}
      objectName={user.username}
      confirmDisabled={proof.missing}
      errorMessage={teamErrorMessage}
      onClose={onClose}
      onConfirm={async () => {
        const temporary = generateTemporaryPassword();
        await proof.send((given) =>
          password
            ? usersApi.resetPassword(user.id, temporary, given)
            : usersApi.resetMfa(user.id, given),
        );
        await client.invalidateQueries({ queryKey: ['users'] });
        await client.invalidateQueries({ queryKey: ['roles'] });
        if (password) {
          onReveal({ mode: 'reset', displayName: user.display_name, password: temporary });
        } else {
          toast.show(t('team.members.mfaReset'));
        }
      }}
    >
      <p>{t(password ? 'team.members.resetPasswordBody' : 'team.members.resetMfaBody')}</p>
      {proof.field}
    </ConfirmDialog>
  );
}

// --- deactivate, reactivate -------------------------------------------------------------

interface ActiveDialogProps {
  /** What the account becomes. */
  active: boolean;
  user: User;
  roles: readonly (Role | RoleBrief)[] | undefined;
  onClose: () => void;
}

export function ActiveDialog({ active, user, roles, onClose }: ActiveDialogProps) {
  const client = useQueryClient();
  const toast = useToast();
  const proof = useManagerProof(
    roles?.find((r) => r.id === user.role_id),
    !active,
  );
  return (
    <ConfirmDialog
      title={t(active ? 'team.members.reactivateTitle' : 'team.members.deactivateTitle', {
        name: user.display_name,
      })}
      confirmLabel={t(active ? 'team.members.reactivate' : 'team.members.deactivate')}
      danger={!active}
      objectName={user.username}
      confirmDisabled={proof.missing}
      errorMessage={teamErrorMessage}
      onClose={onClose}
      onConfirm={async () => {
        await proof.send((given) => usersApi.update(user.id, { is_active: active, ...given }));
        await client.invalidateQueries({ queryKey: ['users'] });
        await client.invalidateQueries({ queryKey: ['roles'] });
        toast.show(t(active ? 'team.members.reactivated' : 'team.members.deactivated'));
      }}
    >
      <p>{t(active ? 'team.members.reactivateBody' : 'team.members.deactivateBody')}</p>
      {proof.field}
    </ConfirmDialog>
  );
}
