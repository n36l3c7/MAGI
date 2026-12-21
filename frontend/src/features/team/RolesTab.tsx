import { useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { rolesApi } from '../../api/resources';
import type { Role } from '../../api/types';
import {
  Badge,
  Button,
  Card,
  ConfirmDialog,
  ContextMenu,
  DataTable,
  Icon,
  Menu,
  Skeleton,
  useContextMenu,
  useToast,
  type Column,
  type MenuItem,
} from '../../components';
import { t } from '../../i18n';
import { formatNumber } from '../../lib/format';
import { usePermissionCatalogue, useRoleList } from './hooks';
import { teamErrorMessage } from './messages';
import { PermissionMatrix } from './PermissionMatrix';
import { RoleDialog } from './RoleDialog';
import styles from './Team.module.css';

type Dialog = { kind: 'edit'; role: Role | null } | { kind: 'delete'; role: Role };

export function RolesTab() {
  const client = useQueryClient();
  const toast = useToast();
  const { query, roles: listed } = useRoleList();
  // This tab needs roles.manage, so the list is the full shape.
  const roles = listed as Role[] | undefined;
  const catalogue = usePermissionCatalogue();
  const [dialog, setDialog] = useState<Dialog | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const menu = useContextMenu<Role>();

  const roleItems = (r: Role): MenuItem[] => [
    {
      id: 'edit',
      label: t('team.roles.edit'),
      onSelect: () => setDialog({ kind: 'edit', role: r }),
    },
    {
      id: 'delete',
      label: t('team.roles.delete'),
      separated: true,
      danger: true,
      disabled: r.is_system || r.user_count > 0,
      onSelect: () => setDialog({ kind: 'delete', role: r }),
    },
  ];
  const selected = roles?.find((r) => r.id === selectedId) ?? null;

  const columns: Column<Role>[] = [
    {
      key: 'name',
      header: t('team.roles.columns.name'),
      render: (r) => (
        <span className={styles.stacked}>
          <strong>{r.name}</strong>
          {r.is_system ? <Badge tone="muted">{t('team.roles.system')}</Badge> : null}
        </span>
      ),
    },
    {
      key: 'description',
      header: t('team.roles.columns.description'),
      render: (r) => r.description || '—',
    },
    {
      key: 'users',
      header: t('team.roles.columns.users'),
      align: 'right',
      mono: true,
      render: (r) => formatNumber(r.user_count),
    },
    {
      key: 'mfa',
      header: t('team.roles.columns.mfa'),
      render: (r) => (r.mfa_required ? t('team.roles.mfaRequired') : t('team.roles.mfaOptional')),
    },
    {
      key: 'permissions',
      header: t('team.roles.columns.permissions'),
      render: (r) => t('team.roles.permissionCount', { count: r.permissions.length }),
    },
    {
      key: 'actions',
      header: t('team.roles.columns.actions'),
      render: (r) => (
        <Menu
          label={t('team.roles.actionsFor', { name: r.name })}
          alignEnd
          trigger={<Icon name="more" />}
          items={roleItems(r)}
        />
      ),
    },
  ];

  return (
    <div className="stack">
      <div className={styles.toolbar}>
        <Button
          variant="primary"
          disabled={!catalogue.data}
          onClick={() => setDialog({ kind: 'edit', role: null })}
        >
          <Icon name="plus" size={16} />
          {t('team.roles.new')}
        </Button>
      </div>
      <p className={styles.muted}>
        {t('team.roles.deleteSystem')} {t('team.roles.deleteInUse')}
      </p>

      {query.isLoading ? <Skeleton className={styles.skeleton} /> : null}
      {query.isError || catalogue.isError ? (
        <div role="alert" className="stack">
          <p>{teamErrorMessage(query.error ?? catalogue.error)}</p>
          <div className={styles.row}>
            <Button
              onClick={() => {
                void query.refetch();
                void catalogue.refetch();
              }}
            >
              {t('common.retry')}
            </Button>
          </div>
        </div>
      ) : null}
      {roles ? (
        <div className={styles.split}>
          <DataTable
            caption={t('team.roles.caption')}
            columns={columns}
            rows={roles}
            getRowKey={(r) => r.id}
            empty={t('team.roles.empty')}
            getRowProps={(r) => ({
              ...menu.bind(r),
              tabIndex: 0,
              'aria-selected': selectedId === r.id || undefined,
              onClick: (event) => {
                if ((event.target as Element).closest('a, button, [role="menu"]')) return;
                setSelectedId(r.id);
              },
              onKeyDown: (event) => {
                menu.bind(r).onKeyDown(event);
                if (event.key === 'Enter' && event.target === event.currentTarget) {
                  setSelectedId(r.id);
                }
              },
            })}
          />
          <div className={styles.rail}>
            {selected && catalogue.data ? (
              <Card
                title={t('team.members.permissionsOf', { role: selected.name })}
                aria-label={t('team.roles.checklist')}
              >
                <PermissionMatrix
                  catalogue={catalogue.data.items}
                  selected={selected.permissions}
                  held={catalogue.data.items.map((p) => p.name)}
                  readOnly
                  onChange={() => undefined}
                />
              </Card>
            ) : (
              <p className={styles.muted}>{t('team.roles.pickOne')}</p>
            )}
          </div>
        </div>
      ) : null}
      <ContextMenu menu={menu} label={t('team.roles.menuLabel')} items={roleItems} />

      {dialog?.kind === 'edit' && catalogue.data ? (
        <RoleDialog
          role={dialog.role}
          catalogue={catalogue.data.items}
          onClose={() => setDialog(null)}
        />
      ) : null}

      {dialog?.kind === 'delete' ? (
        <ConfirmDialog
          title={t('team.roles.deleteTitle', { name: dialog.role.name })}
          confirmLabel={t('team.roles.delete')}
          danger
          errorMessage={teamErrorMessage}
          onClose={() => setDialog(null)}
          onConfirm={async () => {
            await rolesApi.remove(dialog.role.id);
            await client.invalidateQueries({ queryKey: ['roles'] });
            toast.show(t('team.roles.deleted'));
          }}
        >
          <p>{t('team.roles.deleteBody')}</p>
        </ConfirmDialog>
      ) : null}
    </div>
  );
}
