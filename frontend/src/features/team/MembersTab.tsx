import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { usePermissions } from '../../api/auth';
import { queryKeys } from '../../api/keys';
import { usersApi } from '../../api/resources';
import { PERMISSIONS, type User } from '../../api/types';
import {
  Badge,
  Button,
  Card,
  ConfirmDialog,
  ContextMenu,
  DataTable,
  Icon,
  KeyValue,
  Menu,
  Pagination,
  Skeleton,
  useContextMenu,
  useToast,
  type Column,
  type MenuItem,
} from '../../components';
import { t } from '../../i18n';
import { formatDateTime } from '../../lib/format';
import { DeleteUserDialog } from './DeleteUserDialog';
import {
  ChangeEmailDialog,
  ChangeRoleDialog,
  CreateMemberDialog,
  type PasswordReveal,
} from './MemberDialogs';
import { permissionsOf, useRoleList } from './hooks';
import { UserKeysCard } from '../apikeys';
import { teamErrorMessage } from './messages';
import styles from './Team.module.css';
import { TemporaryPasswordDialog } from './TemporaryPasswordDialog';
import { generateTemporaryPassword } from './temporaryPassword';

const PAGE_SIZE = 25;

type Action =
  | {
      kind:
        'role' | 'email' | 'deactivate' | 'reactivate' | 'resetPassword' | 'resetMfa' | 'delete';
      user: User;
    }
  | { kind: 'create' };

export function MembersTab() {
  const { me, has } = usePermissions();
  const client = useQueryClient();
  const toast = useToast();
  const [offset, setOffset] = useState(0);
  const [action, setAction] = useState<Action | null>(null);
  const [reveal, setReveal] = useState<PasswordReveal | null>(null);
  const roleList = useRoleList();
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const menu = useContextMenu<User>();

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

  const userItems = (u: User): MenuItem[] => {
    const self = me?.user.id === u.id;
    return [
      {
        id: 'role',
        label: t('team.members.changeRole'),
        disabled: self,
        onSelect: () => setAction({ kind: 'role', user: u }),
      },
      // One's own address and password are changed from the profile, with the password.
      ...(self
        ? []
        : [
            {
              id: 'email',
              label: t('team.members.email.action'),
              onSelect: () => setAction({ kind: 'email' as const, user: u }),
            },
          ]),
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
      ...(self
        ? []
        : [
            {
              id: 'resetPassword',
              label: t('team.members.resetPassword'),
              separated: true,
              onSelect: () => setAction({ kind: 'resetPassword' as const, user: u }),
            },
          ]),
      {
        id: 'resetMfa',
        label: t('team.members.resetMfa'),
        onSelect: () => setAction({ kind: 'resetMfa', user: u }),
      },
      ...(has(PERMISSIONS.usersDelete)
        ? [
            {
              id: 'delete',
              label: t('team.members.remove.action'),
              separated: true,
              danger: true,
              disabled: self,
              onSelect: () => setAction({ kind: 'delete', user: u }),
            },
          ]
        : []),
    ];
  };

  const selected = users.data?.items.find((u) => u.id === selectedId) ?? null;
  const selectedRole = selected ? roleList.roles?.find((r) => r.id === selected.role_id) : null;
  const selectedPermissions = selectedRole ? permissionsOf(selectedRole) : null;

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
    {
      key: 'role',
      header: t('team.members.columns.role'),
      render: (u) => <Badge mono>{roleName(u)}</Badge>,
    },
    {
      key: 'state',
      header: t('team.members.columns.state'),
      render: (u) => (
        <span className={styles.stacked}>
          <span>
            <Badge mono tone={u.is_active ? 'outline' : 'muted'}>
              {u.is_active ? t('team.members.active') : t('team.members.inactive')}
            </Badge>
          </span>
          {u.must_change_password ? (
            <span className={styles.muted}>{t('team.members.mustChange')}</span>
          ) : null}
        </span>
      ),
    },
    {
      key: 'mfa',
      header: t('team.members.columns.mfa'),
      render: (u) => (
        <Badge mono tone={u.mfa_enabled ? 'outline' : 'muted'}>
          {u.mfa_enabled ? t('team.members.mfaOn') : t('team.members.mfaOff')}
        </Badge>
      ),
    },
    {
      key: 'lastLogin',
      header: t('team.members.columns.lastLogin'),
      render: (u) => (u.last_login_at ? formatDateTime(u.last_login_at) : t('team.members.never')),
    },
    {
      key: 'actions',
      header: t('team.members.columns.actions'),
      render: (u) => (
        <Menu
          label={t('team.members.actionsFor', { name: u.display_name })}
          alignEnd
          trigger={<Icon name="more" />}
          items={userItems(u)}
        />
      ),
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
        <div className={styles.split}>
          <div className={styles.splitMain}>
            <DataTable
              caption={t('team.members.caption')}
              columns={columns}
              rows={users.data.items}
              getRowKey={(u) => u.id}
              empty={t('team.members.empty')}
              getRowProps={(u) => ({
                ...menu.bind(u),
                tabIndex: 0,
                'aria-selected': selectedId === u.id || undefined,
                onClick: (event) => {
                  if ((event.target as Element).closest('a, button, [role="menu"]')) return;
                  setSelectedId(u.id);
                },
                onKeyDown: (event) => {
                  menu.bind(u).onKeyDown(event);
                  if (event.key === 'Enter' && event.target === event.currentTarget) {
                    setSelectedId(u.id);
                  }
                },
              })}
            />
            <Pagination
              total={users.data.total}
              limit={users.data.limit}
              offset={users.data.offset}
              onChange={setOffset}
            />
          </div>
          <div className={styles.rail}>
            {selected ? (
              <>
                <Card
                  title={selected.display_name}
                  aria-label={t('team.members.detail')}
                  footer={
                    <>
                      {userItems(selected).map((item) => (
                        <Button
                          key={item.id}
                          size="sm"
                          disabled={item.disabled}
                          variant={item.id === 'deactivate' || item.danger ? 'danger' : 'secondary'}
                          onClick={item.onSelect}
                        >
                          {item.label}
                        </Button>
                      ))}
                    </>
                  }
                >
                  <KeyValue
                    items={[
                      { label: t('team.members.username'), value: selected.username },
                      { label: t('team.members.columns.role'), value: roleName(selected) },
                      {
                        label: t('team.members.columns.state'),
                        value: selected.is_active
                          ? t('team.members.active')
                          : t('team.members.inactive'),
                      },
                      {
                        label: t('team.members.columns.mfa'),
                        value: selected.mfa_enabled
                          ? t('team.members.mfaOn')
                          : t('team.members.mfaOff'),
                      },
                      {
                        label: t('team.members.createdAt'),
                        value: formatDateTime(selected.created_at),
                      },
                    ]}
                  />
                </Card>
                <UserKeysCard user={selected} />
                {selectedPermissions ? (
                  <Card title={t('team.members.permissionsOf', { role: roleName(selected) })}>
                    {selectedPermissions.length === 0 ? (
                      <p className={styles.muted}>{t('team.members.noPermissions')}</p>
                    ) : (
                      <ul className={styles.perms}>
                        {selectedPermissions.map((name) => (
                          <li key={name}>
                            <Badge mono tone="muted">
                              {name}
                            </Badge>
                          </li>
                        ))}
                      </ul>
                    )}
                  </Card>
                ) : null}
              </>
            ) : (
              <p className={styles.muted}>{t('team.members.pickOne')}</p>
            )}
          </div>
        </div>
      ) : null}

      <ContextMenu menu={menu} label={t('team.members.menuLabel')} items={userItems} />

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

      {action?.kind === 'email' ? <ChangeEmailDialog user={action.user} onClose={close} /> : null}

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
          objectName={action.user.username}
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
          objectName={action.user.username}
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
          objectName={action.user.username}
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

      {action?.kind === 'delete' ? (
        <DeleteUserDialog
          user={action.user}
          onClose={close}
          onDeleted={() => setSelectedId(null)}
        />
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
