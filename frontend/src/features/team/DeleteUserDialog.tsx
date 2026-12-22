import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { isApiError } from '../../api/errors';
import { usersApi } from '../../api/resources';
import type { User } from '../../api/types';
import {
  ConfirmDialog,
  KeyValue,
  PasswordField,
  Skeleton,
  TextField,
  useToast,
} from '../../components';
import { t } from '../../i18n';
import { teamErrorMessage } from './messages';
import styles from './Team.module.css';

interface Props {
  user: User;
  onClose: () => void;
  onDeleted: () => void;
}

/**
 * Deletion for good. The server says what stays, what ends and how the caller has to prove
 * who they are; personal material has no count here because nobody else may know it.
 */
export function DeleteUserDialog({ user, onClose, onDeleted }: Props) {
  const client = useQueryClient();
  const toast = useToast();
  const [secret, setSecret] = useState('');
  // Not under `users`: reloading the member list must not ask for a deleted account.
  const preview = useQuery({
    queryKey: ['deletion-preview', user.id],
    queryFn: ({ signal }) => usersApi.deletionPreview(user.id, { signal }),
    retry: false,
    gcTime: 0,
    staleTime: Infinity,
  });
  const data = preview.data;
  const withCode = data?.mfa_required === true;
  const value = withCode ? secret.replace(/\s+/g, '') : secret;

  const refresh = async () => {
    await client.invalidateQueries({ queryKey: ['users'] });
    await client.invalidateQueries({ queryKey: ['roles'] });
  };

  return (
    <ConfirmDialog
      title={t('team.members.remove.title', { name: user.display_name })}
      confirmLabel={t('team.members.remove.confirm')}
      danger
      objectName={user.username}
      confirmDisabled={!data || value === ''}
      errorMessage={teamErrorMessage}
      onClose={onClose}
      onConfirm={async () => {
        setSecret('');
        try {
          await usersApi.remove(
            user.id,
            withCode ? { mfa_code: value } : { current_password: value },
          );
        } catch (error) {
          // The account is already closed (or gone): the list has changed all the same.
          if (
            isApiError(error) &&
            (error.code === 'answer_in_progress' || error.code === 'user_not_found')
          ) {
            void refresh();
          }
          throw error;
        }
        onDeleted();
        toast.show(t('team.members.remove.done'));
        await refresh();
      }}
    >
      {preview.isError ? <p role="alert">{teamErrorMessage(preview.error)}</p> : null}
      {preview.isLoading ? <Skeleton className={styles.skeleton} /> : null}
      {data ? (
        <>
          <p>{t('team.members.remove.kept')}</p>
          <KeyValue
            items={[
              { label: t('team.members.remove.documents'), value: data.shared_documents },
              { label: t('team.members.remove.sessions'), value: data.shared_sessions },
              { label: t('team.members.remove.templates'), value: data.shared_templates },
              { label: t('team.members.remove.comments'), value: data.comments },
            ]}
          />
          <p>
            <strong>{t('team.members.remove.destroyed')}</strong>
          </p>
          <p>{t('team.members.remove.ended')}</p>
          <KeyValue
            items={[
              { label: t('team.members.remove.logins'), value: data.active_logins },
              { label: t('team.members.remove.keys'), value: data.active_keys },
            ]}
          />
          {withCode ? (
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
          )}
        </>
      ) : null}
    </ConfirmDialog>
  );
}
