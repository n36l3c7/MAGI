import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { usersApi } from '../../api/resources';
import type { DeletedItem, UserDeletion } from '../../api/types';
import {
  Button,
  Card,
  ConfirmDialog,
  ContextMenu,
  DataTable,
  PasswordField,
  Pagination,
  Select,
  Skeleton,
  TextField,
  useContextMenu,
  useToast,
  type Column,
  type MenuItem,
} from '../../components';
import { t } from '../../i18n';
import { formatBytes, formatDate, formatDateTime, formatNumber } from '../../lib/format';
import { useRoleList } from './hooks';
import { teamErrorMessage } from './messages';
import styles from './Team.module.css';
import { TemporaryPasswordDialog } from './TemporaryPasswordDialog';
import { generateTemporaryPassword } from './temporaryPassword';

const PAGE_SIZE = 25;
/** One request: every request for the items is written in the audit log. */
const ITEMS_LIMIT = 200;

/** How the person doing this proves who they are: their code or their password. */
function useIdentity(withCode: boolean) {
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

/** Metadata of what is kept. There is no content and no download. */
function KeptItems({ user }: { user: UserDeletion }) {
  const params = { limit: ITEMS_LIMIT };
  const items = useQuery({
    // Outside `users`: reloading the list must not ask (and audit) again.
    queryKey: ['deletion-items', user.user_id, params],
    queryFn: ({ signal }) => usersApi.deletionItems(user.user_id, params, { signal }),
    retry: false,
    gcTime: 0,
    staleTime: Infinity,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  const columns: Column<DeletedItem>[] = [
    {
      key: 'title',
      header: t('team.deleted.title'),
      render: (i) => (
        <span className={styles.stacked}>
          {i.title}
          {i.trashed ? <span className={styles.muted}>{t('team.deleted.trashed')}</span> : null}
        </span>
      ),
    },
    {
      key: 'kind',
      header: t('team.deleted.kind'),
      render: (i) => t(`team.deleted.kinds.${i.kind}`),
    },
    {
      key: 'size',
      header: t('team.deleted.size'),
      align: 'right',
      mono: true,
      render: (i) => (i.size === null ? '—' : formatBytes(i.size)),
    },
    {
      key: 'created',
      header: t('team.deleted.created'),
      mono: true,
      render: (i) => formatDate(i.created_at),
    },
    {
      key: 'updated',
      header: t('team.deleted.updated'),
      mono: true,
      render: (i) => formatDate(i.updated_at),
    },
  ];
  const data = items.data;
  const name = t('team.deleted.listCaption', { name: user.display_name });
  return (
    <Card title={name} aria-label={name}>
      <p className={styles.muted}>{t('team.deleted.listNote')}</p>
      {items.isPending ? <Skeleton className={styles.skeleton} /> : null}
      {items.isError ? <p role="alert">{teamErrorMessage(items.error)}</p> : null}
      {data ? (
        <>
          {data.total > data.items.length ? (
            <p className={styles.muted}>
              {t('team.deleted.partial', { shown: data.items.length, total: data.total })}
            </p>
          ) : null}
          <DataTable
            caption={name}
            columns={columns}
            rows={data.items}
            getRowKey={(i) => `${i.kind}-${i.id}`}
          />
        </>
      ) : null}
    </Card>
  );
}

function RestoreDialog({
  user,
  onClose,
  onRestored,
}: {
  user: UserDeletion;
  onClose: () => void;
  onRestored: (password: string) => void;
}) {
  const client = useQueryClient();
  const { roles } = useRoleList();
  const [password, setPassword] = useState(generateTemporaryPassword);
  const [username, setUsername] = useState(user.username);
  const [roleId, setRoleId] = useState(user.role_id ?? '');
  const identity = useIdentity(user.mfa_required);
  return (
    <ConfirmDialog
      title={t('team.deleted.restoreTitle', { name: user.display_name })}
      confirmLabel={t('team.deleted.restore')}
      objectName={user.username}
      confirmDisabled={!password || !username.trim() || !roleId || identity.missing}
      errorMessage={teamErrorMessage}
      onClose={onClose}
      onConfirm={async () => {
        identity.clear();
        await usersApi.restore(user.user_id, {
          ...identity.body,
          password,
          ...(username.trim() !== user.username ? { username: username.trim() } : {}),
          ...(roleId !== user.role_id ? { role_id: roleId } : {}),
        });
        onRestored(password);
        await client.invalidateQueries({ queryKey: ['users'] });
        await client.invalidateQueries({ queryKey: ['roles'] });
      }}
    >
      <p>{t('team.deleted.restoreBody')}</p>
      <p>{t('team.deleted.notRestored')}</p>
      <TextField
        label={t('team.deleted.username')}
        mono
        autoComplete="off"
        value={username}
        onChange={(e) => setUsername(e.target.value)}
      />
      <Select
        label={t('team.deleted.role')}
        placeholder={t('team.deleted.rolePlaceholder')}
        value={roleId}
        options={(roles ?? []).map((r) => ({ value: r.id, label: r.name }))}
        onValueChange={setRoleId}
      />
      <TextField
        label={t('team.deleted.password')}
        mono
        autoComplete="off"
        value={password}
        onChange={(e) => setPassword(e.target.value)}
      />
      {identity.field}
    </ConfirmDialog>
  );
}

function PurgeDialog({
  user,
  onClose,
  onPurged,
}: {
  user: UserDeletion;
  onClose: () => void;
  onPurged: () => void;
}) {
  const client = useQueryClient();
  const toast = useToast();
  const identity = useIdentity(user.mfa_required);
  return (
    <ConfirmDialog
      title={t('team.deleted.purgeTitle', { name: user.display_name })}
      confirmLabel={t('team.deleted.purge')}
      danger
      objectName={user.username}
      confirmDisabled={identity.missing}
      errorMessage={teamErrorMessage}
      onClose={onClose}
      onConfirm={async () => {
        identity.clear();
        await usersApi.purge(user.user_id, identity.body);
        onPurged();
        toast.show(t('team.deleted.purged'));
        await client.invalidateQueries({ queryKey: ['users'] });
      }}
    >
      <p>{t('team.deleted.purgeBody')}</p>
      {identity.field}
    </ConfirmDialog>
  );
}

/** Deleted accounts whose personal material is still kept, the first to be purged first. */
export function DeletedUsersTab() {
  const menu = useContextMenu<UserDeletion>();
  const [offset, setOffset] = useState(0);
  const [openId, setOpenId] = useState<string | null>(null);
  const [action, setAction] = useState<{ kind: 'restore' | 'purge'; user: UserDeletion } | null>(
    null,
  );
  const [reveal, setReveal] = useState<{ name: string; password: string } | null>(null);
  const params = { limit: PAGE_SIZE, offset };
  const list = useQuery({
    queryKey: ['users', 'deletions', params],
    queryFn: ({ signal }) => usersApi.deletions(params, { signal }),
    retry: false,
  });
  const opened = list.data?.items.find((u) => u.user_id === openId) ?? null;
  const gone = () => {
    setOpenId(null);
    if (list.data?.items.length === 1 && offset > 0) setOffset(offset - PAGE_SIZE);
  };

  const toggle = (u: UserDeletion) => setOpenId((id) => (id === u.user_id ? null : u.user_id));
  // Without the right to restore somebody there is nothing to see or do about them.
  const locked = (u: UserDeletion) => u.item_count === null;
  const items = (u: UserDeletion): MenuItem[] => [
    {
      id: 'items',
      label: t(openId === u.user_id ? 'team.deleted.hide' : 'team.deleted.show'),
      onSelect: () => toggle(u),
    },
    {
      id: 'restore',
      label: t('team.deleted.restore'),
      onSelect: () => setAction({ kind: 'restore', user: u }),
    },
    {
      id: 'purge',
      label: t('team.deleted.purge'),
      separated: true,
      danger: true,
      onSelect: () => setAction({ kind: 'purge', user: u }),
    },
  ];

  const columns: Column<UserDeletion>[] = [
    {
      key: 'user',
      header: t('team.deleted.user'),
      render: (u) => (
        <span className={styles.stacked}>
          <strong>{u.display_name}</strong>
          <span className={styles.mono}>{u.username}</span>
        </span>
      ),
    },
    {
      key: 'deleted',
      header: t('team.deleted.deletedAt'),
      render: (u) => (
        <span className={styles.stacked}>
          {formatDateTime(u.deleted_at)}
          {u.deleted_by_name ? (
            <span className={styles.muted}>
              {t('team.deleted.by', { name: u.deleted_by_name })}
            </span>
          ) : null}
        </span>
      ),
    },
    { key: 'purge', header: t('team.deleted.purgeAt'), render: (u) => formatDateTime(u.purge_at) },
    {
      key: 'count',
      header: t('team.deleted.items'),
      align: 'right',
      mono: true,
      render: (u) => (u.item_count === null ? '—' : formatNumber(u.item_count)),
    },
    {
      key: 'bytes',
      header: t('team.deleted.totalSize'),
      align: 'right',
      mono: true,
      render: (u) => (u.total_bytes === null ? '—' : formatBytes(u.total_bytes)),
    },
    {
      key: 'actions',
      header: t('team.deleted.actions'),
      render: (u) => {
        if (locked(u)) return '—';
        const name = { name: u.display_name };
        const open = openId === u.user_id;
        return (
          <span className={styles.row}>
            <Button
              size="sm"
              aria-expanded={open}
              aria-label={t(open ? 'team.deleted.hideOf' : 'team.deleted.showOf', name)}
              onClick={() => toggle(u)}
            >
              {t(open ? 'team.deleted.hide' : 'team.deleted.show')}
            </Button>
            <Button
              size="sm"
              aria-label={t('team.deleted.restoreOf', name)}
              onClick={() => setAction({ kind: 'restore', user: u })}
            >
              {t('team.deleted.restore')}
            </Button>
            <Button
              size="sm"
              variant="danger"
              aria-label={t('team.deleted.purgeOf', name)}
              onClick={() => setAction({ kind: 'purge', user: u })}
            >
              {t('team.deleted.purge')}
            </Button>
          </span>
        );
      },
    },
  ];

  return (
    <div className="stack">
      {list.isLoading ? <Skeleton className={styles.skeleton} /> : null}
      {list.isError ? (
        <div role="alert" className="stack">
          <p>{teamErrorMessage(list.error)}</p>
          <div className={styles.row}>
            <Button onClick={() => void list.refetch()}>{t('common.retry')}</Button>
          </div>
        </div>
      ) : null}
      {list.data ? (
        <>
          <DataTable
            caption={t('team.deleted.caption')}
            columns={columns}
            rows={list.data.items}
            getRowKey={(u) => u.user_id}
            getRowProps={(u) => ({ ...menu.bind(u, { disabled: locked(u) }), tabIndex: 0 })}
            empty={t('team.deleted.empty')}
          />
          <Pagination
            total={list.data.total}
            limit={PAGE_SIZE}
            offset={offset}
            onChange={setOffset}
          />
        </>
      ) : null}
      {opened ? <KeptItems key={opened.user_id} user={opened} /> : null}
      <ContextMenu menu={menu} label={t('team.deleted.menuLabel')} items={items} />
      {action?.kind === 'restore' ? (
        <RestoreDialog
          user={action.user}
          onClose={() => setAction(null)}
          onRestored={(password) => {
            setReveal({ name: action.user.display_name, password });
            gone();
          }}
        />
      ) : null}
      {action?.kind === 'purge' ? (
        <PurgeDialog user={action.user} onClose={() => setAction(null)} onPurged={gone} />
      ) : null}
      {reveal ? (
        <TemporaryPasswordDialog
          mode="reset"
          displayName={reveal.name}
          password={reveal.password}
          onDone={() => setReveal(null)}
        />
      ) : null}
    </div>
  );
}
