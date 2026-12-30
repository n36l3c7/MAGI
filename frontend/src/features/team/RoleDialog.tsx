import { useQueryClient } from '@tanstack/react-query';
import { useState, type FormEvent } from 'react';
import { usePermissions } from '../../api/auth';
import { rolesApi } from '../../api/resources';
import { PERMISSIONS, type PermissionOut, type Role } from '../../api/types';
import { Button, Dialog, FormError, Switch, TextArea, TextField, useToast } from '../../components';
import { t } from '../../i18n';
import { useSubmit } from '../auth/useSubmit';
import { holdsAll } from './hooks';
import { managesUsers, useProof } from './identity';
import { teamErrorMessage } from './messages';
import { PermissionMatrix } from './PermissionMatrix';
import styles from './Team.module.css';

interface RoleDialogProps {
  /** The role being edited; null creates a new one. */
  role: Role | null;
  catalogue: readonly PermissionOut[];
  onClose: () => void;
}

export function RoleDialog({ role, catalogue, onClose }: RoleDialogProps) {
  const client = useQueryClient();
  const toast = useToast();
  const { me } = usePermissions();
  const held = me?.permissions ?? [];

  const [name, setName] = useState(role?.name ?? '');
  const [description, setDescription] = useState(role?.description ?? '');
  const [mfaRequired, setMfaRequired] = useState(role?.mfa_required ?? false);
  const [selected, setSelected] = useState<string[]>(role?.permissions ?? []);
  const [nameError, setNameError] = useState<string | null>(null);

  // The backend refuses to edit a role that carries permissions the editor does not hold.
  const readOnly = role !== null && !holdsAll(held, role.permissions);

  const gains = selected.includes(PERMISSIONS.usersManage) && !managesUsers(role ?? undefined);
  const proof = useProof(gains, String(gains));

  const save = useSubmit(async () => {
    const body = {
      name: name.trim(),
      description,
      mfa_required: mfaRequired,
      permissions: selected,
    };
    if (role) {
      // A system role keeps its name: leave it out of the request.
      const { description, mfa_required, permissions } = body;
      const changes = role.is_system ? { description, mfa_required, permissions } : body;
      await proof.send((given) => rolesApi.update(role.id, { ...changes, ...given }));
    } else {
      await proof.send((given) => rolesApi.create({ ...body, ...given }));
    }
    await client.invalidateQueries({ queryKey: ['roles'] });
    toast.show(t(role ? 'team.roles.dialog.saved' : 'team.roles.dialog.created'));
    onClose();
  });

  const onSubmit = (event: FormEvent) => {
    event.preventDefault();
    if (readOnly) return;
    if (!name.trim()) {
      setNameError(t('team.roles.dialog.nameRequired'));
      return;
    }
    setNameError(null);
    void save.run();
  };

  return (
    <Dialog
      open
      variant="wide"
      onClose={onClose}
      title={
        role
          ? t('team.roles.dialog.editTitle', { name: role.name })
          : t('team.roles.dialog.createTitle')
      }
      footer={
        <>
          <Button onClick={onClose}>{t('common.close')}</Button>
          {readOnly ? null : (
            <Button
              variant="primary"
              type="submit"
              form="role-form"
              loading={save.pending}
              disabled={proof.missing}
            >
              {t(role ? 'team.roles.dialog.saveSubmit' : 'team.roles.dialog.createSubmit')}
            </Button>
          )}
        </>
      }
    >
      <form id="role-form" className="stack" onSubmit={onSubmit} noValidate>
        {readOnly ? <p role="note">{t('team.roles.dialog.readOnly')}</p> : null}
        <TextField
          label={t('team.roles.dialog.name')}
          hint={role?.is_system ? t('team.roles.dialog.systemName') : undefined}
          value={name}
          error={nameError}
          disabled={readOnly || role?.is_system === true}
          onChange={(e) => setName(e.target.value)}
        />
        <TextArea
          label={t('team.roles.dialog.description')}
          optional
          rows={2}
          value={description}
          disabled={readOnly}
          onChange={(e) => setDescription(e.target.value)}
        />
        <Switch
          label={t('team.roles.dialog.mfaRequired')}
          hint={t('team.roles.dialog.mfaHint')}
          checked={mfaRequired}
          disabled={readOnly}
          onChange={(e) => setMfaRequired(e.target.checked)}
        />
        <div>
          <p className={styles.sectionTitle}>{t('team.roles.dialog.permissions')}</p>
          <PermissionMatrix
            catalogue={catalogue}
            selected={selected}
            held={held}
            readOnly={readOnly}
            onChange={setSelected}
          />
        </div>
        {proof.field}
        <FormError>{save.error ? teamErrorMessage(save.error) : null}</FormError>
      </form>
    </Dialog>
  );
}
