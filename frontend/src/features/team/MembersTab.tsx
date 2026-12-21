import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { usePermissions } from '../../api/auth';
import { queryKeys } from '../../api/keys';
import { usersApi } from '../../api/resources';
import type { User } from '../../api/types';
import {
  Button,
  ConfirmDialog,
  DataTable,
  Icon,
  Menu,
  Pagination,
  Skeleton,
  useToast,
  type Column,
} from '../../components';
import { t } from '../../i18n';
import { formatDateTime } from '../../lib/format';
import { ChangeRoleDialog, CreateMemberDialog, type PasswordReveal } from './MemberDialogs';
import { useRoleList } from './hooks';
import { teamErrorMessage } from './messages';
import styles from './Team.module.css';
import { TemporaryPasswordDialog } from './TemporaryPasswordDialog';
import { generateTemporaryPassword } from './temporaryPassword';

const PAGE_SIZE = 25;

type Action =
  | { kind: 'role' | 'deactivate' | 'reactivate' | 'resetPassword' | 'resetMfa'; user: User }
  | { kind: 'create' };

export function MembersTab() {
  const { me } = usePermissions();
  const client = useQueryClient();
  const toast = useToast();
  const [offset, setOffset] = useState(0);
  const [action, setAction] = useState<Action | null>(null);
  const [reveal, setReveal] = useState<PasswordReveal | null>(null);
  const roleList = useRoleList();

  const params = { limit: PAGE_SIZE, offset };
  const users = useQuery({
    queryKey: queryKeys.users(params),
    queryFn: ({ signal }) => usersApi.list(params, { signal }),
    retry: false,
  });

  const roleName = (user: User): string => {
    const known = roleList.roles?.find((r) => r.id === user.role_id)?.name;
    if (known) return known;
    return t('team.members.unknownRole');
  };

  const refresh = async () => {
    await client.invalidateQueries({ queryKey: ['users'] });
    await client.invalidateQueries({ queryKey: ['roles'] });
  };

  const columns: Column<User>[] = [
    {
      key: 'user',
      header: t('team.members.columns.user'),
      render: (u) => (
        <span className={styles.stacked}>
          <strong>
            {u.display_name}
            {me && u.id === me.user.id ? ` (${t('team.members.you')})` : ''}
          </strong>
          <span className={styles.mono}>{u.username}</span>
        </span>
      ),
    },
    { key: 'role', header: t('team.members.columns.role'), render: roleName },
    {
      key: 'state',
      header: t('team.members.columns.state'),
      render: (u) => (
        <span className={styles.stacked}>
          <span>{u.is_active ? t('team.members.active') : t('team.members.inactive')}</span>
          {u.must_change_password ? (
            <span className={styles.muted}>{t('team.members.mustChange')}</span>
          ) : null}
        </span>
      ),
    },
    {
      key: 'mfa',
      header: t('team.members.columns.mfa'),
      render: (u) => (u.mfa_enabled ? t('team.members.mfaOn') : t('team.members.mfaOff')),
    },
    {
      key: 'lastLogin',
      header: t('team.members.columns.lastLogin'),
      render: (u) => (u.last_login_at ? formatDateTime(u.last_login_at) : t('team.members.never')),
    },
    {
      key: 'actions',
      header: t('team.members.columns.actions'),
      render: (u) => {
        const self = me?.user.id === u.id;
        return (
          <Menu
            label={t('team.members.actionsFor', { name: u.display_name })}
            alignEnd
            trigger={<Icon name="more" />}
            items={[
              {
                id: 'role',
                label: t('team.members.changeRole'),
                disabled: self,
                onSelect: () => setAction({ kind: 'role', user: u }),
              },
              u.is_active
                ? {
                    id: 'deactivate',
                    label: t('team.members.deactivate'),
                    disabled: self,
                    onSelect: () => setAction({ kind: 'deactivate', user: u }),
                  }
                : {
                    id: 'reactivate',
                    label: t('team.members.reactivate'),
                    onSelect: () => setAction({ kind: 'reactivate', user: u }),
                  },
              {
                id: 'resetPassword',
                label: t('team.members.resetPassword'),
                separated: true,
                onSelect: () => setAction({ kind: 'resetPassword', user: u }),
              },
              {
                id: 'resetMfa',
                label: t('team.members.resetMfa'),
                onSelect: () => setAction({ kind: 'resetMfa', user: u }),
              },
            ]}
          />
        );
      },
    },
  ];

  const close = () => setAction(null);

  return (
    <div className="stack">
      <div className={styles.toolbar}>
        <Button variant="primary" onClick={() => setAction({ kind: 'create' })}>
          <Icon name="plus" size={16} />
          {t('team.members.new')}
        </Button>
      </div>

      <p className={styles.muted}>{t('team.members.selfNote')}</p>

      {users.isLoading ? <Skeleton className={styles.skeleton} /> : null}
      {users.isError ? (
        <div role="alert" className="stack">
          <p>{teamErrorMessage(users.error)}</p>
          <div className={styles.row}>
            <Button onClick={() => void users.refetch()}>{t('common.retry')}</Button>
          </div>
        </div>
      ) : null}
      {users.data ? (
        <>
          <DataTable
            caption={t('team.members.caption')}
            columns={columns}
            rows={users.data.items}
            getRowKey={(u) => u.id}
            empty={t('team.members.empty')}
          />
          <Pagination
            total={users.data.total}
            limit={users.data.limit}
            offset={users.data.offset}
            onChange={setOffset}
          />
        </>
      ) : null}

      {action?.kind === 'create' ? (
        <CreateMemberDialog
          roles={roleList.roles}
          onClose={close}
          onCreated={(r) => {
            close();
            setReveal(r);
          }}
        />
      ) : null}

      {action?.kind === 'role' ? (
        <ChangeRoleDialog user={action.user} roles={roleList.roles} onClose={close} />
      ) : null}

      {action?.kind === 'deactivate' || action?.kind === 'reactivate' ? (
        <ConfirmDialog
          title={t(
            action.kind === 'deactivate'
              ? 'team.members.deactivateTitle'
              : 'team.members.reactivateTitle',
            { name: action.user.display_name },
          )}
          confirmLabel={t(
            action.kind === 'deactivate' ? 'team.members.deactivate' : 'team.members.reactivate',
          )}
          danger={action.kind === 'deactivate'}
          errorMessage={teamErrorMessage}
          onClose={close}
          onConfirm={async () => {
            const active = action.kind === 'reactivate';
            await usersApi.update(action.user.id, { is_active: active });
            await refresh();
            toast.show(t(active ? 'team.members.reactivated' : 'team.members.deactivated'));
          }}
        >
          <p>
            {t(
              action.kind === 'deactivate'
                ? 'team.members.deactivateBody'
                : 'team.members.reactivateBody',
            )}
          </p>
        </ConfirmDialog>
      ) : null}

      {action?.kind === 'resetPassword' ? (
        <ConfirmDialog
          title={t('team.members.resetPasswordTitle', { name: action.user.display_name })}
          confirmLabel={t('team.members.resetPassword')}
          errorMessage={teamErrorMessage}
          onClose={close}
          onConfirm={async () => {
            const password = generateTemporaryPassword();
            await usersApi.resetPassword(action.user.id, password);
            await refresh();
            setReveal({ mode: 'reset', displayName: action.user.display_name, password });
          }}
        >
          <p>{t('team.members.resetPasswordBody')}</p>
        </ConfirmDialog>
      ) : null}

      {action?.kind === 'resetMfa' ? (
        <ConfirmDialog
          title={t('team.members.resetMfaTitle', { name: action.user.display_name })}
          confirmLabel={t('team.members.resetMfa')}
          danger
          errorMessage={teamErrorMessage}
          onClose={close}
          onConfirm={async () => {
            await usersApi.resetMfa(action.user.id);
            await refresh();
            toast.show(t('team.members.mfaReset'));
          }}
        >
          <p>{t('team.members.resetMfaBody')}</p>
        </ConfirmDialog>
      ) : null}

      {reveal ? (
        <TemporaryPasswordDialog
          mode={reveal.mode}
          displayName={reveal.displayName}
          password={reveal.password}
          onDone={() => setReveal(null)}
        />
      ) : null}
    </div>
  );
}
